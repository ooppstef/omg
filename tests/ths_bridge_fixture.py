"""以真实 ths-favorite 和模拟 HTTP 传输验证桥接契约，不连接同花顺。"""

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import quoteattr

import requests


def run():
    data = json.load(sys.stdin)
    payload = data["payload"]
    mode = data.get("mode", "normal")
    bridge_path = Path(__file__).resolve().parents[1] / "stocks" / "ths_bridge.py"
    spec = importlib.util.spec_from_file_location("ths_bridge", bridge_path)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)

    initial = [["000001", "48"], ["000001", "33"], ["510300", "20"]]
    groups = {"0_1": {"name": "观察", "items": [item[:] for item in initial]}}
    self_items = [item[:] for item in initial]
    writes = []
    version = 1

    def response(request, body, *, xml=False):
        result = requests.Response()
        result.status_code = 200
        result.request = request
        result.url = request.url
        result._content = (body if xml else json.dumps(body)).encode("utf-8")
        result.encoding = "utf-8"
        return result

    def send(_adapter, request, **kwargs):
        nonlocal version
        url = urlsplit(request.url)
        query = parse_qs(url.query)
        body = parse_qs(request.body or "")

        if url.hostname == "auth.10jqka.com.cn":
            reqtype = query["reqtype"][0]
            if reqtype == "do_rsa":
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import rsa

                key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                pem = key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode("ascii")
                return response(
                    request, f'<root><ret code="0"/><item pubkey={quoteattr(pem)}/></root>',
                    xml=True,
                )
            if reqtype == "unified_login":
                return response(
                    request,
                    '<root><ret code="0"/><item userid="new-user-secret" '
                    'sessionid="new-session-secret" account="dummy"/></root>',
                    xml=True,
                )
            if reqtype == "mainverify":
                if mode == "login_error":
                    raise requests.ConnectionError(f"offline failure: {request.url}")
                return response(
                    request, '<root><ret code="0"/><item passport="signvalid=new-sign"/></root>',
                    xml=True,
                )
        if url.hostname == "upass.10jqka.com.cn":
            result = response(request, "")
            result.cookies.set("userid", "new-user-secret")
            result.cookies.set("sessionid", "new-session-secret")
            return result

        if url.path == "/optdata/selfgroup/open/api/group/v1/query":
            rows = [
                {
                    "id": group_id,
                    "name": group["name"],
                    "content": "|".join(item[0] for item in group["items"])
                    + "," + "|".join(item[1] for item in group["items"]),
                }
                for group_id, group in groups.items()
            ]
            return response(
                request, {"status_code": 0, "data": {"version": version, "group_list": rows}}
            )
        if url.path == "/selfstock_detail":
            return response(request, '<root><ret code="0"/><item version="1"/></root>', xml=True)
        if url.path == "/newcircle/group/getSelfStockWithMarket/":
            return response(
                request,
                {"errorCode": 0, "result": [{"code": code, "marketid": market} for code, market in self_items]},
            )
        if url.path == "/optdata/selfstock/open/api/v1/query":
            items = self_items[:-1] if mode == "partial_v1" else self_items
            codes, markets = zip(*items)
            return response(request, {"status_code": 0, "data": {
                "version": "" if mode == "no_version" else version,
                "selfstock": "|".join(codes) + "|," + "|".join(markets) + "|",
                "num": len(items),
            }})

        supported_writes = {
            "/optdata/selfgroup/open/api/group/v1/add",
            "/optdata/selfgroup/open/api/group/v1/delete",
            "/optdata/selfgroup/open/api/content/v1/add",
            "/optdata/selfgroup/open/api/content/v1/delete",
            "/newcircle/group/modifySelfStock/",
            "/optdata/selfstock/open/api/v1/modify",
        }
        if url.path not in supported_writes:
            raise AssertionError(f"未预期的接口：{url.path}")
        writes.append({"path": url.path, "params": body or query})
        if url.path == "/newcircle/group/modifySelfStock/":
            from config import DEFAULT_HEADERS

            if mode == "forbidden" or request.headers.get("User-Agent") != DEFAULT_HEADERS["User-Agent"]:
                denied = response(request, "")
                denied.status_code = 403
                denied.reason = "Forbidden"
                return denied
        if mode == "fail_second_write" and len(writes) == 2:
            raise requests.ConnectionError("offline write failure")
        if mode == "auth_error":
            return response(
                request, {"status_code": 403, "status_msg": "unauthorized", "data": {}}
            )
        if body:
            assert body["version"] == [str(version)]
        if mode == "conflict":
            return response(request, {"status_code": 1, "status_msg": "版本冲突"})
        version += 1
        result = {"version": version}
        if url.path.endswith("/group/v1/add"):
            groups["0_2"] = {"name": body["name"][0], "items": []}
            result["group_id"] = "0_2"
        elif url.path.endswith("/group/v1/delete"):
            del groups[body["ids"][0]]
        elif url.path == "/optdata/selfstock/open/api/v1/modify":
            codes, markets = body["selfstock"][0].split(",")
            self_items[:] = [list(item) for item in zip(codes.split("|"), markets.split("|"), strict=True)]
            assert body["num"] == [str(len(self_items))]
        else:
            if url.path == "/newcircle/group/modifySelfStock/":
                item = query["stockcode"][0].rsplit("_", 1)
                items = self_items
                adding = query["op"] == ["add"]
            else:
                item = body["content"][0].split(",")
                items = groups[body["id"][0]]["items"]
                adding = url.path.endswith("/add")
            if adding and item not in items:
                items.append(item)
            elif not adding:
                items[:] = [entry for entry in items if entry != item]
        return response(request, {"status_code": 0, "errorCode": 0, "data": result})

    output = io.StringIO()
    with (
        patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
        patch.object(requests.adapters.HTTPAdapter, "send", send),
        patch("requests.sessions.get_netrc_auth", return_value=None),
        redirect_stdout(output),
    ):
        code = bridge.main()
    print(json.dumps({
        "code": code,
        "response": json.loads(output.getvalue()),
        "writes": writes,
        "groups": groups,
        "self_items": self_items,
        "files": [path.name for path in Path.cwd().iterdir()],
    }, ensure_ascii=False))


if __name__ == "__main__":
    run()
