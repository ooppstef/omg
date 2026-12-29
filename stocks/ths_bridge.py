"""同花顺可选依赖的子进程桥。

该文件只负责调用第三方 ``ths-favorite``，不保存密码、Cookie 或自选数据。
主进程通过 stdin/stdout 交换 JSON，避免把凭据放进命令行参数。
"""

import importlib
import importlib.metadata
import json
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit

import requests


_ALLOWED_HOSTS = frozenset(
    {
        "auth.10jqka.com.cn",
        "upass.10jqka.com.cn",
        "ugc.10jqka.com.cn",
        "t.10jqka.com.cn",
        "cs.10jqka.com.cn",
        "apigate.10jqka.com.cn",
    }
)
_ORIGINAL_REQUEST = requests.sessions.Session.request


def _guarded_request(session, method, url, **kwargs):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ValueError("已阻止非同花顺 HTTPS 请求")
    kwargs["allow_redirects"] = False
    return _ORIGINAL_REQUEST(session, method, url, **kwargs)


def _ths_module(name: str):
    distribution = importlib.metadata.distribution("ths-favorite")
    expected = Path(distribution.locate_file(f"{name}.py")).resolve()
    root = str(expected.parent)
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)
    module = importlib.import_module(name)
    if Path(getattr(module, "__file__", "")).resolve() != expected:
        raise ImportError("同花顺依赖模块的加载路径不匹配")
    return module


def _symbol(code: str, market: str | None) -> str:
    market = (market or "").upper()
    return f"{code}.{market}" if market else code


def _serialize_groups(groups: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for group in groups.values():
        symbols = list(dict.fromkeys(_symbol(item.code, item.market) for item in group.items))
        result.append(
            {
                "id": str(group.group_id),
                "name": group.name,
                "symbols": symbols,
                "readonly": bool(group.readonly),
            }
        )
    return result


def _login(payload: dict[str, Any]) -> dict[str, Any]:
    SessionClient = _ths_module("auth").SessionClient

    username = str(payload.get("username") or "")
    password = str(payload.get("password") or "")
    if not username or not password:
        raise ValueError("用户名和密码不能为空")
    session = SessionClient(username=username, password=password).create_session()
    return {"cookies": session.cookies}


def _portfolio(cookies: dict[str, str]):
    PortfolioManager = _ths_module("service").PortfolioManager

    portfolio = PortfolioManager(cookies=cookies, enable_cache=False)
    # 固定版本的服务层调用 add_group，底层实际公开的是 create_group。
    portfolio._api.add_group = portfolio._api.create_group
    return portfolio


def _fetch(payload: dict[str, Any]) -> dict[str, Any]:
    cookies = payload.get("cookies")
    if not isinstance(cookies, dict) or not cookies:
        raise ValueError("缺少有效会话，请在 .env 配置同花顺凭据后重启工作台")
    with _portfolio(cookies) as portfolio:
        if payload.get("self_only"):
            group = portfolio.get_self_stocks(refresh=True)
            groups = {group.name: group} if group is not None else {}
        else:
            groups = portfolio.get_all_groups(include_self_stocks=True)
    return {"groups": _serialize_groups(groups)}


def _reorder_self_stocks(cookies, operation):
    if operation["group"] != _ths_module("config").SELF_STOCK_GROUP_ID:
        raise ValueError("仅支持调整「我的自选」顺序")
    v1 = _ths_module("selfstock_v1")
    market_abbr = _ths_module("constant").market_abbr
    # 整表写入前核对工作台使用的 v2 和带版本的 v1，保留云端原始市场码。
    _, visible = _ths_module("selfstock_v2").download_self_stocks_v2(cookies)
    current = v1.download_self_stocks_v1(cookies)
    if not current.version.isdigit() or current.items != visible:
        raise ValueError("未能核对同花顺自选列表及版本，请同步自选后重试")
    entries = {
        _symbol(item.code, market_abbr(item.market_type)).upper(): item
        for item in current.items
    }
    if len(entries) != len(current.items) or list(entries) != operation.get("previous"):
        raise ValueError("同花顺自选列表已变化，请同步自选后重新排序")
    symbols = operation["symbols"]
    if len(symbols) != len(entries) or set(symbols) != entries.keys():
        raise ValueError("排序不能增删或替换股票")
    v1.modify_self_stocks_v1(cookies, [entries[s] for s in symbols], current.version)


def _push(payload: dict[str, Any]) -> dict[str, Any]:
    cookies = payload.get("cookies")
    operations = payload.get("operations")
    if not isinstance(cookies, dict) or not cookies:
        raise ValueError("缺少有效会话，请在 .env 配置同花顺凭据后重启工作台")
    if not isinstance(operations, list):
        raise ValueError("operations 必须是列表")

    # 单股增删直接使用共享会话，需要与查询「我的自选」相同的默认请求头。
    selfstock = _ths_module("selfstock_v2")
    selfstock.SHARED_SESSION.headers.update(selfstock.DEFAULT_HEADERS)
    with _portfolio(cookies) as portfolio:
        for operation in operations:
            if not isinstance(operation, dict):
                raise ValueError("无效的分组操作")
            action = operation.get("type")
            group = str(operation.get("group") or "")
            if action == "add_group":
                name = str(operation.get("name") or "")
                if not name:
                    raise ValueError("新增分组缺少名称")
                portfolio.add_group(name)
                continue
            if action == "delete_group":
                if not group:
                    raise ValueError("删除分组缺少分组 ID")
                portfolio.delete_group(group)
                continue
            if action == "rename_group":
                raise ValueError("同花顺接口暂不支持重命名分组")
            if not group:
                raise ValueError("分组操作缺少分组名称")
            symbols = operation.get("symbols")
            if not isinstance(symbols, list) or not all(
                isinstance(symbol, str) and symbol for symbol in symbols
            ):
                raise ValueError("分组操作缺少有效股票代码")
            if action == "add_items":
                for symbol in symbols:
                    portfolio.add_item(group, symbol)
            elif action == "remove_items":
                for symbol in symbols:
                    portfolio.remove_item(group, symbol)
            elif action == "reorder_items":
                _reorder_self_stocks(cookies, operation)
            else:
                raise ValueError(f"不支持的分组操作: {action}")
        groups = portfolio.get_all_groups(include_self_stocks=True)
    return {"groups": _serialize_groups(groups)}


def _redact(value: str, secrets: list[str]) -> str:
    value = re.sub(
        r"(?i)([?&](?:account|passwd|sessionid|signvalid|userid)=)[^&\s\"']+",
        r"\1***",
        value,
    )
    secrets = sorted({secret for secret in secrets if secret}, key=len, reverse=True)
    if secrets:
        value = re.sub("|".join(re.escape(secret) for secret in secrets), "***", value)
    return value


def main() -> int:
    requests.sessions.Session.request = _guarded_request
    payload = {}
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        payload = data
        from loguru import logger

        logger.remove()
        action = payload.get("action")
        if action == "login":
            result = _login(payload)
        elif action == "fetch":
            result = _fetch(payload)
        elif action == "push":
            result = _push(payload)
        else:
            raise ValueError(f"不支持的操作: {action}")
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        cause = exc.__cause__
        response = cause.response if isinstance(cause, requests.HTTPError) else None
        if isinstance(exc, ImportError):
            message = "同花顺依赖缺失或加载路径异常，请在当前 Python 环境运行 pip install -e '.[ths]'"
        elif response is not None and response.status_code in (401, 403):
            # 短 Cookie 值可能遮掉状态码，不能靠脱敏后的 URL 判断是否需要重新登录。
            message = "同花顺拒绝了请求，请检查登录状态并同步自选"
        else:
            secrets = [
                str(payload.get("username") or ""),
                str(payload.get("password") or ""),
            ]
            cookies = payload.get("cookies")
            if isinstance(cookies, dict):
                secrets.extend(str(value) for value in cookies.values())
            message = _redact(str(exc), secrets)
        print(
            json.dumps(
                {"ok": False, "error": message, "error_type": type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
