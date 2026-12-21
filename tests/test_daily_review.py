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

from stocks import ana, leaders, market, mood, review_data, rot, strength, watch_advice, watch_list
from stocks.ai import chat, daily_review, tools
from stocks.stock_models import StockCurrentPrice


class TestDailyReview(unittest.TestCase):
    def setUp(self):
        tools.clear_tool_cache()
        self.addCleanup(tools.clear_tool_cache)

    def test_batch_shares_quotes_and_preserves_different_hot_limits(self):
        day = "2026-12-21"
        rows = [(f"行业{i}", i) for i in range(15)]
        quote = StockCurrentPrice("600000", "样本", 10, 1, 100, day)
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("hot", "watch_advice", "list")),
            patch.object(ana, "concept_strength_top10", return_value={day: rows}) as hot,
            patch.object(market, "get_index_current_price", return_value=quote) as index,
            patch.object(watch_list, "get_watch_list_current_price", return_value=[quote]) as watch,
            patch.object(watch_advice, "_fetch_tech_for_code", return_value=({}, None)),
            patch("stocks.tags.industry_by_code", return_value={}),
            patch("stocks.tags.concepts_by_code", return_value={}) as tags,
        ):
            result = daily_review.collect()
            self.assertTrue(all(r["ok"] for r in result.values()), result)
            self.assertEqual(len(result["hot"]["data"][day]), 10)
            self.assertEqual(len(tags.call_args.args[1]), 15)
            self.assertEqual(index.call_count, 3)
            watch.assert_called_once_with(print_result=False)
            self.assertFalse(review_data.active())
            self.assertEqual(tools.call("hot", {"days": 10, "top": 10}), result["hot"])
            self.assertFalse(tools.call("hot", {"days": True})["ok"])
            daily_review.collect()
            hot.assert_called_once_with(days=10, top=15, print_result=False)
            self.assertEqual(watch.call_count, 2)
            self.assertEqual(index.call_count, 6)

    def test_hot_and_rotation_fetch_and_clean_once_per_concept(self):
        dates = pd.bdate_range(end="2026-12-21", periods=12).strftime("%Y-%m-%d")
        history = pd.DataFrame({"trade_date": dates, "change_pct": 3, "amount": 100})
        catalog = pd.DataFrame([{"name": "样本", "index_code": "886001"}])
        benchmark = history.assign(change_pct=0)
        with (
            patch.object(daily_review, "MARKET_TOOLS", ("hot", "rot")),
            patch.object(ana, "get_recent_date", return_value="2026-11-26"),
            patch.object(rot, "get_recent_date", return_value="2026-11-26"),
            patch.object(ana.adata.stock.info, "all_concept_code_ths", return_value=catalog) as codes,
            patch.object(ana.adata.stock.market, "get_market_index", return_value=benchmark) as bench,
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
            patch.object(watch_advice, "analyze", return_value={"items": []}),
            patch.object(ana, "concept_strength_top10", side_effect=[
                TimeoutError("timeout"), {"2026-12-21": [("行业", 1.0)]}
            ]) as hot,
        ):
            self.assertFalse(daily_review.collect()["hot"]["ok"])
            hot.assert_called_once()
            self.assertTrue(tools.call("hot")["ok"])
            self.assertEqual(hot.call_count, 2)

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
            patch.object(chat, "_deliver_html_review", return_value=None),
            patch("builtins.input", side_effect=["今日复盘", "解释下风格", "做个复盘", "exit"]),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(chat.run(), 0)
        self.assertEqual([c.kwargs["daily"] for c in ask.call_args_list], [True, False, True])
