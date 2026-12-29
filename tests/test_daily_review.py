import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import requests

from stocks import ana, index_daily, leaders, market, mood, review_data, rot, strength, ths_sync, watch_advice, watch_list
from stocks.ai import chat, daily_review, tools
from stocks.stock_models import StockCurrentPrice
from tests.test_watch_advice import _fake_ohlcv


class TestDailyReview(unittest.TestCase):
    def setUp(self):
        tools.clear_tool_cache()
        self.addCleanup(tools.clear_tool_cache)
        # 默认覆盖逐指数补查路径，避免让自选行情的 mock 同时充当指数报价。
        quote_batch = patch.object(market, "review_index_quotes", return_value=({}, None))
        self.review_quotes = quote_batch.start()
        self.addCleanup(quote_batch.stop)

    def test_review_uses_one_index_snapshot_and_falls_back_only_for_missing_index(self):
        day = "2026-12-24"
        close = {"trade_date": day, "amount": 300}
        self.review_quotes.return_value = ({
            code: StockCurrentPrice(code, code, 10, 1, 100, day)
            for code in ("000001", "399001")
        }, close)
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("list", "watch_advice")),
            patch.object(ths_sync, "fetch_self_stocks", return_value=[]),
            patch.object(market, "get_index_current_price", return_value=StockCurrentPrice(
                "399006", "创业板指", 10, 1, 50, day
            )) as missing,
            patch.object(ana, "concept_strength_top10", return_value={}),
        ):
            results = daily_review.collect()
        self.review_quotes.assert_called_once_with()
        missing.assert_called_once_with("399006", "创业板指")
        data = results["list"]["data"]
        self.assertEqual(data["sh_sz_close"], close)
        self.assertEqual(len(data["indexes"]), 3)
        self.assertEqual(data["indexes"], results["watch_advice"]["data"]["indexes"])

    def test_review_rejects_previous_close_and_allows_same_batch_retry(self):
        def snapshot(day, amount):
            rows = {
                code: StockCurrentPrice(code, code, 10, 1, 100, day)
                for code in ("000001", "399001", "399006")
            }
            return rows, {"trade_date": day, "amount": amount}

        self.review_quotes.side_effect = [snapshot("2026-12-23", 200), snapshot("2026-12-24", 300)]
        with (
            review_data.snapshot(),
            patch.object(daily_review, "MARKET_TOOLS", ("list", "strength")),
            patch.object(strength, "analyze", return_value={"quote_trade_date": "2026-12-24"}),
            patch.object(ths_sync, "fetch_self_stocks", return_value=[]),
        ):
            result = daily_review.collect()["list"]
            self.assertIsNone(result["data"]["sh_sz_close"])
            self.assertIn("2026-12-23", result["data"]["errors"][0])
            self.assertEqual(tools.call("list")["data"]["sh_sz_close"]["amount"], 300)

    def test_batch_shares_quotes_and_preserves_different_hot_limits(self):
        self.review_quotes.side_effect = TimeoutError("timeout")
        day = "2026-12-21"
        rows = [(f"行业{i}", i) for i in range(15)]
        quote = StockCurrentPrice("600000", "样本", 10, 1, 100, day)
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("hot", "watch_advice", "list")),
            patch.object(ths_sync, "fetch_self_stocks", return_value=None) as cloud,
            patch.object(ana, "concept_strength_top10", return_value={day: rows}) as hot,
            patch.object(market, "get_index_current_price", return_value=quote) as index,
            patch.object(watch_list, "get_stock_list", return_value=[
                SimpleNamespace(code="600000", exchange="SH")
            ]) as watch,
            patch("stocks.ths_quotes.quotes", return_value={
                "600000.SH": {"name": "样本", "price": 10, "pct": 1, "amount": 100, "as_of": day}
            }) as quotes,
            patch.object(watch_advice, "_fetch_tech_for_code", return_value=({}, None)),
            patch("stocks.tags.industry_by_code", return_value={}),
            patch("stocks.tags.concepts_by_code", return_value={}) as tags,
        ):
            result = daily_review.collect()
            self.assertTrue(all(r["ok"] for r in result.values()), result)
            self.assertEqual(len(result["hot"]["data"][day]), 10)
            self.assertEqual(len(tags.call_args.args[1]), 15)
            self.assertEqual(index.call_count, 3)
            cloud.assert_called_once()
            self.assertIn("my_list.txt", result["list"]["data"]["watch_source"])
            self.assertEqual(result["list"]["data"]["watch_source"], result["watch_advice"]["data"]["watch_source"])
            self.assertEqual(result["watch_advice"]["data"]["items"][0]["amount"], 100)
            watch.assert_called_once_with(watch_list.ListType.WATCH)
            quotes.assert_called_once_with(["600000.SH"])
            self.assertFalse(review_data.active())
            self.assertEqual(tools.call("hot", {"days": 10, "top": 10}), result["hot"])
            self.assertFalse(tools.call("hot", {"days": True})["ok"])
            daily_review.collect()
            hot.assert_called_once_with(days=10, top=15, print_result=False)
            self.assertEqual(watch.call_count, 2)
            self.assertEqual(index.call_count, 6)

    def test_local_review_keeps_beijing_symbols_even_before_base_initialization(self):
        with (
            review_data.snapshot(),
            patch.object(ths_sync, "fetch_self_stocks", return_value=None),
            patch("stocks.list_parser.get_section_by_name", return_value=["920978.BJ"]),
            patch("stocks.db.search_base_by_code", return_value=None),
            patch("stocks.ths_quotes.quotes", return_value={
                "920978.BJ": {"price": 12, "as_of": "2026-12-21T15:00:00+08:00"}
            }) as fetch,
        ):
            result = tools._review_watchlist()
        fetch.assert_called_once_with(["920978.BJ"])
        self.assertEqual(result["watchlist"][0].market, "BJ")
        self.assertEqual(result["watchlist"][0].price, 12)

    def test_daily_tools_use_one_cloud_list_and_separate_non_equities(self):
        symbols = ["000001.SZ", "000001.ZS", "510300.SHETF", "920978.BJ", "600519.SH"]
        quotes = {s: {"name": s, "price": 11, "pct": 1.2} for s in symbols[:-1]}
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("watch_advice", "list")),
            patch.object(ths_sync, "fetch_self_stocks", return_value=symbols) as cloud,
            patch("stocks.ths_quotes.quotes", return_value=quotes) as fetch,
            patch.object(market, "get_index_current_price", return_value=None),
            patch.object(ana, "concept_strength_top10", return_value={}),
            patch.object(watch_advice, "analyze", return_value={"items": []}) as analyze,
            patch.object(watch_list, "get_stock_list") as local,
        ):
            result = daily_review.collect()
        cloud.assert_called_once()
        fetch.assert_called_once_with(symbols)
        local.assert_not_called()
        data = result["list"]["data"]
        self.assertEqual(data["watch_source"], "同花顺 · 我的自选")
        self.assertEqual(data["quote_source"], "腾讯行情")
        self.assertEqual([r["code"] for r in data["watchlist"]], ["000001", "920978", "600519"])
        self.assertEqual([r["market"] for r in data["watchlist"]], ["SZ", "BJ", "SH"])
        self.assertIsNone(data["watchlist"][2]["price"])
        self.assertIn("600519.SH 行情缺失", data["errors"])
        self.assertEqual(set(data["other_instruments"]), {"000001.ZS", "510300.SHETF"})
        self.assertEqual([s.code for s in analyze.call_args.kwargs["watch_rows"]], ["000001", "920978", "600519"])
        self.assertEqual(analyze.call_args.kwargs["watch_rows"][1].market, "BJ")

    def test_partial_watch_quotes_only_retry_missing_symbol(self):
        symbols = ["600519.SH", "920978.BJ", "510300.SHETF"]
        with (
            review_data.snapshot(),
            patch.object(daily_review, "MARKET_TOOLS", ("list",)),
            patch.object(ths_sync, "fetch_self_stocks", return_value=symbols) as cloud,
            patch.object(market, "get_index_current_price", return_value={"price": 1}),
            patch("stocks.ths_quotes.quotes", side_effect=[
                {"600519.SH": {"price": 1500}, "510300.SHETF": {"price": None}},
                {"920978.BJ": {"price": 14}, "510300.SHETF": {"price": 4.1}},
            ]) as fetch,
        ):
            first = daily_review.collect()["list"]
            self.assertEqual(first["data"]["errors"], ["920978.BJ 行情缺失", "510300.SHETF 行情缺失"])
            second = tools.call("list")
        cloud.assert_called_once()
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [symbols, symbols[1:]])
        self.assertEqual([r["price"] for r in second["data"]["watchlist"]], [1500, 14])
        self.assertEqual(second["data"]["other_instruments"]["510300.SHETF"]["price"], 4.1)
        self.assertTrue(tools.complete(second))

    def test_empty_cloud_and_fetch_failure_never_load_the_file(self):
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("watch_advice", "list")),
            patch.object(ths_sync, "fetch_self_stocks", side_effect=[[], ths_sync.THSSyncError("登录失败")]),
            patch.object(market, "get_index_current_price", return_value=None),
            patch.object(ana, "concept_strength_top10", return_value={}),
            patch.object(watch_list, "get_stock_list") as local,
        ):
            empty = daily_review.collect()
            failed = daily_review.collect()
        local.assert_not_called()
        self.assertEqual(empty["list"]["data"]["watchlist"], [])
        self.assertIn("watchlist:empty", empty["watch_advice"]["data"]["errors"])
        self.assertIn("登录失败", failed["watch_advice"]["error"])
        self.assertIn("登录失败", failed["list"]["error"])

    def test_followup_uses_daily_source_only_in_daily_skill(self):
        with (
            patch.object(chat, "_tool_loop", side_effect=lambda *a, **kw: review_data.active()),
            patch.object(daily_review, "collect") as collect,
        ):
            messages = [{"role": "system", "content": chat.SYSTEM_HTML_REVIEW}]
            self.assertTrue(chat.ask_once(None, "test", messages))
            self.assertFalse(chat.ask_once(None, "test", []))
            collect.assert_not_called()

    def test_hot_and_rotation_fetch_and_clean_once_per_concept(self):
        dates = pd.bdate_range(end="2026-12-21", periods=12).strftime("%Y-%m-%d")
        history = pd.DataFrame({"trade_date": dates, "change_pct": 3, "amount": 100})
        catalog = pd.DataFrame([{"name": "样本", "index_code": "886001"}])
        benchmark = pd.Series(1.0, index=pd.to_datetime(dates))
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("hot", "rot")),
            patch.object(ana, "get_recent_date", return_value="2026-11-26"),
            patch.object(rot, "get_recent_date", return_value="2026-11-26"),
            patch.object(ana.adata.stock.info, "all_concept_code_ths", return_value=catalog) as codes,
            patch.object(index_daily, "fetch_index_close", return_value=benchmark) as bench,
            patch.object(ana.adata.stock.market, "get_market_concept_ths", return_value=history) as fetch,
            patch.object(ana.adata.sentiment.hot, "hot_concept_20_ths", return_value=pd.DataFrame()),
            patch.object(rot, "_fetch_stocks_batch", return_value={}),
            patch.object(rot, "_clean_strength_frame", wraps=rot._clean_strength_frame) as clean,
        ):
            result = daily_review.collect()
        self.assertTrue(all(r["ok"] for r in result.values()), result)
        fetch.assert_called_once_with(index_code="886001")
        codes.assert_called_once()
        bench.assert_called_once()
        clean.assert_called_once()
        self.assertEqual(sum(result["rot"]["group_counts"].values()), 1)

    def test_failed_first_batch_can_retry_in_same_question(self):
        with (
            review_data.snapshot(),
            patch.object(daily_review, "MARKET_TOOLS", ("hot", "watch_advice")),
            patch.object(market, "get_index_current_price", return_value=None),
            patch.object(ths_sync, "fetch_self_stocks", return_value=[]),
            patch.object(watch_advice, "analyze", return_value={"items": []}),
            patch.object(ana, "concept_strength_top10", side_effect=[
                TimeoutError("timeout"), {"2026-12-21": [("行业", 1.0)]}
            ]) as hot,
        ):
            self.assertFalse(daily_review.collect()["hot"]["ok"])
            hot.assert_called_once()
            self.assertTrue(tools.call("hot")["ok"])
            self.assertEqual(hot.call_count, 2)

    def test_retry_only_the_watch_stock_with_a_failed_snapshot(self):
        calls = []

        def fetch(code, *, start):
            calls.append(code)
            if code == "600000" and calls.count(code) == 1:
                return None, "kline:timeout"
            return {"as_of": "2026-12-21"}, None

        with (
            review_data.snapshot(),
            patch.object(daily_review, "MARKET_TOOLS", ("watch_advice",)),
            patch.object(tools, "_review_watchlist", return_value={
                "watch_source": "自选", "quote_source": "腾讯行情",
                "watchlist": [{"code": "600000", "price": 10}, {"code": "000001", "price": 20}],
            }),
            patch.object(ana, "concept_strength_top10", return_value={"2026-12-21": [("行业", 1.0)]}),
            patch.object(market, "get_index_current_price", return_value={"price": 1}),
            patch.object(watch_advice, "_fetch_tech_for_code", side_effect=fetch),
            patch("stocks.tags.industry_by_code", return_value={}),
            patch("stocks.tags.concepts_by_code", return_value={}),
        ):
            first = daily_review.collect()["watch_advice"]
            self.assertEqual(first["data"]["items"][0]["errors"], ["kline:timeout"])
            self.assertFalse(tools.complete(first))
            self.assertTrue(tools.complete(tools.call("watch_advice")))
        self.assertCountEqual(calls, ["600000", "600000", "000001"])

    def test_retry_refreshes_only_the_misaligned_daily_bars_and_indicators(self):
        frame = _fake_ohlcv()
        frame["trade_date"] = pd.bdate_range(end="2026-12-22", periods=len(frame)).strftime("%Y-%m-%d")
        rows = [{"code": code, "price": 10, "as_of": "2026-12-22"} for code in ("600000", "000001")]
        calls = []

        def fetch(code, *, start):
            calls.append(code)
            if code == "600000" and calls.count(code) == 1:
                return frame.iloc[:-1]
            return frame

        def analyze():
            return watch_advice.analyze(
                watch_rows=rows, index_rows=[], skip_board=True, industry_by_code={}, concepts_by_code={},
            )

        with review_data.snapshot(), patch.object(watch_advice, "_fetch_kline_akshare", side_effect=fetch):
            first = analyze()
            self.assertTrue(first["items"][0]["errors"])
            review_data.discard_failures()
            retry = analyze()
            self.assertEqual(retry["items"][0]["errors"], [])
            self.assertEqual(retry["items"][0]["tech"]["as_of"], "2026-12-22")
        self.assertCountEqual(calls, ["600000", "600000", "000001"])

    def test_short_daily_bars_do_not_block_recovery_after_fallback_fails(self):
        frame = _fake_ohlcv()
        with (
            review_data.snapshot(),
            patch.object(watch_advice, "_fetch_kline_akshare", side_effect=[frame.tail(15), frame]),
            patch.object(watch_advice, "_fetch_kline_local", return_value=pd.DataFrame()),
            patch("stocks.filter.db.fetch_quotes", return_value=(pd.DataFrame(), TimeoutError())),
        ):
            fetch = watch_advice._fetch_tech_for_code
            self.assertIsNone(review_data.shared(fetch, "600000", start="2025-01-01")[0])
            review_data.discard_failures()
            snapshot, error = review_data.shared(fetch, "600000", start="2025-01-01")
        self.assertIsNone(error)
        self.assertEqual(snapshot["source"], "akshare")

    def test_mood_fallback_keeps_n_days_and_can_retry_the_target(self):
        ok = {"zt": [{"连板数": 1}], "dt": [], "zb": [], "prev": [], "errors": []}
        with (
            patch.object(mood, "_recent_calendar_dates", return_value=["20261222", "20261221", "20261218"]),
            patch.object(mood, "fetch_pools_for_date", side_effect=[
                {**ok, "errors": ["zt:TimeoutError"]}, ok, ok, ok, ok,
            ]),
        ):
            first = tools.call("mood", {"days": 2})
            self.assertEqual([r["trade_date"] for r in first["data"]], ["2026-12-18", "2026-12-21"])
            self.assertEqual(first["data"][-1]["target_trade_date"], "2026-12-22")
            self.assertIn("zt:TimeoutError", first["data"][-1]["errors"][0])
            self.assertFalse(tools.complete(first))
            second = tools.call("mood", {"days": 2})
            self.assertEqual(second["data"][-1]["trade_date"], "2026-12-22")
            self.assertTrue(tools.complete(second))

    def test_rotation_summary_does_not_truncate_cached_details(self):
        rows = [{"score": n} for n in range(14, 0, -1)]
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("rot",)),
            patch.object(rot, "analyze", return_value={"升温接力": rows}) as analyze,
        ):
            summary = daily_review.collect()["rot"]
            self.assertEqual(summary["group_counts"], {"升温接力": 14})
            self.assertEqual(summary["data"]["升温接力"], rows[:10])
            self.assertEqual(tools.call("rot")["data"]["升温接力"], rows)
            analyze.assert_called_once()

    def test_mood_reuses_only_complete_past_days(self):
        def pools(d):
            return {
                "date": d, "zt": [{"连板数": 1}], "dt": [], "zb": [], "prev": [],
                "errors": ["prev:TimeoutError"] if d == "20261218" else [],
            }

        days = ["20261221", "20261218", "20261217"]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, OMG_DATA_DIR=tmp),
            patch.object(mood, "_recent_calendar_dates", return_value=days),
            patch.object(mood, "recent_date", return_value="2026-12-21"),
            patch.object(mood, "fetch_pools_for_date", side_effect=pools) as fetch,
        ):
            with review_data.snapshot():
                first = mood.fetch_mood_history(days=3)
            fetch.reset_mock()
            with review_data.snapshot():
                second = mood.fetch_mood_history(days=3)
            self.assertEqual(second, first)
            self.assertEqual([c.args[0] for c in fetch.call_args_list], days[:2])

    def test_strength_reuses_watch_tech_and_leaders_keep_their_window(self):
        frame = pd.DataFrame({"trade_date": ["2026-10-01", "2026-12-21"]})
        with (
            patch.object(watch_advice, "_fetch_kline_akshare", return_value=frame) as fetch,
            patch.object(leaders, "recent_date", side_effect=lambda n: f"2026-{'06' if n == 180 else '11'}-01"),
            patch.object(watch_advice, "_fetch_tech_for_code", return_value=({}, None)) as tech,
            patch("stocks.util.recent_date", return_value="2026-06-01"),
            review_data.snapshot(),
        ):
            review_data.shared(watch_advice._fetch_kline_akshare, "600000", start="2026-06-01")
            self.assertEqual(len(leaders._fetch_frame("600000")), 1)
            fetch.assert_called_once()
            review_data.shared(watch_advice._fetch_tech_for_code, "600000", start="2026-06-01")
            strength._fetch_tech_map(["600000", "600001", "600001"], {}, [])
            self.assertEqual(tech.call_count, 2)

    def test_rate_limit_interrupts_inner_requests_and_restores_defaults(self):
        response = requests.Response()
        response.status_code = 429

        def get_history(index_code):
            requests.get("https://example.invalid")
            return pd.DataFrame()

        with (
            patch.object(requests.Session, "send", return_value=response) as send,
            patch.object(ana.adata.stock.market, "get_market_concept_ths", get_history),
        ):
            with self.assertRaises(requests.HTTPError):
                ana.concept_history("886001", "2026-11-26")
            self.assertGreater(send.call_args.kwargs["timeout"], 0)
            self.assertEqual(requests.get("https://example.invalid").status_code, 429)

    def test_daily_first_request_contains_evidence_and_allows_retry(self):
        evidence = {"hot": tools._ok({"2026-12-21": []}), "mood": tools._err("无数据")}
        reply = SimpleNamespace(content="已取证", tool_calls=[])
        client = Mock()
        request = client.chat.completions.create
        request.return_value = SimpleNamespace(choices=[SimpleNamespace(message=reply)])
        messages = [{"role": "user", "content": "今日复盘"}]
        with patch.object(daily_review, "collect", return_value=evidence) as collect:
            self.assertEqual(chat.ask_once(client, "test", messages, daily=True), "已取证")
        collect.assert_called_once()
        request.assert_called_once()
        self.assertEqual(json.loads(messages[-2]["content"]), evidence)
        schemas = {item["function"]["name"] for item in request.call_args.kwargs["tools"]}
        self.assertNotIn("hot", schemas)
        self.assertTrue({"mood", "leaders", "web_search", "wencai", "rot"} <= schemas)
        self.assertFalse(review_data.active())

    def test_repl_skips_batch_on_followup_and_repeats_on_new_review(self):
        with (
            patch.object(chat, "llm_client", return_value=(None, "test")),
            patch.object(chat, "ask_once", return_value="答复") as ask,
            patch.object(chat, "_deliver_html_review", return_value=None) as deliver,
            patch("builtins.input", side_effect=["今日复盘", "解释下风格", "做个复盘", "exit"]),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(chat.run(), 0)
        self.assertEqual([c.kwargs["daily"] for c in ask.call_args_list], [True, False, True])
        self.assertEqual(deliver.call_count, 2)

    def test_discard_failures_removes_degraded_results_but_keeps_success(self):
        calls = {"bad": 0, "good": 0}

        def bad():
            calls["bad"] += 1
            return {"errors": ["partial"]}

        def good():
            calls["good"] += 1
            return {"ok": True}

        with review_data.snapshot():
            review_data.shared(bad)
            review_data.shared(good)
            review_data.discard_failures()
            review_data.shared(bad)
            review_data.shared(good)

        self.assertEqual(calls, {"bad": 2, "good": 1})
