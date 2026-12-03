"""同花顺自选股与分组核心。

同花顺云端是唯一权威源。本地只保存云端缓存和纯本地复盘副本；
对云端分组的编辑会立即写入同花顺，失败时不修改本地缓存。
凭据从环境变量读取，仓库根目录 .env 补充未设置的值；登录 Cookie 保存在进程内存中。
"""

from datetime import datetime, timezone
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


WATCHLIST_VERSION = 4
SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,20}\.[A-Za-z]{2,8}$")
_SESSION_LOCK = threading.Lock()
_MEMORY_COOKIES: dict[str, str] | None = None


class THSSyncError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _watchlist_path() -> Path:
    return paths.data_file("ths_watchlist.json")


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
    if not isinstance(data, dict) or data.get("version") not in {1, 2, 3, WATCHLIST_VERSION}:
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
    result = []
    seen = set()
    for symbol in symbols:
        if symbol not in seen:
            seen.add(symbol)
            result.append(symbol)
    return result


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
    if data.get("version") in {3, WATCHLIST_VERSION}:
        return {
            "groups": _validate_groups(data.get("groups", []), source="本地"),
            "review_groups": review_groups,
            "last_refresh_at": data.get("last_refresh_at"),
            "cache_stale": data["version"] != WATCHLIST_VERSION
            or bool(data.get("cache_stale", False)),
        }

    state_path = paths.data_file("ths_sync_state.json")
    state = _load_json(
        state_path,
        {"version": 1, "last_sync_at": None, "remote": []},
    )
    if state_path.exists() and isinstance(state.get("remote"), list):
        return {
            "groups": _validate_groups(state["remote"], source="同步状态"),
            "review_groups": review_groups,
            "last_refresh_at": state.get("last_sync_at"),
            "cache_stale": True,
        }
    return {
        "groups": _validate_groups(data.get("groups", []), source="本地"),
        "review_groups": review_groups,
        "last_refresh_at": data.get("last_refresh_at"),
        "cache_stale": True,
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


def _match_group(
    groups: list[dict[str, Any]], candidate: dict[str, Any]
) -> dict[str, Any] | None:
    candidate_id = candidate.get("ths_id")
    if candidate_id:
        for group in groups:
            if group.get("ths_id") == candidate_id:
                return group
    for group in groups:
        if group["name"] == candidate["name"]:
            return group
    return None


def _group_from_remote(
    remote: dict[str, Any], local: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": local["id"] if local else f"ths:{remote['id']}",
        "name": remote["name"],
        "ths_id": remote["id"],
        "symbols": list(remote["symbols"]),
        "readonly": bool(remote.get("readonly", False)),
        "kind": "canonical",
    }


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
    return {
        "username": username,
        "password": password,
        "cookies": cookies,
        "mode": "cookie" if cookies else "password",
        "configured": bool(cookies or (username and password)),
    }


def _masked_username(username: str) -> str:
    if len(username) <= 4:
        return "*" * len(username)
    return f"{username[:2]}***{username[-2:]}"


def _get_cookies(*, force: bool = False) -> dict[str, str]:
    global _MEMORY_COOKIES
    settings = _settings()
    if settings["cookies"]:
        return settings["cookies"]
    if _MEMORY_COOKIES and not force:
        return dict(_MEMORY_COOKIES)
    if not settings["username"] or not settings["password"]:
        raise THSSyncError(
            "请在 .env 配置 OMG_THS_USERNAME 和 OMG_THS_PASSWORD，或配置 OMG_THS_COOKIES"
        )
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
        _MEMORY_COOKIES = dict(cookies)
    return dict(cookies)


def _is_auth_error(error: THSSyncError) -> bool:
    message = str(error).lower()
    return any(
        token in message
        for token in ("登录", "会话", "认证", "cookie", "unauthorized", "401", "403")
    )


def _remote_call(action: str, **extra: Any) -> dict[str, Any]:
    global _MEMORY_COOKIES
    payload = {"action": action, "cookies": _get_cookies(), **extra}
    try:
        return _run_bridge(payload)
    except THSSyncError as exc:
        settings = _settings()
        if action != "fetch":
            if _is_auth_error(exc):
                _MEMORY_COOKIES = None
                raise THSSyncError("登录状态可能已失效，请先刷新同花顺数据") from exc
            raise
        if settings["mode"] == "password" and _is_auth_error(exc):
            payload["cookies"] = _get_cookies(force=True)
            return _run_bridge(payload)
        raise


def _fetch_remote() -> list[dict[str, Any]]:
    result = _remote_call("fetch")
    return _validate_groups(result.get("groups"), source="同花顺")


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
        "cache_stale": data["cache_stale"],
    }


def list_groups() -> list[dict[str, Any]]:
    return _all_groups(_load_watchlist())


def _save_remote_groups(remote: list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = _load_watchlist()
    merged = []
    for remote_group in remote:
        local_group = _match_group(data["groups"], remote_group)
        merged.append(_group_from_remote(remote_group, local_group))
    _save_watchlist(merged, data["review_groups"], _now())
    return _all_groups(_load_watchlist())


def _mark_cache_stale() -> None:
    data = _load_watchlist()
    _save_watchlist(
        data["groups"],
        data["review_groups"],
        data["last_refresh_at"],
        True,
    )


def _require_fresh_cache() -> None:
    if not _settings()["configured"]:
        raise THSSyncError(
            "请在 .env 配置 OMG_THS_USERNAME 和 OMG_THS_PASSWORD，或配置 OMG_THS_COOKIES"
        )
    if _load_watchlist()["cache_stale"]:
        raise THSSyncError("本地缓存状态未知，请先从同花顺刷新")


def _apply_operations(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not operations:
        return list_groups()
    # 先持久化未知状态；远端写入后即使磁盘故障或进程退出，也必须刷新才能继续。
    _mark_cache_stale()
    result = _remote_call("push", operations=operations)
    remote = _validate_groups(result.get("groups"), source="同花顺")
    return _save_remote_groups(remote)


def refresh() -> list[dict[str, Any]]:
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        return _save_remote_groups(_fetch_remote())


def add_group(name: str) -> list[dict[str, Any]]:
    name = name.strip()
    if not name:
        raise THSSyncError("分组名称不能为空")
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        _require_fresh_cache()
        if _find_group(list_groups(), name) is not None:
            raise THSSyncError(f"分组已存在：{name}")
        return _apply_operations([{"type": "add_group", "name": name}])


def copy_group(group_id: str) -> list[dict[str, Any]]:
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        data = _load_watchlist()
        source = _find_group(_all_groups(data), group_id)
        if source is None:
            raise THSSyncError("分组不存在")
        existing_names = {group["name"] for group in _all_groups(data)}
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
        _save_watchlist(
            data["groups"],
            data["review_groups"],
            data["last_refresh_at"],
            data["cache_stale"],
        )
    return list_groups()


def rename_group(group_id: str, name: str) -> list[dict[str, Any]]:
    name = name.strip()
    if not name:
        raise THSSyncError("分组名称不能为空")
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        data = _load_watchlist()
        group = _find_group(_all_groups(data), group_id)
        if group is None:
            raise THSSyncError("分组不存在")
        if group["kind"] == "canonical":
            raise THSSyncError("同花顺接口暂不支持重命名云端分组")
        if _find_group(_all_groups(data), name) is not None:
            raise THSSyncError(f"分组名称已存在：{name}")
        group["name"] = name
        _save_watchlist(
            data["groups"],
            data["review_groups"],
            data["last_refresh_at"],
            data["cache_stale"],
        )
    return list_groups()


def remove_group(group_id: str) -> list[dict[str, Any]]:
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        data = _load_watchlist()
        group = _find_group(_all_groups(data), group_id)
        if group is None:
            raise THSSyncError("分组不存在")
        if group["kind"] == "review":
            data["review_groups"] = [
                item for item in data["review_groups"] if item["id"] != group["id"]
            ]
            _save_watchlist(
                data["groups"],
                data["review_groups"],
                data["last_refresh_at"],
                data["cache_stale"],
            )
            return list_groups()
        _require_fresh_cache()
        if group["readonly"]:
            raise THSSyncError("只读分组不能删除")
        if group.get("ths_id") == "__selfstock__":
            raise THSSyncError("“我的自选”不能删除，只能编辑其中股票")
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        return _apply_operations(
            [{"type": "delete_group", "group": group["ths_id"], "name": group["name"]}]
        )


def add_symbols(group_id: str, symbols: list[str]) -> list[dict[str, Any]]:
    normalized = _dedupe(_normalize_symbol(symbol) for symbol in symbols)
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        data = _load_watchlist()
        group = _find_group(_all_groups(data), group_id)
        if group is None:
            raise THSSyncError("分组不存在")
        if group["readonly"]:
            raise THSSyncError("该分组为只读")
        if group["kind"] == "canonical":
            _require_fresh_cache()
        added = [symbol for symbol in normalized if symbol not in set(group["symbols"])]
        if not added:
            return list_groups()
        if group["kind"] == "review":
            group["symbols"] = _dedupe([*group["symbols"], *added])
            _save_watchlist(
                data["groups"],
                data["review_groups"],
                data["last_refresh_at"],
                data["cache_stale"],
            )
            return list_groups()
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        return _apply_operations(
            [{"type": "add_items", "group": group["ths_id"], "symbols": added}]
        )


def remove_symbols(group_id: str, symbols: list[str]) -> list[dict[str, Any]]:
    normalized = set(_normalize_symbol(symbol) for symbol in symbols)
    with paths.exclusive_file_lock(paths.data_file("ths_sync.lock")):
        data = _load_watchlist()
        group = _find_group(_all_groups(data), group_id)
        if group is None:
            raise THSSyncError("分组不存在")
        if group["readonly"]:
            raise THSSyncError("该分组为只读")
        if group["kind"] == "canonical":
            _require_fresh_cache()
        removed = [symbol for symbol in group["symbols"] if symbol in normalized]
        if not removed:
            return list_groups()
        if group["kind"] == "review":
            group["symbols"] = [
                symbol for symbol in group["symbols"] if symbol not in normalized
            ]
            _save_watchlist(
                data["groups"],
                data["review_groups"],
                data["last_refresh_at"],
                data["cache_stale"],
            )
            return list_groups()
        if not group.get("ths_id"):
            raise THSSyncError("分组尚未从同花顺刷新，请先刷新")
        return _apply_operations(
            [{"type": "remove_items", "group": group["ths_id"], "symbols": removed}]
        )
