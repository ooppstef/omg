"""同花顺自选股与分组核心。

同花顺云端是唯一权威源。本地只保存云端缓存和纯本地复盘副本；
云端分组编辑立即写入同花顺。写入结果未知或账号变化时，须先刷新。
凭据从环境变量读取，仓库根目录 .env 补充未设置的值；登录 Cookie 保存在进程内存中。
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from typing import Any, Iterable
import uuid

from stocks import paths
from stocks.util import load_dotenv


WATCHLIST_VERSION = 5
SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,20}\.[A-Za-z]{2,8}$")
_SESSION_LOCK = threading.Lock()
_MEMORY_COOKIES: tuple[str, dict[str, str]] | None = None


class THSSyncError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _watchlist_path() -> Path:
    return paths.data_file("ths_watchlist.json")


def _watchlist_lock():
    return paths.exclusive_file_lock(paths.data_file("ths_sync.lock"))


def _empty_watchlist() -> dict[str, Any]:
    return {
        "version": WATCHLIST_VERSION,
        "groups": [],
        "review_groups": [],
        "last_refresh_at": None,
        "cache_stale": False,
    }


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise THSSyncError(f"本地文件读取失败：{path.name}") from exc
    if not isinstance(data, dict) or data.get("version") not in {1, 2, 3, 4, WATCHLIST_VERSION}:
        raise THSSyncError(f"本地文件版本不受支持：{path.name}")
    return data


def _save_private_json(path: Path, data: dict[str, Any]) -> None:
    """以 0600 权限原子写入用户数据目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _save_watchlist(
    groups: list[dict[str, Any]],
    review_groups: list[dict[str, Any]] | None = None,
    last_refresh_at: str | None = None,
    cache_stale: bool = False,
    *,
    account_key: str | None,
) -> None:
    path = _watchlist_path()
    try:
        if path.exists():
            backup = path.with_suffix(path.suffix + ".bak")
            _save_private_json(backup, _load_json(path, _empty_watchlist()))
        _save_private_json(
            path,
            {
                "version": WATCHLIST_VERSION,
                "account_key": account_key,
                "groups": groups,
                "review_groups": review_groups or [],
                "last_refresh_at": last_refresh_at,
                "cache_stale": cache_stale,
            },
        )
    except OSError as exc:
        raise THSSyncError("本地缓存保存失败，请检查磁盘空间和文件权限后刷新") from exc


def _normalize_symbol(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise THSSyncError(f"股票代码格式无效：{symbol}（示例：600519.SH）")
    return symbol


def _dedupe(symbols: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(symbols))


def _validate_groups(groups: Any, *, source: str) -> list[dict[str, Any]]:
    if not isinstance(groups, list):
        raise THSSyncError(f"{source}分组数据格式无效")
    result = []
    for raw in groups:
        if not isinstance(raw, dict):
            raise THSSyncError(f"{source}分组数据格式无效")
        name = raw.get("name")
        symbols = raw.get("symbols")
        if not isinstance(name, str) or not name.strip():
            raise THSSyncError(f"{source}存在空分组名称")
        if not isinstance(symbols, list):
            raise THSSyncError(f"{source}分组 {name} 的股票列表无效")
        normalized = _dedupe(_normalize_symbol(str(symbol)) for symbol in symbols)
        if "ths_id" in raw:
            local_id = raw.get("id") or f"local:{uuid.uuid4().hex}"
            ths_id = raw.get("ths_id")
        else:
            ths_id = raw.get("id")
            local_id = str(ths_id) if ths_id else f"local:{uuid.uuid4().hex}"
        result.append(
            {
                "id": str(local_id),
                "name": name.strip(),
                "ths_id": str(ths_id) if ths_id else None,
                "symbols": normalized,
                "readonly": bool(raw.get("readonly", False)),
                "kind": "canonical",
            }
        )
    return result


def _validate_review_groups(groups: Any) -> list[dict[str, Any]]:
    if not isinstance(groups, list):
        raise THSSyncError("本地复盘副本格式无效")
    result = []
    for raw in groups:
        if not isinstance(raw, dict):
            raise THSSyncError("本地复盘副本格式无效")
        name = raw.get("name")
        symbols = raw.get("symbols")
        if not isinstance(name, str) or not name.strip():
            raise THSSyncError("复盘副本存在空名称")
        if not isinstance(symbols, list):
            raise THSSyncError(f"复盘副本 {name} 的股票列表无效")
        result.append(
            {
                "id": str(raw.get("id") or f"review:{uuid.uuid4().hex}"),
                "name": name.strip(),
                "ths_id": None,
                "symbols": _dedupe(_normalize_symbol(str(symbol)) for symbol in symbols),
                "readonly": False,
                "kind": "review",
                "source_name": str(raw.get("source_name") or ""),
                "created_at": str(raw.get("created_at") or ""),
            }
        )
    return result


def _load_watchlist() -> dict[str, Any]:
    data = _load_json(_watchlist_path(), _empty_watchlist())
    review_groups = _validate_review_groups(data.get("review_groups", []))
    groups = data.get("groups", [])
    source = "本地"
    last_refresh_at = data.get("last_refresh_at")
    if data["version"] in {1, 2}:
        state = _load_json(paths.data_file("ths_sync_state.json"), {})
        if isinstance(state.get("remote"), list):
            groups = state["remote"]
            source = "同步状态"
            last_refresh_at = state.get("last_sync_at")
    current = data["version"] == WATCHLIST_VERSION
    return {
        "groups": _validate_groups(groups, source=source),
        "review_groups": review_groups,
        "last_refresh_at": last_refresh_at,
        "cache_stale": not current or bool(data.get("cache_stale")),
        "account_key": data.get("account_key") if current else None,
    }


def _all_groups(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [*data["groups"], *data["review_groups"]]


def _find_group(groups: list[dict[str, Any]], identifier: str) -> dict[str, Any] | None:
    identifier = identifier.strip()
    for group in groups:
        if group["id"] == identifier or group.get("ths_id") == identifier:
            return group
    for group in groups:
        if group["name"] == identifier:
            return group
    return None


def _require_group(groups: list[dict[str, Any]], identifier: str) -> dict[str, Any]:
    group = _find_group(groups, identifier)
    if group is None:
        raise THSSyncError("分组不存在")
    return group


def _redact(value: str, payload: dict[str, Any]) -> str:
    secrets = [
        str(payload.get("username") or ""),
        str(payload.get("password") or ""),
    ]
    cookies = payload.get("cookies")
    if isinstance(cookies, dict):
        secrets.extend(str(item) for item in cookies.values())
    secrets = sorted({secret for secret in secrets if secret}, key=len, reverse=True)
    if secrets:
        value = re.sub("|".join(re.escape(secret) for secret in secrets), "***", value)
    return value


def _run_bridge(payload: dict[str, Any]) -> dict[str, Any]:
    bridge = Path(__file__).with_name("ths_bridge.py")
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", str(bridge)],
            input=json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
            capture_output=True,
            timeout=180,
            check=False,
            env={
                key: value
                for key, value in os.environ.items()
                if not key.startswith("OMG_THS_")
            },
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise THSSyncError("同花顺子进程执行失败") from exc

    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    response: dict[str, Any] | None = None
    if lines:
        try:
            candidate = json.loads(lines[-1])
            if isinstance(candidate, dict):
                response = candidate
        except json.JSONDecodeError:
            response = None
    if completed.returncode != 0 or response is None or not response.get("ok"):
        if response and response.get("error"):
            message = _redact(str(response["error"]), payload)
        else:
            message = "同花顺接口调用失败，请检查网络、登录状态或三方库版本"
        raise THSSyncError(message)
    data = response.get("data")
    if not isinstance(data, dict):
        raise THSSyncError("同花顺子进程返回格式无效")
    return data


def _parse_cookies(raw: str) -> dict[str, str]:
    cookies = {}
    for part in raw.split(";"):
        key, separator, value = part.partition("=")
        if separator and key.strip():
            cookies[key.strip()] = value.strip()
    return cookies


def _settings() -> dict[str, Any]:
    load_dotenv()
    username = (os.getenv("OMG_THS_USERNAME") or "").strip()
    password = os.getenv("OMG_THS_PASSWORD") or ""
    cookies = _parse_cookies(os.getenv("OMG_THS_COOKIES") or "")
    # 无 userid 的 Cookie 仅绑定当前会话，切换会话需重新刷新。
    if cookies.get("userid"):
        identity = ("userid", cookies["userid"])
    elif cookies:
        identity = ("session", cookies)
    else:
        identity = ("username", username)
    account_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {
        "username": username,
        "password": password,
        "cookies": cookies,
        "mode": "cookie" if cookies else "password",
        "account_key": account_key,
        "configured": bool(cookies or (username and password)),
    }


def _masked_username(username: str) -> str:
    if len(username) <= 4:
        return "*" * len(username)
    return f"{username[:2]}***{username[-2:]}"


def _get_cookies(settings: dict[str, Any], *, force: bool = False) -> dict[str, str]:
    global _MEMORY_COOKIES
    if settings["cookies"]:
        return settings["cookies"]
    if not settings["username"] or not settings["password"]:
        raise THSSyncError(
            "请在 .env 配置 OMG_THS_USERNAME 和 OMG_THS_PASSWORD，或配置 OMG_THS_COOKIES"
        )
    with _SESSION_LOCK:
        if _MEMORY_COOKIES and not force:
            account_key, cookies = _MEMORY_COOKIES
            if account_key == settings["account_key"]:
                return dict(cookies)
    result = _run_bridge(
        {
            "action": "login",
            "username": settings["username"],
            "password": settings["password"],
        }
    )
    cookies = result.get("cookies")
    if not isinstance(cookies, dict) or not cookies:
        raise THSSyncError("登录成功但未取得有效会话")
    with _SESSION_LOCK:
        _MEMORY_COOKIES = (settings["account_key"], dict(cookies))
    return dict(cookies)


def _is_auth_error(error: THSSyncError) -> bool:
    message = str(error).lower()
    return any(
        token in message
        for token in ("登录", "会话", "认证", "cookie", "unauthorized", "401", "403")
    )


def _remote_call(action: str, settings: dict[str, Any], **extra: Any) -> dict[str, Any]:
    global _MEMORY_COOKIES
    payload = {"action": action, "cookies": _get_cookies(settings), **extra}
    try:
        return _run_bridge(payload)
    except THSSyncError as exc:
        if not _is_auth_error(exc):
            raise
        if action != "fetch":
            with _SESSION_LOCK:
                _MEMORY_COOKIES = None
            raise THSSyncError("登录状态可能已失效，请先刷新同花顺数据") from exc
        if settings["mode"] != "password":
            raise
        payload["cookies"] = _get_cookies(settings, force=True)
        return _run_bridge(payload)


def _fetch_remote(settings: dict[str, Any]) -> list[dict[str, Any]]:
    result = _remote_call("fetch", settings)
    return _validate_groups(result.get("groups"), source="同花顺")


def _needs_refresh(data: dict[str, Any], settings: dict[str, Any]) -> bool:
    if data["cache_stale"]:
        return True
    if data["account_key"] is None:
        return bool(data["groups"] or data["last_refresh_at"])
    return data["account_key"] != settings["account_key"]


def get_status() -> dict[str, Any]:
    settings = _settings()
    data = _load_watchlist()
    return {
        "configured": settings["configured"],
        "auth_mode": settings["mode"],
        "account": _masked_username(settings["username"]) if settings["username"] else None,
        "group_count": len(data["groups"]),
        "review_count": len(data["review_groups"]),
        "symbol_count": sum(len(group["symbols"]) for group in data["groups"]),
        "last_refresh_at": data.get("last_refresh_at"),
        "cache_stale": _needs_refresh(data, settings),
    }


def list_groups() -> list[dict[str, Any]]:
    return _all_groups(_load_watchlist())


def _save_remote_groups(
    data: dict[str, Any], remote: list[dict[str, Any]], account_key: str
) -> list[dict[str, Any]]:
    # 分组名可以被复用，只有同一账号下的云端 ID 才能延续本地 ID。
    local_ids = {}
    if data["account_key"] == account_key:
        local_ids = {group["ths_id"]: group["id"] for group in data["groups"]}
    merged = []
    for group in remote:
        ths_id = group["id"]
        local_id = local_ids.get(ths_id) or f"ths:{uuid.uuid4().hex}"
        merged.append({**group, "id": local_id, "ths_id": ths_id})
    _save_watchlist(merged, data["review_groups"], _now(), account_key=account_key)
    return list_groups()


def _cloud_settings(data: dict[str, Any]) -> dict[str, Any]:
    settings = _settings()
    if not settings["configured"]:
        raise THSSyncError(
            "请在 .env 配置 OMG_THS_USERNAME 和 OMG_THS_PASSWORD，或配置 OMG_THS_COOKIES"
        )
    if _needs_refresh(data, settings):
        raise THSSyncError("本地缓存状态未知，请先从同花顺刷新")
    return settings


def _apply_operation(
    data: dict[str, Any], settings: dict[str, Any], operation: dict[str, Any]
) -> list[dict[str, Any]]:
    # 先持久化未知状态；远端写入后即使磁盘故障或进程退出，也必须刷新才能继续。
    data["cache_stale"] = True
    _save_watchlist(**data)
    result = _remote_call("push", settings, operations=[operation])
    remote = _validate_groups(result.get("groups"), source="同花顺")
    return _save_remote_groups(data, remote, settings["account_key"])


def refresh() -> list[dict[str, Any]]:
    with _watchlist_lock():
        settings = _settings()
        remote = _fetch_remote(settings)
        return _save_remote_groups(_load_watchlist(), remote, settings["account_key"])


def add_group(name: str) -> list[dict[str, Any]]:
    name = name.strip()
    if not name:
        raise THSSyncError("分组名称不能为空")
    with _watchlist_lock():
        data = _load_watchlist()
        settings = _cloud_settings(data)
        if _find_group(_all_groups(data), name) is not None:
            raise THSSyncError(f"分组已存在：{name}")
        return _apply_operation(data, settings, {"type": "add_group", "name": name})


def copy_group(group_id: str) -> list[dict[str, Any]]:
    with _watchlist_lock():
        data = _load_watchlist()
        groups = _all_groups(data)
        source = _require_group(groups, group_id)
        existing_names = {group["name"] for group in groups}
        name = f"{source['name']} · 复盘副本"
        index = 2
        while name in existing_names:
            name = f"{source['name']} · 复盘副本 {index}"
            index += 1
        data["review_groups"].append(
            {
                "id": f"review:{uuid.uuid4().hex}",
                "name": name,
                "ths_id": None,
                "symbols": list(source["symbols"]),
                "readonly": False,
                "kind": "review",
                "source_name": source["name"],
                "created_at": _now(),
            }
        )
        _save_watchlist(**data)
    return list_groups()


def rename_group(group_id: str, name: str) -> list[dict[str, Any]]:
    name = name.strip()
    if not name:
        raise THSSyncError("分组名称不能为空")
    with _watchlist_lock():
        data = _load_watchlist()
        groups = _all_groups(data)
        group = _require_group(groups, group_id)
        if group["kind"] == "canonical":
            raise THSSyncError("同花顺接口暂不支持重命名云端分组")
        if _find_group(groups, name) is not None:
            raise THSSyncError(f"分组名称已存在：{name}")
        group["name"] = name
        _save_watchlist(**data)
    return list_groups()


def remove_group(group_id: str) -> list[dict[str, Any]]:
    with _watchlist_lock():
        data = _load_watchlist()
        group = _require_group(_all_groups(data), group_id)
        if group["kind"] == "review":
            data["review_groups"] = [
                item for item in data["review_groups"] if item["id"] != group["id"]
            ]
            _save_watchlist(**data)
            return list_groups()
        settings = _cloud_settings(data)
        if group["readonly"]:
            raise THSSyncError("只读分组不能删除")
        if group.get("ths_id") == "__selfstock__":
            raise THSSyncError("“我的自选”不能删除，只能编辑其中股票")
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        return _apply_operation(
            data,
            settings,
            {"type": "delete_group", "group": group["ths_id"], "name": group["name"]},
        )


def _editable_group(
    data: dict[str, Any], group_id: str
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    group = _require_group(_all_groups(data), group_id)
    if group["readonly"]:
        raise THSSyncError("该分组为只读")
    return group, None if group["kind"] == "review" else _cloud_settings(data)


def add_symbols(group_id: str, symbols: list[str]) -> list[dict[str, Any]]:
    groups, _ = add_symbols_with_count(group_id, symbols)
    return groups


def add_symbols_with_count(
    group_id: str, symbols: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """在锁内对照提交前的缓存和回读结果，避免旧页面把已有股票计为新增。"""
    normalized = _dedupe(_normalize_symbol(symbol) for symbol in symbols)
    with _watchlist_lock():
        data = _load_watchlist()
        group, settings = _editable_group(data, group_id)
        existing = set(group["symbols"])
        added = [symbol for symbol in normalized if symbol not in existing]
        if not added:
            return list_groups(), 0
        if settings is None:
            group["symbols"] = [*group["symbols"], *added]
            _save_watchlist(**data)
            return list_groups(), len(added)
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        groups = _apply_operation(
            data,
            settings,
            {"type": "add_items", "group": group["ths_id"], "symbols": added},
        )
        confirmed = next((g["symbols"] for g in groups if g["id"] == group["id"]), [])
        return groups, len(set(added).intersection(confirmed))


def remove_symbols(group_id: str, symbols: list[str]) -> list[dict[str, Any]]:
    normalized = set(_normalize_symbol(symbol) for symbol in symbols)
    with _watchlist_lock():
        data = _load_watchlist()
        group, settings = _editable_group(data, group_id)
        removed = [symbol for symbol in group["symbols"] if symbol in normalized]
        if not removed:
            return list_groups()
        if settings is None:
            group["symbols"] = [
                symbol for symbol in group["symbols"] if symbol not in normalized
            ]
            _save_watchlist(**data)
            return list_groups()
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        return _apply_operation(
            data,
            settings,
            {"type": "remove_items", "group": group["ths_id"], "symbols": removed},
        )
