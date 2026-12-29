import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


FIXTURE = Path(__file__).with_name("ths_bridge_fixture.py")


class TestTHSBridgeContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            importlib.metadata.distribution("ths-favorite")
        except importlib.metadata.PackageNotFoundError:
            raise unittest.SkipTest("需要安装 .[ths] 才能验证真实三方库契约")

    def run_bridge(self, payload, mode="normal"):
        with tempfile.TemporaryDirectory() as folder:
            completed = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", str(FIXTURE)],
                input=json.dumps({"payload": payload, "mode": mode}),
                encoding="utf-8", capture_output=True, timeout=20, check=True, cwd=folder,
                env={key: value for key, value in os.environ.items() if not key.startswith("OMG_")},
            )
        self.assertEqual(completed.stderr, "")
        result = json.loads(completed.stdout)
        self.assertEqual(result["files"], [])
        return result

    def push(self, operations, mode="normal"):
        return self.run_bridge(
            {"action": "push", "cookies": {"userid": "synthetic"}, "operations": operations},
            mode,
        )

    def test_review_fetches_only_builtin_self_stocks(self):
        result = self.run_bridge({
            "action": "fetch", "cookies": {"userid": "synthetic"}, "self_only": True,
        })
        self.assertTrue(result["response"]["ok"], result)
        group, = result["response"]["data"]["groups"]
        self.assertEqual(group["id"], "__selfstock__")
        self.assertEqual(group["symbols"], ["000001.ZS", "000001.SZ", "510300.SHETF"])
        self.assertEqual(result["writes"], [])

    def test_group_creation_and_deletion_use_real_library_methods(self):
        result = self.push([
            {"type": "add_group", "name": "新组"},
            {"type": "delete_group", "group": "0_1"},
        ])
        self.assertTrue(result["response"]["ok"], result)
        self.assertEqual([group["name"] for group in result["groups"].values()], ["新组"])
        self.assertEqual(len(result["writes"]), 2)
        self.assertEqual(result["response"]["data"]["groups"][0]["name"], "新组")

    def test_item_updates_preserve_same_code_in_other_markets(self):
        for group in ("0_1", "__selfstock__"):
            with self.subTest(group=group):
                result = self.push([
                    {"type": "add_items", "group": group, "symbols": ["600519.SH", "300750.CYB"]},
                    {"type": "remove_items", "group": group, "symbols": ["000001.SZ", "510300.SHETF"]},
                ])
                self.assertTrue(result["response"]["ok"], result)
                items = result["groups"]["0_1"]["items"] if group == "0_1" else result["self_items"]
                self.assertEqual(items, [["000001", "48"], ["600519", "17"], ["300750", "38"]])
                self.assertEqual(len(result["writes"]), 4)
                actual = next(item for item in result["response"]["data"]["groups"] if item["id"] == group)
                self.assertEqual(actual["symbols"], ["000001.ZS", "600519.SH", "300750.CYB"])

    def test_one_symbol_can_belong_to_self_and_custom_groups(self):
        for targets in (("__selfstock__", "0_1"), ("0_1", "__selfstock__")):
            with self.subTest(targets=targets):
                result = self.push([
                    {"type": "add_items", "group": group, "symbols": ["600519.SH"]}
                    for group in targets
                ])
                self.assertTrue(result["response"]["ok"], result)
                self.assertEqual(len(result["writes"]), 2)
                groups = result["response"]["data"]["groups"]
                self.assertCountEqual([group["id"] for group in groups], targets)
                for group in groups:
                    self.assertEqual(group["symbols"].count("600519.SH"), 1)

    def test_reorder_preserves_market_pairs_and_writes_one_versioned_list(self):
        previous = ["000001.ZS", "000001.SZ", "510300.SHETF"]
        symbols = [previous[1], previous[2], previous[0]]
        result = self.push([{
            "type": "reorder_items", "group": "__selfstock__", "previous": previous, "symbols": symbols,
        }])
        self.assertTrue(result["response"]["ok"], result)
        write, = result["writes"]
        self.assertEqual(write["path"], "/optdata/selfstock/open/api/v1/modify")
        self.assertEqual(write["params"]["version"], ["1"])
        self.assertEqual(write["params"]["selfstock"], ["000001|510300|000001,33|20|48"])
        groups = {g["id"]: g["symbols"] for g in result["response"]["data"]["groups"]}
        self.assertEqual(groups, {"__selfstock__": symbols, "0_1": previous})

    def test_reorder_rejects_stale_order_or_incomplete_data_and_never_replays(self):
        previous = ["000001.ZS", "000001.SZ", "510300.SHETF"]
        op = {"type": "reorder_items", "group": "__selfstock__", "previous": previous,
              "symbols": previous[::-1]}
        for mode, changes in (
            ("normal", {"previous": [previous[1], previous[0], previous[2]]}),
            ("normal", {"symbols": previous[:-1]}),
            ("normal", {"group": "0_1"}),
            ("partial_v1", {}), ("no_version", {}), ("conflict", {}),
        ):
            with self.subTest(mode=mode, changes=changes):
                result = self.push([{**op, **changes}], mode=mode)
                self.assertFalse(result["response"]["ok"])
                self.assertEqual(len(result["writes"]), 1 if mode == "conflict" else 0)
                self.assertEqual(result["self_items"], result["groups"]["0_1"]["items"])

    def test_partial_failure_stops_remaining_writes_without_replay(self):
        result = self.push(
            [{"type": "add_items", "group": "0_1", "symbols": ["600519.SH", "300750.CYB", "600036.SH"]}],
            mode="fail_second_write",
        )
        self.assertFalse(result["response"]["ok"])
        self.assertEqual(len(result["writes"]), 2)
        self.assertIn(["600519", "17"], result["groups"]["0_1"]["items"])
        self.assertNotIn(["600036", "17"], result["groups"]["0_1"]["items"])

    def test_auth_failure_does_not_replay_write(self):
        result = self.push(
            [{"type": "add_items", "group": "0_1", "symbols": ["600519.SH"]}],
            mode="auth_error",
        )
        self.assertFalse(result["response"]["ok"])
        self.assertEqual(len(result["writes"]), 1)

    def test_forbidden_self_stock_write_with_short_cookie_stops_without_leaking_url(self):
        result = self.run_bridge({
            "action": "push",
            "cookies": {"userid": "synthetic", "flag": "0"},
            "operations": [
                {"type": "add_items", "group": "__selfstock__", "symbols": ["002439.SZ", "600519.SH"]},
            ],
        }, mode="forbidden")
        self.assertFalse(result["response"]["ok"])
        self.assertEqual(len(result["writes"]), 1)
        self.assertEqual(result["writes"][0]["params"], {"op": ["add"], "stockcode": ["002439_33"]})
        error = result["response"]["error"]
        self.assertIn("登录", error)
        self.assertNotIn("https://", error)
        self.assertNotIn("4***3", error)

    def test_login_failure_redacts_session_created_inside_library(self):
        result = self.run_bridge(
            {"action": "login", "username": "session", "password": "sign"}, mode="login_error"
        )
        self.assertFalse(result["response"]["ok"])
        error = result["response"]["error"]
        self.assertNotIn("new-session-secret", error)
        self.assertNotIn("new-user-secret", error)
        self.assertIn("***", error)

    def test_login_returns_cookies_without_library_disk_cache_or_logs(self):
        result = self.run_bridge(
            {"action": "login", "username": "synthetic", "password": "synthetic-password"}
        )
        self.assertTrue(result["response"]["ok"], result)
        self.assertEqual(
            result["response"]["data"]["cookies"],
            {"userid": "new-user-secret", "sessionid": "new-session-secret"},
        )


if __name__ == "__main__":
    unittest.main()
