"""同花顺自选股本机 Web 应用。

只监听回环地址；API 要求同源自定义头，避免被其它网站直接调用。
"""

import json
from pathlib import Path
import os
import sys
import urllib.request
import webbrowser

from flask import Flask, abort, jsonify, request, send_from_directory
from werkzeug.serving import make_server

from stocks import ths_quotes, ths_sync
from stocks.util import load_dotenv


WEB_DIR = Path(__file__).with_name("ths_web_assets")
_WORKBENCH_ID = "omg-ths-web"


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _request_symbols(key: str = "symbols") -> list[str]:
    symbols = _json_body().get(key)
    if not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols):
        abort(400)
    return symbols


def _ok(data):
    return jsonify({"ok": True, "data": data})


def _groups_response(groups, *, added_count=None):
    data = {"groups": groups, "status": ths_sync.get_status()}
    if added_count is not None:
        data["added_count"] = added_count
    return _ok(data)


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

    @app.before_request
    def local_only():
        host = request.host.split(":", 1)[0].strip("[]")
        if host not in {"127.0.0.1", "localhost"}:
            abort(403)
        if request.path.startswith("/api/"):
            if request.headers.get("X-OMG-Requested-With") != _WORKBENCH_ID:
                abort(403)
            if request.method in {"POST", "DELETE", "PUT", "PATCH"}:
                origin = request.headers.get("Origin")
                if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                    abort(403)
                if request.headers.get("Sec-Fetch-Site") == "cross-site":
                    abort(403)

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        return response

    @app.errorhandler(ths_sync.THSSyncError)
    def sync_error(error):
        try:
            status = ths_sync.get_status()
        except Exception:
            status = None
        payload = {"ok": False, "error": str(error)}
        if status is not None:
            payload["status"] = status
        return jsonify(payload), 400

    @app.errorhandler(400)
    def bad_request(_error):
        return jsonify({"ok": False, "error": "请求参数无效"}), 400

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify({"ok": False, "error": "请求内容过大"}), 413

    @app.errorhandler(403)
    def forbidden(_error):
        return jsonify({"ok": False, "error": "请求被本地安全策略拒绝"}), 403

    @app.errorhandler(404)
    def not_found(_error):
        return jsonify({"ok": False, "error": "接口不存在"}), 404

    @app.get("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.get("/workbench-ping")
    def workbench_ping():
        # 本地 file:// 复盘页的 Origin 为 null，只允许读取固定标识。
        return _WORKBENCH_ID, {"Access-Control-Allow-Origin": "null", "Content-Type": "text/plain"}

    @app.get("/styles.css")
    def styles():
        return send_from_directory(WEB_DIR, "styles.css")

    @app.get("/app.js")
    def script():
        return send_from_directory(WEB_DIR, "app.js")

    @app.get("/api/status")
    def status():
        return _ok(ths_sync.get_status())

    @app.get("/api/groups")
    def groups():
        return _ok({"groups": ths_sync.list_display_groups()})

    @app.get("/api/catalog")
    def catalog():
        return _ok(ths_quotes.catalog())

    @app.get("/api/etfs")
    def etfs():
        try:
            return _ok(ths_quotes.etf_catalog())
        except (OSError, ValueError):
            return _ok({})

    @app.get("/api/market")
    def market():
        return _ok(ths_quotes.market_summary())

    @app.get("/api/quotes")
    def quotes():
        groups = ths_sync.list_display_groups()
        if not groups and ths_sync.get_status()["cache_stale"]:
            return _ok({})
        group_id = request.args.get("group")
        group = next((g for g in groups if g["id"] == group_id), None)
        symbols = group["symbols"] if group else []
        return _ok(ths_quotes.quotes([*ths_quotes.INDEXES, *symbols]))

    @app.get("/api/intraday")
    def intraday():
        return _ok(ths_quotes.intraday(request.args.get("symbol", "")))

    @app.get("/api/daily")
    def daily():
        return _ok(ths_quotes.daily(request.args.get("symbol", "")))

    @app.post("/api/groups")
    def add_group():
        name = str(_json_body().get("name") or "").strip()
        return _groups_response(ths_sync.add_group(name))

    @app.delete("/api/groups/<group_id>")
    def remove_group(group_id):
        return _groups_response(ths_sync.remove_group(group_id))

    @app.post("/api/groups/<group_id>/symbols")
    def add_symbols(group_id):
        groups, count = ths_sync.add_symbols_with_count(group_id, _request_symbols())
        return _groups_response(groups, added_count=count)

    @app.delete("/api/groups/<group_id>/symbols")
    def remove_symbols(group_id):
        return _groups_response(ths_sync.remove_symbols(group_id, _request_symbols()))

    @app.put("/api/groups/<group_id>/order")
    def reorder_symbols(group_id):
        return _groups_response(
            ths_sync.reorder_symbols(group_id, _request_symbols("previous"), _request_symbols())
        )

    @app.patch("/api/symbols/<symbol>/groups")
    def update_symbol_groups(symbol):
        changes = _json_body().get("changes")
        if not isinstance(changes, dict) or not changes or not all(
            isinstance(selected, bool) for selected in changes.values()
        ):
            abort(400)
        return _groups_response(ths_sync.update_symbol_groups(symbol, changes))

    @app.post("/api/refresh")
    def refresh():
        return _groups_response(ths_sync.refresh())

    return app


def _existing_workbench(url: str) -> bool:
    req = urllib.request.Request(
        f"{url}/api/status",
        headers={"X-OMG-Requested-With": _WORKBENCH_ID},
    )
    try:
        with urllib.request.urlopen(req, timeout=1) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return (
        isinstance(payload, dict)
        and payload.get("ok") is True
        and isinstance(payload.get("data"), dict)
        and "group_count" in payload["data"]
    )


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    open_browser = "--no-browser" not in args
    load_dotenv()
    host = "127.0.0.1"
    try:
        port = int(os.getenv("OMG_THS_WEB_PORT") or "8765")
    except ValueError as exc:
        raise SystemExit("OMG_THS_WEB_PORT 必须是整数") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("OMG_THS_WEB_PORT 必须在 1..65535 之间")
    url = f"http://{host}:{port}"

    def reuse_workbench() -> bool:
        if not _existing_workbench(url):
            return False
        print(f"工作台已在运行：{url}")
        if open_browser:
            webbrowser.open(url)
        return True

    if reuse_workbench():
        return
    try:
        server = make_server(host, port, create_app(), threaded=True)
    except (OSError, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code != 1:
            raise
        if reuse_workbench():
            return
        raise SystemExit(
            f"工作台无法监听 {host}:{port}，请检查端口占用和权限，或设置 OMG_THS_WEB_PORT 后重试"
        ) from exc
    print(f"同花顺自选工作台：{url}")
    print("按 Ctrl+C 停止。账号与 Cookie 不会写入页面或仓库。")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
