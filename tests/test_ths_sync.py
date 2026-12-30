from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from stocks import ths_bridge, ths_quotes, ths_sync, ths_web


def _remote_group(group_id, name, symbols, readonly=False):
    return {
        "id": group_id,
        "name": name,
        "symbols": symbols,
        "readonly": readonly,
    }


def _local_group(local_id, name, symbols, ths_id=None, readonly=False):
    return {
        "id": local_id,
        "name": name,
        "ths_id": ths_id,
        "symbols": symbols,
        "readonly": readonly,
    }


def _seed_watchlist(groups):
    ths_sync._save_watchlist(groups, account_key=ths_sync._settings()["account_key"])


class TestTHSValidation(unittest.TestCase):
    def test_quotes_preserve_market_and_convert_amount(self):
        self.assertEqual(ths_quotes._secid("000001.SZ"), "sz000001")
        self.assertEqual(ths_quotes._secid("000001.ZS"), "sh000001")
        self.assertEqual(ths_quotes._secid("510300.SHETF"), "sh510300")
        self.assertIsNone(ths_quotes._secid("883957.ZS"))
        fields = [""] * 39
        fields[1:6] = ["样本ETF", "510300", "4.065", "4.078", "4.090"]
        fields[30:35] = ["20261221150000", "-0.013", "-0.32", "4.09", "4.06"]
        fields[37:39] = ["462114", "1.79"]
        raw = 'v_sh510300="' + "~".join(fields) + '";\nv_pv_none_match="";'
        row = ths_quotes._parse_quotes(raw)["sh510300"]
        self.assertEqual(row["price"], 4.065)
        self.assertEqual(row["previous_close"], 4.078)
        self.assertEqual(row["pct"], -0.32)
        self.assertEqual(row["amount"], 4621140000)
        self.assertEqual(row["as_of"], "2026-12-21T15:00:00+08:00")
        self.assertNotIn("seal_amount", row)

    def test_seal_amount_uses_quoted_limit_and_bid_lots(self):
        for code, previous, limit, pct, yuan in (
            ("sh600001", "10.00", "10.50", "5.00", 10_500_000),
            ("sz000590", "7.34", "8.07", "9.95", 8_070_000),
            ("sz300779", "26.99", "32.39", "20.01", 32_390_000),
            ("bj920978", "10.00", "13.00", "30.00", 13_000_000),
        ):
            with self.subTest(code=code, pct=pct):
                fields = [""] * 48
                fields[3:5] = [limit, previous]
                fields[9:11] = [limit, "10000"]
                fields[20], fields[32], fields[47] = "0", pct, limit
                raw = f'v_{code}="' + "~".join(fields) + '";'
                row = ths_quotes._parse_quotes(raw)[code]
                self.assertEqual(row["seal_amount"], yuan)

    def test_no_seal_when_below_limit_opened_or_missing_bid(self):
        for index, value in (
            (47, "12.00"), (47, "-1"), (47, ""), (3, "10.99"), (9, "10.99"),
            (10, "0"), (10, "-"), (20, "300"), (20, "-"),
        ):
            with self.subTest(index=index, value=value):
                fields = [""] * 48
                fields[3:5] = ["11.00", "10.00"]
                fields[9:11] = ["11.00", "10000"]
                fields[20], fields[32], fields[47] = "0", "10.00", "11.00"
                fields[index] = value
                raw = 'v_sz300001="' + "~".join(fields) + '";'
                row = ths_quotes._parse_quotes(raw)["sz300001"]
                self.assertNotIn("seal_amount", row)

    def test_intraday_uses_latest_session_and_omits_lunch_and_after_hours(self):
        rows = [
            {"day": "2026-12-18 15:00:00", "close": "3.8"},
            {"day": "2026-12-21 09:31:00", "open": "4", "close": "4.01"},
            {"day": "2026-12-21 11:30:00", "close": "4.05"},
            {"day": "2026-12-21 12:00:00", "close": "4.9"},
            {"day": "2026-12-21 13:01:00", "close": "4.08"},
            {"day": "2026-12-21 15:00:00", "close": "4.1"},
            {"day": "2026-12-21 15:30:00", "close": "4.2"},
        ]
        self.assertEqual(ths_quotes._parse_intraday(rows), {
            "date": "2026-12-21", "points": [(0, 4.0), (1, 4.01), (120, 4.05), (121, 4.08), (240, 4.1)],
        })
        self.assertIsNone(ths_quotes._parse_intraday([]))

    def test_daily_keeps_sixty_sessions_with_warmup_for_mas(self):
        rows = [(f"day-{i}", i + .2, i, i + .5, i - .5, 100) for i in range(1, 80)]
        bars = ths_quotes._parse_daily(rows)
        self.assertEqual(len(bars), 60)
        self.assertEqual(bars[0], {
            "date": "day-20", "open": 20.2, "close": 20, "high": 20.5, "low": 19.5,
            "ma5": 18, "ma10": 15.5, "ma20": 10.5,
        })
        self.assertEqual(bars[-1]["ma20"], 69.5)
        short = ths_quotes._parse_daily(rows[:5])
        self.assertIsNone(short[3]["ma5"])
        self.assertEqual(short[4]["ma5"], 3)
        self.assertIsNone(short[4]["ma10"])
        self.assertIsNone(ths_quotes._parse_daily([("bad", 3, "-", 4, 2)]))

    def test_remote_group_gets_stable_local_id_and_binding(self):
        groups = ths_sync._validate_groups(
            [_remote_group("0_1", "观察", ["600519.sh"])], source="同花顺"
        )
        self.assertEqual(groups[0]["id"], "0_1")
        self.assertEqual(groups[0]["ths_id"], "0_1")
        self.assertEqual(groups[0]["symbols"], ["600519.SH"])

    def test_local_group_does_not_treat_local_id_as_remote_id(self):
        groups = ths_sync._validate_groups(
            [_local_group("local:abc", "本地", ["000001.SZ"])], source="本地"
        )
        self.assertEqual(groups[0]["id"], "local:abc")
        self.assertIsNone(groups[0]["ths_id"])

    def test_bridge_serializes_groups_without_third_party_objects(self):
        item = types.SimpleNamespace(code="600519", market="SH")
        group = types.SimpleNamespace(
            group_id="0_1", name="观察", items=[item, item], readonly=False
        )
        self.assertEqual(
            ths_bridge._serialize_groups({"观察": group}),
            [_remote_group("0_1", "观察", ["600519.SH"])],
        )

    def test_bridge_preserves_protocol_market_suffixes(self):
        for market in ("SHETF", "SZETF", "CYB", "KC", "ST"):
            with self.subTest(market=market):
                self.assertEqual(ths_bridge._symbol("000001", market), f"000001.{market}")


class TestTHSSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(
            os.environ,
            {
                "OMG_DATA_DIR": self.tmp.name,
                "OMG_THS_USERNAME": "test-user",
                "OMG_THS_PASSWORD": "secret",
            },
            clear=True,
        )
        self.env.start()
        self.dotenv = patch.object(ths_sync, "load_dotenv", return_value=None)
        self.dotenv.start()
        ths_sync._MEMORY_COOKIES = None
        _seed_watchlist([])

    def tearDown(self):
        ths_sync._MEMORY_COOKIES = None
        self.dotenv.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_v2_watchlist_without_state_requires_refresh(self):
        path = ths_sync._watchlist_path()
        path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "groups": [_remote_group("0_1", "观察", ["600519.SH"])],
                    "review_groups": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        data = ths_sync._load_watchlist()
        self.assertEqual(data["groups"][0]["name"], "观察")
        self.assertTrue(data["cache_stale"])

    def test_display_groups_hide_stale_cache_but_internal_list_keeps_it(self):
        group = _local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")
        ths_sync._save_watchlist(
            [group],
            cache_stale=True,
            account_key=ths_sync._settings()["account_key"],
        )

        self.assertEqual(ths_sync.list_groups()[0]["symbols"], ["600519.SH"])
        self.assertEqual(ths_sync.list_display_groups(), [])

    def test_v3_cache_requires_refresh_before_editing_market_codes(self):
        path = ths_sync._watchlist_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(
            version=3,
            groups=[_remote_group("0_1", "观察", ["510300.SH"])],
            review_groups=[{"id": "review:a", "name": "副本", "symbols": ["510300.SH"]}],
        )
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(ths_sync.get_status()["cache_stale"])
        with patch.object(ths_sync, "_remote_call") as remote:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "请先从同花顺刷新"):
                ths_sync.remove_symbols("0_1", ["510300.SH"])
        remote.assert_not_called()
        with patch.object(
            ths_sync, "_fetch_remote",
            return_value=[_remote_group("0_1", "观察", ["510300.SHETF"])],
        ):
            ths_sync.refresh()
        self.assertFalse(ths_sync.get_status()["cache_stale"])
        self.assertEqual(ths_sync.list_groups()[0]["symbols"], ["510300.SHETF"])
        self.assertEqual(len(ths_sync.list_groups()), 1)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["review_groups"], data["review_groups"])

    def test_v2_watchlist_uses_old_remote_snapshot(self):
        path = ths_sync._watchlist_path()
        path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "groups": [_remote_group("0_1", "本地修改", ["300750.SZ"])],
                    "review_groups": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        state_path = ths_sync.paths.data_file("ths_sync_state.json")
        state_path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "last_sync_at": "2026-01-01T00:00:00+00:00",
                    "remote": [_remote_group("0_1", "云端快照", ["600519.SH"])],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        data = ths_sync._load_watchlist()
        self.assertEqual(data["groups"][0]["name"], "云端快照")
        self.assertEqual(data["groups"][0]["symbols"], ["600519.SH"])
        self.assertTrue(data["cache_stale"])

    def test_legacy_copies_are_archived_without_cloud_access_or_name_conflicts(self):
        path = ths_sync._watchlist_path()
        copies = [{"id": "review:a", "name": "观察", "symbols": ["000001.SZ"]}]
        saved = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**saved, "review_groups": copies}), encoding="utf-8")
        self.assertEqual(ths_sync.list_groups(), [])
        self.assertNotIn("review_count", ths_sync.get_status())
        with patch.object(ths_sync, "_remote_call", return_value={
            "groups": [_remote_group("0_1", "观察", [])],
        }) as remote:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "分组不存在"):
                ths_sync.add_symbols("review:a", ["600519.SH"])
            groups = ths_sync.add_group("观察")
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["symbols"], [])
            self.assertEqual(remote.call_count, 1)
            self.assertEqual(remote.call_args.kwargs["operations"], [
                {"type": "add_group", "name": "观察"}
            ])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["review_groups"], copies)

    def test_review_reads_starred_id_without_overwriting_other_groups(self):
        _seed_watchlist([_local_group("a", "观察", ["000001.SZ"], "0_1")])
        before = ths_sync._watchlist_path().read_bytes()
        custom = _remote_group("0_1", "我的自选", ["000001.SZ"])
        starred = _remote_group("__selfstock__", "星标", ["600519.SH"])
        with patch.object(ths_sync, "_remote_call", side_effect=[
            {"groups": [custom, starred]}, {"groups": [custom]}, {"groups": [{**starred, "symbols": []}]},
        ]) as remote:
            self.assertEqual(ths_sync.fetch_self_stocks(), ["600519.SH"])
            self.assertIsNone(ths_sync.fetch_self_stocks())
            self.assertEqual(ths_sync.fetch_self_stocks(), [])
            with patch.dict(os.environ, {"OMG_THS_USERNAME": "", "OMG_THS_PASSWORD": ""}):
                self.assertIsNone(ths_sync.fetch_self_stocks())
            self.assertEqual(remote.call_count, 3)
            self.assertTrue(all(c.kwargs["self_only"] for c in remote.call_args_list))
        self.assertEqual(ths_sync._watchlist_path().read_bytes(), before)

    def test_refresh_does_not_reuse_an_id_when_a_group_name_moves(self):
        first = _remote_group("0_1", "观察", [])
        renamed = _remote_group("0_1", "长期", [])
        new = _remote_group("0_2", "观察", [])
        with patch.object(ths_sync, "_remote_call", side_effect=[
            {"groups": [first]}, {"groups": [renamed, new]}, {"groups": [renamed]},
        ]) as remote:
            original = ths_sync.refresh()[0]
            kept, created = ths_sync.refresh()
            self.assertEqual(kept["id"], original["id"])
            self.assertNotEqual(kept["id"], created["id"])
            ths_sync.remove_group(created["id"])
        self.assertEqual(remote.call_args.kwargs["operations"][0]["group"], "0_2")

    def test_switching_cookie_account_blocks_old_edits(self):
        first = _remote_group("0_1", "观察", ["600519.SH"])
        second = _remote_group("0_1", "其他", [])
        with patch.object(ths_sync, "_remote_call", side_effect=[
            {"groups": [first]}, {"groups": [second]},
        ]) as remote:
            os.environ["OMG_THS_COOKIES"] = "userid=first-account; sessionid=first-session"
            original = ths_sync.refresh()[0]
            saved = ths_sync._watchlist_path().read_text(encoding="utf-8")
            self.assertNotIn("first-account", saved)
            self.assertNotIn("first-session", saved)
            os.environ["OMG_THS_COOKIES"] = "sessionid=new-session; userid=first-account"
            self.assertFalse(ths_sync.get_status()["cache_stale"])
            os.environ["OMG_THS_COOKIES"] = "userid=second-account; sessionid=another"
            self.assertTrue(ths_sync.get_status()["cache_stale"])
            self.assertEqual(ths_sync.list_groups()[0]["name"], "观察")
            self.assertEqual(ths_sync.list_display_groups(), [])
            for fn, args in (
                (ths_sync.add_group, ("新组",)),
                (ths_sync.update_symbol_groups, ("600519.SH", {original["id"]: False})),
                (ths_sync.remove_group, (original["id"],)),
                (ths_sync.add_symbols, (original["id"], ["000001.SZ"])),
                (ths_sync.remove_symbols, (original["id"], ["600519.SH"])),
            ):
                with self.subTest(fn=fn.__name__), self.assertRaisesRegex(
                    ths_sync.THSSyncError, "先从同花顺刷新"
                ):
                    fn(*args)
            self.assertEqual(remote.call_count, 1)
            current, = ths_sync.refresh()
            self.assertNotEqual(current["id"], original["id"])
            self.assertFalse(ths_sync.get_status()["cache_stale"])
            with self.assertRaisesRegex(ths_sync.THSSyncError, "分组不存在"):
                ths_sync.remove_group(original["id"])
            self.assertEqual(remote.call_count, 2)

    def test_password_account_switch_requires_new_login_on_refresh(self):
        with patch.object(ths_sync, "_run_bridge", side_effect=[
            {"cookies": {"userid": "A"}}, {"groups": []},
            {"cookies": {"userid": "B"}}, {"groups": []},
        ]) as bridge:
            ths_sync.refresh()
            os.environ["OMG_THS_USERNAME"] = "second-account"
            self.assertTrue(ths_sync.get_status()["cache_stale"])
            ths_sync.refresh()
        self.assertEqual(bridge.call_args.args[0]["cookies"], {"userid": "B"})
        self.assertNotIn("second-account", ths_sync._watchlist_path().read_text())

    def test_cookie_without_userid_tracks_session_but_not_cookie_order(self):
        os.environ["OMG_THS_COOKIES"] = "sessionid=first; flag=1"
        with patch.object(ths_sync, "_remote_call", return_value={"groups": []}):
            ths_sync.refresh()
        os.environ["OMG_THS_COOKIES"] = "flag=1; sessionid=first"
        self.assertFalse(ths_sync.get_status()["cache_stale"])
        os.environ["OMG_THS_COOKIES"] = "flag=1; sessionid=second"
        self.assertTrue(ths_sync.get_status()["cache_stale"])
        self.assertNotIn("first", ths_sync._watchlist_path().read_text())

    def test_expired_login_retries_fetch_once_with_fresh_cookies(self):
        with patch.object(ths_sync, "_run_bridge", side_effect=[
            {"cookies": {"userid": "A", "sessionid": "expired"}},
            ths_sync.THSSyncError("401"),
            {"cookies": {"userid": "A", "sessionid": "current"}},
            {"groups": []},
        ]) as bridge:
            ths_sync.refresh()
        calls = [c.args[0] for c in bridge.call_args_list]
        self.assertEqual([p["action"] for p in calls], ["login", "fetch", "login", "fetch"])
        self.assertEqual(calls[-1]["cookies"]["sessionid"], "current")
        self.assertNotIn("password", calls[-1])
        self.assertNotIn("account_key", calls[-1])

    def test_v4_cache_cannot_be_edited_without_refresh(self):
        path = ths_sync._watchlist_path()
        path.write_text(json.dumps({
            "version": 4, "groups": [_remote_group("0_1", "观察", ["600519.SH"])],
            "cache_stale": False,
        }), encoding="utf-8")
        with patch.object(ths_sync, "_remote_call") as remote:
            self.assertTrue(ths_sync.get_status()["cache_stale"])
            with self.assertRaisesRegex(ths_sync.THSSyncError, "先从同花顺刷新"):
                ths_sync.remove_group("0_1")
        remote.assert_not_called()

    def test_add_symbols_deduplicates_normalized_input_and_skips_empty_push(self):
        group = _remote_group("0_1", "观察", ["600519.SH"])
        updated = _remote_group("0_1", "观察", ["600519.SH", "000001.SZ", "000001.ZS"])
        with patch.object(ths_sync, "_remote_call", side_effect=[
            {"groups": [group]}, {"groups": [updated]},
        ]) as remote:
            group_id = ths_sync.refresh()[0]["id"]
            ths_sync.add_symbols(group_id, ["600519.sh", "600519.SH"])
            ths_sync.add_symbols(group_id, ["000001.sz", "600519.SH", "000001.ZS", "000001.SZ"])
        self.assertEqual(remote.call_count, 2)
        self.assertEqual(remote.call_args.kwargs["operations"][0]["symbols"], ["000001.SZ", "000001.ZS"])

    def test_membership_waits_for_all_additions_before_removing(self):
        symbol = "510300.SHETF"
        _seed_watchlist([
            _local_group("a", "原组", [symbol], "0_1"),
            _local_group("b", "观察", [], "0_2"),
            _local_group("c", "我的自选", [], "__selfstock__"),
        ])
        partial = [
            _remote_group("0_1", "原组", [symbol]),
            _remote_group("0_2", "观察", [symbol]),
            _remote_group("__selfstock__", "我的自选", []),
        ]
        with patch.object(ths_sync, "_remote_call", return_value={"groups": partial}) as remote:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "未确认全部新增"):
                ths_sync.update_symbol_groups(symbol, {"a": False, "b": True, "c": True})
            self.assertEqual(remote.call_count, 1)
            self.assertEqual(remote.call_args.kwargs["operations"], [
                {"type": "add_items", "group": "0_2", "symbols": [symbol]},
                {"type": "add_items", "group": "__selfstock__", "symbols": [symbol]},
            ])
        self.assertEqual(ths_sync.list_groups()[0]["symbols"], [symbol])
        self.assertTrue(ths_sync.get_status()["cache_stale"])

    def test_membership_rejects_unconfirmed_removal_after_addition(self):
        symbol = "600519.SH"
        _seed_watchlist([
            _local_group("a", "原组", [symbol], "0_1"),
            _local_group("b", "观察", [], "0_2"),
        ])
        readback = [
            _remote_group("0_1", "原组", [symbol]),
            _remote_group("0_2", "观察", [symbol]),
        ]
        with patch.object(ths_sync, "_remote_call", return_value={"groups": readback}) as remote:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "未确认全部分组变更"):
                ths_sync.update_symbol_groups(symbol, {"a": False, "b": True})
        self.assertEqual(remote.call_count, 2)
        self.assertTrue(ths_sync.get_status()["cache_stale"])
        self.assertEqual(ths_sync.list_display_groups(), [])

    def test_membership_rejects_readonly_before_submitting_anything(self):
        _seed_watchlist([
            _local_group("a", "观察", [], "0_1"),
            _local_group("b", "动态", ["600519.SH"], "0_2", readonly=True),
        ])
        with patch.object(ths_sync, "_remote_call") as remote:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "只读"):
                ths_sync.update_symbol_groups("600519.SH", {"a": True, "b": False})
            remote.assert_not_called()

    def test_add_group_writes_to_remote_immediately(self):
        final_remote = [_remote_group("0_3", "新组", [])]
        with patch.object(
            ths_sync, "_remote_call", return_value={"groups": final_remote}
        ) as remote_call:
            groups = ths_sync.add_group("新组")
        self.assertEqual(
            remote_call.call_args.kwargs["operations"],
            [{"type": "add_group", "name": "新组"}],
        )
        self.assertEqual(ths_sync._find_group(groups, "新组")["ths_id"], "0_3")

    def test_remove_group_writes_delete_immediately(self):
        _seed_watchlist(
            [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        )
        with patch.object(
            ths_sync, "_remote_call", return_value={"groups": []}
        ) as remote_call:
            groups = ths_sync.remove_group("local:a")
        self.assertEqual(
            remote_call.call_args.kwargs["operations"],
            [{"type": "delete_group", "group": "0_1", "name": "观察"}],
        )
        self.assertEqual(groups, [])

    def test_add_symbols_writes_add_items_immediately(self):
        _seed_watchlist(
            [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        )
        final_remote = [_remote_group("0_1", "观察", ["600519.SH", "300750.SZ"])]
        with patch.object(
            ths_sync, "_remote_call", return_value={"groups": final_remote}
        ) as remote_call:
            groups = ths_sync.add_symbols("local:a", ["300750.SZ"])
        self.assertEqual(
            remote_call.call_args.kwargs["operations"],
            [{"type": "add_items", "group": "0_1", "symbols": ["300750.SZ"]}],
        )
        self.assertEqual(
            ths_sync._find_group(groups, "观察")["symbols"],
            ["600519.SH", "300750.SZ"],
        )

    def test_reorder_requires_current_editable_self_group_and_exact_permutation(self):
        previous = ["000001.ZS", "000001.SZ", "510300.SHETF"]
        _seed_watchlist([
            _local_group("own", "我的自选", previous, ths_id=ths_sync.SELF_STOCK_ID),
            _local_group("other", "其他", previous, ths_id="0_1"),
            _local_group("locked", "只读", previous, ths_id="1_1", readonly=True),
        ])
        with patch.object(ths_sync, "_remote_call") as remote:
            for group_id, before, after in (
                ("other", previous, previous[::-1]), ("locked", previous, previous[::-1]),
                ("own", previous[::-1], previous), ("own", previous, previous[:-1]),
                ("own", previous, previous[:2] + [previous[0]]),
                ("own", previous, previous[:2] + ["510300.SH"]),
            ):
                with self.subTest(group_id=group_id, before=before, after=after):
                    with self.assertRaises(ths_sync.THSSyncError):
                        ths_sync.reorder_symbols(group_id, before, after)
            self.assertEqual(ths_sync.reorder_symbols("own", previous, previous), ths_sync.list_groups())
        remote.assert_not_called()
        self.assertFalse(ths_sync.get_status()["cache_stale"])

    def test_remove_symbols_writes_remove_items_immediately(self):
        _seed_watchlist(
            [
                _local_group(
                    "local:a", "观察", ["600519.SH", "000001.SZ"], ths_id="0_1"
                )
            ]
        )
        final_remote = [_remote_group("0_1", "观察", ["600519.SH"])]
        with patch.object(
            ths_sync, "_remote_call", return_value={"groups": final_remote}
        ) as remote_call:
            groups = ths_sync.remove_symbols("local:a", ["000001.SZ"])
        self.assertEqual(
            remote_call.call_args.kwargs["operations"],
            [{"type": "remove_items", "group": "0_1", "symbols": ["000001.SZ"]}],
        )
        self.assertEqual(ths_sync._find_group(groups, "观察")["symbols"], ["600519.SH"])

    def test_remove_symbols_rejects_partial_cloud_readback(self):
        _seed_watchlist(
            [
                _local_group(
                    "local:a", "观察", ["600519.SH", "000001.SZ"], ths_id="0_1"
                )
            ]
        )
        partial = [_remote_group("0_1", "观察", ["600519.SH"])]
        with patch.object(
            ths_sync, "_remote_call", return_value={"groups": partial}
        ) as remote_call:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "未确认全部移除"):
                ths_sync.remove_symbols("local:a", ["600519.SH", "000001.SZ"])

        self.assertEqual(
            remote_call.call_args.kwargs["operations"],
            [{
                "type": "remove_items", "group": "0_1",
                "symbols": ["600519.SH", "000001.SZ"],
            }],
        )
        self.assertEqual(
            ths_sync._find_group(ths_sync.list_groups(), "观察")["symbols"],
            ["600519.SH"],
        )
        self.assertTrue(ths_sync.get_status()["cache_stale"])

    def test_failed_remote_write_does_not_change_cache(self):
        _seed_watchlist(
            [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        )
        with patch.object(
            ths_sync,
            "_remote_call",
            side_effect=ths_sync.THSSyncError("remote failed"),
        ):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "remote failed"):
                ths_sync.add_symbols("local:a", ["300750.SZ"])
        self.assertEqual(
            ths_sync._find_group(ths_sync._load_watchlist()["groups"], "观察")["symbols"],
            ["600519.SH"],
        )
        self.assertTrue(ths_sync.get_status()["cache_stale"])
        with self.assertRaisesRegex(ths_sync.THSSyncError, "请先从同花顺刷新"):
            ths_sync.add_symbols("local:a", ["300750.SZ"])
        remote = [_remote_group("0_1", "观察", ["600519.SH"])]
        with patch.object(ths_sync, "_fetch_remote", return_value=remote):
            ths_sync.refresh()
        self.assertFalse(ths_sync.get_status()["cache_stale"])

    def test_missing_credentials_do_not_mark_cache_stale(self):
        _seed_watchlist(
            [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        )
        with patch.dict(os.environ, {"OMG_DATA_DIR": self.tmp.name}, clear=True):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "请在 .env 配置"):
                ths_sync.add_symbols("local:a", ["300750.SZ"])
        self.assertFalse(ths_sync.get_status()["cache_stale"])

    def test_disk_failure_before_write_prevents_remote_submission(self):
        with (
            patch.object(ths_sync, "_save_private_json", side_effect=OSError("disk full")),
            patch.object(ths_sync, "_remote_call") as remote,
        ):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "本地缓存保存失败"):
                ths_sync.add_group("新组")
        remote.assert_not_called()
        self.assertFalse(ths_sync.get_status()["cache_stale"])

    def test_disk_failure_after_write_keeps_persistent_stale_state(self):
        _seed_watchlist(
            [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        )
        original_save = ths_sync._save_private_json
        submitted = False

        def save(path, data):
            if submitted:
                raise OSError("disk full")
            return original_save(path, data)

        def remote(*args, **kwargs):
            nonlocal submitted
            self.assertTrue(ths_sync.get_status()["cache_stale"])
            submitted = True
            return {"groups": [_remote_group("0_1", "观察", ["600519.SH", "300750.SZ"])]}

        with (
            patch.object(ths_sync, "_save_private_json", side_effect=save),
            patch.object(ths_sync, "_remote_call", side_effect=remote),
        ):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "本地缓存保存失败"):
                ths_sync.add_symbols("local:a", ["300750.SZ"])
        persisted = json.loads(ths_sync._watchlist_path().read_text(encoding="utf-8"))
        self.assertTrue(persisted["cache_stale"])
        self.assertEqual(persisted["groups"][0]["symbols"], ["600519.SH"])
        with patch.object(ths_sync, "_remote_call") as blocked:
            with self.assertRaisesRegex(ths_sync.THSSyncError, "请先从同花顺刷新"):
                ths_sync.add_symbols("local:a", ["000001.SZ"])
        blocked.assert_not_called()
        self.assertTrue(ths_sync.get_status()["cache_stale"])
        with patch.object(
            ths_sync, "_fetch_remote",
            return_value=[_remote_group("0_1", "观察", ["600519.SH", "300750.SZ"])],
        ):
            ths_sync.refresh()
        self.assertFalse(ths_sync.get_status()["cache_stale"])

    def test_interrupted_write_keeps_stale_state(self):
        with patch.object(ths_sync, "_remote_call", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                ths_sync.add_group("新组")
        self.assertTrue(ths_sync.get_status()["cache_stale"])

    def test_readonly_group_cannot_be_deleted(self):
        _seed_watchlist(
            [_local_group("local:a", "动态分组", [], ths_id="1_1", readonly=True)]
        )
        with self.assertRaisesRegex(ths_sync.THSSyncError, "只读分组"):
            ths_sync.remove_group("local:a")

    def test_self_group_cannot_be_deleted(self):
        _seed_watchlist(
            [
                _local_group(
                    "self", "我的自选", ["600519.SH"], ths_id="__selfstock__"
                )
            ]
        )
        with self.assertRaisesRegex(ths_sync.THSSyncError, "不能删除"):
            ths_sync.remove_group("self")

    @unittest.skipUnless(os.name == "posix", "POSIX 文件权限")
    def test_private_json_file_permissions(self):
        path = Path(self.tmp.name) / "private.json"
        path.write_text("{}", encoding="utf-8")
        path.chmod(0o644)
        ths_sync._save_private_json(path, {"ok": True})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(hasattr(os, "fchmod"), "需要 fchmod")
    def test_private_json_closes_descriptor_when_permission_setup_fails(self):
        created = []
        original = tempfile.mkstemp

        def mkstemp(**kwargs):
            result = original(**kwargs)
            created.append(result[0])
            return result

        with (
            patch.object(tempfile, "mkstemp", side_effect=mkstemp),
            patch.object(os, "fchmod", side_effect=OSError("permission error")),
        ):
            with self.assertRaises(OSError):
                ths_sync._save_private_json(Path(self.tmp.name) / "failed.json", {})
        try:
            with self.assertRaises(OSError):
                os.fstat(created[0])
        finally:
            try:
                os.close(created[0])
            except OSError:
                pass
        self.assertFalse(list(Path(self.tmp.name).glob(".failed.json.*.tmp")))


class TestTHSEnvironment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"OMG_DATA_DIR": self.tmp.name}, clear=True)
        self.env.start()
        self.dotenv = patch.object(ths_sync, "load_dotenv", return_value=None)
        self.dotenv.start()
        ths_sync._MEMORY_COOKIES = None

    def tearDown(self):
        ths_sync._MEMORY_COOKIES = None
        self.dotenv.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_settings_reads_credentials_from_env(self):
        with patch.dict(
            os.environ,
            {"OMG_THS_USERNAME": "test-user", "OMG_THS_PASSWORD": "secret"},
        ):
            settings = ths_sync._settings()
        self.assertTrue(settings["configured"])
        self.assertEqual(settings["mode"], "password")
        self.assertEqual(settings["username"], "test-user")
        self.assertEqual(settings["password"], "secret")

    def test_cookie_mode_takes_priority(self):
        with patch.dict(
            os.environ,
            {
                "OMG_THS_USERNAME": "test-user",
                "OMG_THS_PASSWORD": "secret",
                "OMG_THS_COOKIES": "userid=u; sessionid=s",
            },
        ):
            settings = ths_sync._settings()
        self.assertEqual(settings["mode"], "cookie")
        self.assertEqual(settings["cookies"], {"userid": "u", "sessionid": "s"})

    def test_status_masks_account_and_never_returns_secrets(self):
        with patch.dict(
            os.environ,
            {
                "OMG_THS_USERNAME": "test-user",
                "OMG_THS_PASSWORD": "secret",
                "OMG_THS_COOKIES": "userid=u; sessionid=s",
            },
        ):
            status = ths_sync.get_status()
        serialized = json.dumps(status, ensure_ascii=False)
        self.assertNotIn("secret", serialized)
        self.assertNotIn("sessionid", serialized)
        self.assertNotIn("test-user", serialized)
        self.assertEqual(status["account"], "te***er")
        self.assertNotIn("pending_count", status)

    def test_bridge_password_is_stdin_not_argv_or_child_env(self):
        completed = subprocess.CompletedProcess(
            args=[sys.executable, "bridge.py"],
            returncode=0,
            stdout=json.dumps({"ok": True, "data": {"cookies": {"userid": "u"}}}),
            stderr="",
        )
        with (
            patch.dict(
                os.environ,
                {
                    "OMG_THS_USERNAME": "test-user",
                    "OMG_THS_PASSWORD": "secret",
                    "OMG_THS_COOKIES": "userid=u",
                },
            ),
            patch.object(ths_sync.subprocess, "run", return_value=completed) as run,
        ):
            ths_sync._run_bridge(
                {"action": "login", "username": "test-user", "password": "secret"}
            )
        args, kwargs = run.call_args
        self.assertNotIn("secret", args[0])
        self.assertEqual(args[0][1], "-I")
        self.assertEqual(args[0][2:4], ["-X", "utf8"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertIn("secret", kwargs["input"])
        self.assertNotIn("OMG_THS_USERNAME", kwargs["env"])
        self.assertNotIn("OMG_THS_PASSWORD", kwargs["env"])
        self.assertNotIn("OMG_THS_COOKIES", kwargs["env"])

    def test_child_ignores_shadow_modules_and_python_startup_hooks(self):
        folder = Path(self.tmp.name)
        marker = folder / "loaded"
        for name in ("auth", "requests", "sitecustomize"):
            (folder / f"{name}.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
                encoding="utf-8",
            )
        with patch.dict(os.environ, {"PYTHONPATH": str(folder)}):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "用户名和密码不能为空"):
                ths_sync._run_bridge({"action": "login", "username": "", "password": ""})
        self.assertFalse(marker.exists())

    def test_bridge_json_roundtrip_preserves_unicode(self):
        with patch.dict(os.environ, {"PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"}):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "离线验证🧪"):
                ths_sync._run_bridge({"action": "离线验证🧪"})

    def test_parent_redacts_overlapping_secrets_in_one_pass(self):
        result = ths_sync._redact(
            "abcdef|abc|token*tail",
            {"username": "abc", "password": "abcdef", "cookies": {"user": "token*tail"}},
        )
        self.assertEqual(result, "***|***|***")

    def test_mutating_auth_error_is_not_retried(self):
        ths_sync._MEMORY_COOKIES = ("old-account", {"userid": "old"})
        with (
            patch.dict(
                os.environ,
                {"OMG_THS_USERNAME": "test-user", "OMG_THS_PASSWORD": "secret"},
            ),
            patch.object(ths_sync, "_get_cookies", return_value={"userid": "old"}),
            patch.object(
                ths_sync,
                "_run_bridge",
                side_effect=ths_sync.THSSyncError("403 Client Error"),
            ) as bridge,
        ):
            with self.assertRaisesRegex(ths_sync.THSSyncError, "请先刷新"):
                ths_sync._remote_call(
                    "push", ths_sync._settings(), operations=[{"type": "add_group", "name": "x"}]
                )
        self.assertEqual(bridge.call_count, 1)
        self.assertIsNone(ths_sync._MEMORY_COOKIES)


class TestTHSBridge(unittest.TestCase):
    def test_network_guard_blocks_non_ths_and_http(self):
        with patch.object(ths_bridge, "_ORIGINAL_REQUEST") as original:
            with self.assertRaisesRegex(ValueError, "已阻止"):
                ths_bridge._guarded_request(
                    object(), "GET", "https://example.com/collect"
                )
            with self.assertRaisesRegex(ValueError, "已阻止"):
                ths_bridge._guarded_request(
                    object(), "GET", "http://auth.10jqka.com.cn/verify2"
                )
        original.assert_not_called()

    def test_network_guard_allows_ths_and_disables_redirects(self):
        with patch.object(ths_bridge, "_ORIGINAL_REQUEST", return_value="ok") as original:
            result = ths_bridge._guarded_request(
                object(),
                "GET",
                "https://auth.10jqka.com.cn/verify2",
                allow_redirects=True,
            )
        self.assertEqual(result, "ok")
        self.assertFalse(original.call_args.kwargs["allow_redirects"])

    def test_redacts_sensitive_query_parameters(self):
        message = ths_bridge._redact(
            "https://auth.10jqka.com.cn/verify2?account=enc&passwd=enc&signvalid=secret",
            [],
        )
        self.assertNotIn("enc", message)
        self.assertNotIn("secret", message)
        self.assertIn("account=***", message)
        self.assertIn("passwd=***", message)
        self.assertIn("signvalid=***", message)

    def test_redacts_session_values_before_matching_account_substrings(self):
        message = ths_bridge._redact(
            "https://auth.10jqka.com.cn/?sessionid=new-session-token&signvalid=new-sign",
            ["session", "sign"],
        )
        self.assertNotIn("new-session-token", message)
        self.assertNotIn("new-sign", message)

    def test_redacts_overlapping_secrets_in_one_pass(self):
        self.assertEqual(
            ths_bridge._redact("abcdef|abc|token*tail", ["abc", "abcdef", "token*tail"]),
            "***|***|***",
        )

    def test_module_loader_rejects_cached_module_from_another_path(self):
        fake = types.SimpleNamespace(__file__="/untrusted/auth.py")
        with (
            patch.dict(sys.modules, {"auth": fake}),
            patch.object(sys, "path", list(sys.path)),
        ):
            with self.assertRaisesRegex(ImportError, "加载路径不匹配"):
                ths_bridge._ths_module("auth")

    def test_bridge_login_uses_session_client_without_cache(self):
        captured = {}

        class FakeSessionClient:
            def __init__(self, username, password):
                captured["username"] = username
                captured["password"] = password

            def create_session(self):
                return types.SimpleNamespace(cookies={"userid": "u"})

        with patch.object(
            ths_bridge, "_ths_module",
            return_value=types.SimpleNamespace(SessionClient=FakeSessionClient),
        ):
            result = ths_bridge._login({"username": "test-user", "password": "secret"})
        self.assertEqual(result, {"cookies": {"userid": "u"}})
        self.assertEqual(captured, {"username": "test-user", "password": "secret"})

    def test_bridge_fetch_disables_third_party_disk_cache(self):
        captured = {}

        class FakePortfolioManager:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                self._api = types.SimpleNamespace(create_group=lambda *args: None)
                item = types.SimpleNamespace(code="600519", market="SH")
                self.groups = {
                    "观察": types.SimpleNamespace(
                        group_id="0_1",
                        name="观察",
                        items=[item],
                        readonly=False,
                    )
                }

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get_all_groups(self, include_self_stocks=False):
                captured["include_self_stocks"] = include_self_stocks
                return self.groups

        with patch.object(
            ths_bridge, "_ths_module",
            return_value=types.SimpleNamespace(PortfolioManager=FakePortfolioManager),
        ):
            result = ths_bridge._fetch({"cookies": {"userid": "u"}})
        self.assertFalse(captured["enable_cache"])
        self.assertTrue(captured["include_self_stocks"])
        self.assertEqual(result["groups"][0]["symbols"], ["600519.SH"])


class TestTHSWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"OMG_DATA_DIR": self.tmp.name}, clear=True)
        self.env.start()
        self.dotenv = patch.object(ths_sync, "load_dotenv", return_value=None)
        self.dotenv.start()
        ths_sync._MEMORY_COOKIES = None
        self.app = ths_web.create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.headers = {"X-OMG-Requested-With": "omg-ths-web"}

    def tearDown(self):
        ths_sync._MEMORY_COOKIES = None
        self.dotenv.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_index_css_and_js_are_separate(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        html = index.get_data(as_text=True)
        self.assertIn('href="/styles.css"', html)
        self.assertIn('src="/app.js"', html)
        self.assertIn('<tbody id="stock-rows"></tbody>', html)
        self.assertNotIn("同步本地修改", html)
        index.close()
        styles = self.client.get("/styles.css")
        script = self.client.get("/app.js")
        self.assertEqual(styles.status_code, 200)
        self.assertEqual(script.status_code, 200)
        styles.close()
        script.close()

    def test_repeated_start_reuses_real_running_server_including_bind_race(self):
        server = ths_web.make_server("127.0.0.1", 0, self.app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        url = f"http://127.0.0.1:{server.server_port}"
        detect = ths_web._existing_workbench
        try:
            for raced in (False, True):
                with (
                    self.subTest(raced=raced),
                    patch.dict(os.environ, {"OMG_THS_WEB_PORT": str(server.server_port)}),
                    patch.object(ths_web, "load_dotenv"),
                    patch.object(
                        ths_web, "_existing_workbench",
                        side_effect=[False, True] if raced else detect,
                    ) as lookup,
                    patch.object(ths_web.webbrowser, "open") as browser,
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(io.StringIO()),
                ):
                    ths_web.main()
                    browser.assert_called_once_with(url)
                    self.assertEqual(lookup.call_count, 2 if raced else 1)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_occupied_port_by_other_app_is_reported(self):
        from flask import Flask

        other_app = Flask("other-app")
        server = ths_web.make_server("127.0.0.1", 0, other_app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with (
                patch.dict(os.environ, {"OMG_THS_WEB_PORT": str(server.server_port)}),
                patch.object(ths_web, "load_dotenv"),
                patch.object(ths_web.webbrowser, "open") as browser,
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaisesRegex(SystemExit, "OMG_THS_WEB_PORT"):
                    ths_web.main()
                browser.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_env_file_is_not_served(self):
        self.assertEqual(self.client.get("/.env").status_code, 404)

    def test_api_requires_local_custom_header(self):
        self.assertEqual(self.client.get("/api/groups").status_code, 403)
        response = self.client.get("/api/groups", headers=self.headers)
        self.assertEqual(response.status_code, 200)

    def test_groups_and_quotes_hide_stale_or_other_account_cache(self):
        group = _local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")
        current_account = ths_sync._settings()["account_key"]
        for cache_stale, account_key in (
            (True, current_account),
            (False, "another-account"),
        ):
            with self.subTest(cache_stale=cache_stale, account_key=account_key):
                ths_sync._save_watchlist(
                    [group], cache_stale=cache_stale, account_key=account_key
                )
                with patch.object(ths_quotes, "quotes") as quotes:
                    groups_response = self.client.get("/api/groups", headers=self.headers)
                    quotes_response = self.client.get(
                        "/api/quotes?group=local:a", headers=self.headers
                    )
                self.assertEqual(groups_response.get_json()["data"]["groups"], [])
                self.assertEqual(quotes_response.get_json()["data"], {})
                quotes.assert_not_called()

        ths_sync._save_watchlist([group], account_key=current_account)
        with patch.object(ths_quotes, "quotes", return_value={"600519.SH": {"price": 1}}) as quotes:
            groups_response = self.client.get("/api/groups", headers=self.headers)
            quotes_response = self.client.get(
                "/api/quotes?group=local:a", headers=self.headers
            )
        self.assertEqual(groups_response.get_json()["data"]["groups"][0]["name"], "观察")
        quotes.assert_called_once_with([*ths_quotes.INDEXES, "600519.SH"])
        self.assertEqual(quotes_response.get_json()["data"], {"600519.SH": {"price": 1}})

    def test_market_aggregates_three_exchanges_only_on_the_same_date(self):
        rows = [
            {"f104": 1800, "f105": 410, "f106": 40, "f6": 610e9, "f124": 1797836400},
            {"f104": 2500, "f105": 330, "f106": 35, "f6": 740e9, "f124": 1797836400},
            {"f104": 320, "f105": 30, "f106": 3, "f6": 8e9, "f124": 1797836340},
        ]
        with patch.object(ths_quotes.requests.Session, "get") as fetch:
            def summary(markets):
                fetch.return_value.json.return_value = {"data": {"diff": markets}}
                return self.client.get("/api/market", headers=self.headers).get_json()["data"]

            self.assertEqual(summary(rows), {
                "up": 4620, "down": 770, "flat": 78, "amount": 1358e9,
                "as_of": "2026-12-21T14:59:00+08:00",
            })
            self.assertIsNone(summary(rows[:2]))
            self.assertIsNone(summary([*rows[:2], dict(rows[2], f124=1797836340 - 86400)]))
            self.assertIsNone(summary([*rows[:2], dict(rows[2], f105="-")]))

    def test_api_rejects_cross_site_origin(self):
        response = self.client.post(
            "/api/groups",
            headers={**self.headers, "Origin": "https://example.com"},
            json={"name": "跨站"},
        )
        self.assertEqual(response.status_code, 403)

    def test_api_rejects_oversized_request(self):
        response = self.client.post(
            "/api/groups",
            headers=self.headers,
            data="x" * (64 * 1024 + 1),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 413)

    def test_symbol_routes_reject_mixed_types_before_editing(self):
        with patch.object(ths_sync, "add_symbols_with_count") as add, patch.object(
            ths_sync, "remove_symbols"
        ) as remove:
            for method in ("POST", "DELETE"):
                with self.subTest(method=method):
                    response = self.client.open(
                        "/api/groups/local:a/symbols", method=method, headers=self.headers,
                        json={"symbols": ["600519.SH", 600519]},
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertFalse(response.get_json()["ok"])
        add.assert_not_called()
        remove.assert_not_called()

    def test_order_endpoint_confirms_exact_order_before_enabling_more_writes(self):
        previous = ["000001.ZS", "000001.SZ", "510300.SHETF"]
        symbols = previous[::-1]
        own = _remote_group(ths_sync.SELF_STOCK_ID, "我的自选", previous)
        changed = {**own, "symbols": symbols}
        with (
            patch.dict(os.environ, {"OMG_THS_COOKIES": "userid=sample"}),
            patch.object(ths_sync, "_remote_call", side_effect=[
                {"groups": [own]}, {"groups": [changed]}, {"groups": [changed]},
            ]) as remote,
        ):
            path = f"/api/groups/{ths_sync.refresh()[0]['id']}/order"
            body = {"previous": previous, "symbols": symbols}
            self.assertEqual(self.client.put(path, json=body).status_code, 403)
            for key in body:
                invalid = self.client.put(path, headers=self.headers, json={**body, key: [1]})
                self.assertEqual(invalid.status_code, 400)
            response = self.client.put(path, headers=self.headers, json=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(remote.call_args.kwargs["operations"], [
                {"type": "reorder_items", "group": ths_sync.SELF_STOCK_ID, **body},
            ])
            self.assertEqual(response.get_json()["data"]["groups"][0]["symbols"], symbols)
            self.assertEqual(ths_sync.list_display_groups()[0]["symbols"], symbols)
            # 同花顺仍返回刚才的顺序，不能把第二次排序报告为成功。
            unconfirmed = self.client.put(
                path, headers=self.headers, json={"previous": symbols, "symbols": previous},
            )
            self.assertEqual(unconfirmed.status_code, 400)
            self.assertIn("未确认", unconfirmed.get_json()["error"])
            self.assertTrue(unconfirmed.get_json()["status"]["cache_stale"])
            self.assertEqual(ths_sync.list_groups()[0]["symbols"], symbols)
            self.assertEqual(remote.call_count, 3)

    def test_api_counts_only_confirmed_additions_even_for_a_stale_tab(self):
        first = _remote_group("0_1", "观察", ["600519.SH"])
        updated = _remote_group("0_1", "观察", ["600519.SH", "000001.SZ", "000001.ZS"])
        with (
            patch.dict(os.environ, {"OMG_THS_COOKIES": "userid=sample"}),
            patch.object(ths_sync, "_remote_call", side_effect=[
                {"groups": [first]}, {"groups": [updated]},
            ]) as remote,
        ):
            group_id = ths_sync.refresh()[0]["id"]
            for expected in (1, 0):
                response = self.client.post(
                    f"/api/groups/{group_id}/symbols", headers=self.headers,
                    json={"symbols": ["600519.sh", "000001.sz", "000001.SZ"]},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["data"]["added_count"], expected)
        self.assertEqual(remote.call_count, 2)

    def test_missing_symbols_in_cloud_readback_do_not_count_as_added(self):
        first = _remote_group("0_1", "观察", [])
        with (
            patch.dict(os.environ, {"OMG_THS_COOKIES": "userid=sample"}),
            patch.object(ths_sync, "_remote_call", return_value={"groups": [first]}),
        ):
            group_id = ths_sync.refresh()[0]["id"]
            response = self.client.post(
                f"/api/groups/{group_id}/symbols", headers=self.headers,
                json={"symbols": ["600519.SH"]},
            )
            self.assertEqual(response.get_json()["data"]["added_count"], 0)

    def test_disk_failure_after_remote_write_returns_stale_status_to_browser(self):
        original_save = ths_sync._save_private_json
        submitted = False

        def save(path, data):
            if submitted:
                raise OSError("disk full")
            return original_save(path, data)

        def remote(*args, **kwargs):
            nonlocal submitted
            submitted = True
            return {"groups": [_remote_group("0_1", "新组", [])]}

        with (
            patch.dict(os.environ, {"OMG_THS_USERNAME": "dummy", "OMG_THS_PASSWORD": "dummy"}),
            patch.object(ths_sync, "_save_private_json", side_effect=save),
            patch.object(ths_sync, "_remote_call", side_effect=remote),
        ):
            response = self.client.post(
                "/api/groups", headers=self.headers, json={"name": "新组"}
            )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.get_json()["status"]["cache_stale"])
        self.assertIn("本地缓存保存失败", response.get_json()["error"])

    def test_group_and_symbol_crud_through_api(self):
        group = _local_group("local:a", "长期观察", [], ths_id="0_1")
        with_groups = [{**group, "symbols": ["600519.SH", "000001.SZ"]}]
        with_one = [{**group, "symbols": ["600519.SH"]}]
        with (
            patch.object(ths_sync, "add_group", return_value=[group]),
            patch.object(ths_sync, "add_symbols_with_count", return_value=(with_groups, 2)),
            patch.object(ths_sync, "remove_symbols", return_value=with_one),
            patch.object(ths_sync, "remove_group", return_value=[]),
            patch.object(ths_sync, "get_status", return_value={"last_refresh_at": "now"}),
        ):
            response = self.client.post(
                "/api/groups", headers=self.headers, json={"name": "长期观察"}
            )
            self.assertEqual(response.status_code, 200)
            group_id = response.get_json()["data"]["groups"][0]["id"]

            response = self.client.post(
                f"/api/groups/{group_id}/symbols",
                headers=self.headers,
                json={"symbols": ["600519.SH", "000001.SZ"]},
            )
            self.assertEqual(
                response.get_json()["data"]["groups"][0]["symbols"],
                ["600519.SH", "000001.SZ"],
            )

            response = self.client.delete(
                f"/api/groups/{group_id}/symbols",
                headers=self.headers,
                json={"symbols": ["000001.SZ"]},
            )
            self.assertEqual(
                response.get_json()["data"]["groups"][0]["symbols"], ["600519.SH"]
            )

            response = self.client.delete(
                f"/api/groups/{group_id}", headers=self.headers
            )
            self.assertEqual(response.get_json()["data"]["groups"], [])

    def test_symbol_memberships_only_change_selected_groups(self):
        symbol = "510300.SHETF"
        url = "/api/symbols/510300.shetf/groups"
        joined = [
            _remote_group("0_1", "原组", [symbol]),
            _remote_group("0_2", "关注", [symbol]),
            _remote_group("0_3", "保留", [symbol]),
        ]
        with (
            patch.dict(os.environ, {"OMG_THS_COOKIES": "userid=sample"}),
            patch.object(ths_sync, "_remote_call", side_effect=[
                {"groups": joined},
                {"groups": [dict(joined[0], symbols=[]), *joined[1:]]},
            ]) as remote,
        ):
            _seed_watchlist([
                _local_group("a", "原组", [symbol], "0_1"),
                _local_group("b", "关注", [], "0_2"),
                _local_group("c", "保留", [symbol], "0_3"),
            ])
            for invalid in (None, [], {}, {"a": "false"}):
                response = self.client.patch(url, headers=self.headers, json={"changes": invalid})
                self.assertEqual(response.status_code, 400)
            self.assertEqual(self.client.patch("/api/groups/a/symbols", headers=self.headers).status_code, 405)
            remote.assert_not_called()
            response = self.client.patch(url, headers=self.headers, json={"changes": {"a": False, "b": True}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([c.kwargs["operations"] for c in remote.call_args_list], [
                [{"type": "add_items", "group": "0_2", "symbols": [symbol]}],
                [{"type": "remove_items", "group": "0_1", "symbols": [symbol]}],
            ])
        groups = response.get_json()["data"]["groups"]
        self.assertEqual([g["symbols"] for g in groups], [[], [symbol], [symbol]])

    def test_removed_local_actions_cannot_be_triggered_from_old_tabs(self):
        with patch.object(ths_sync, "_remote_call") as remote:
            for route in ("/api/groups/a/copy", "/api/groups/a/rename", "/api/review-source"):
                response = self.client.post(route, headers=self.headers, json={"name": "测试"})
                self.assertEqual(response.status_code, 404)
            remote.assert_not_called()

    def test_refresh_endpoint_returns_groups_and_status(self):
        groups = [_local_group("local:a", "观察", ["600519.SH"], ths_id="0_1")]
        with (
            patch.object(ths_sync, "refresh", return_value=groups),
            patch.object(ths_sync, "get_status", return_value={"last_refresh_at": "now"}),
        ):
            response = self.client.post("/api/refresh", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["data"]["status"]["last_refresh_at"], "now")

    def test_old_sync_endpoints_are_removed(self):
        self.assertEqual(
            self.client.post("/api/preview/push", headers=self.headers).status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/sync/push", headers=self.headers).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
