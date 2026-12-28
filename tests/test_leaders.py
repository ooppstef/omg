import unittest
from unittest import mock

import pandas as pd

from stocks.leaders import (
    _limit_pct,
    _supported_code,
    analyze,
    build_item,
    summarize,
)


def _frame(open_, high, low, close, prev_close=100.0, date="2026-10-28"):
    return pd.DataFrame(
        [
            {
                "trade_date": "2026-10-27",
                "open": prev_close,
                "high": prev_close,
                "low": prev_close,
                "close": prev_close,
            },
            {
                "trade_date": date,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
            },
        ]
    )


def _item(code, ret10, max_gain, close_gain, opened=False, fade=None):
    return {
        "code": code,
        "name": code,
        "ret10": ret10,
        "max_gain": max_gain,
        "close_gain": close_gain,
        "fade_pp": max_gain - close_gain if fade is None else fade,
        "opened_limit": opened,
        "leader_break": ret10 >= 30 and close_gain < 0 and (max_gain - close_gain) >= 4,
        "fade": max_gain >= 3 and (max_gain - close_gain) >= 4,
    }


class TestLeaderHelpers(unittest.TestCase):
    def test_limit_pct(self):
        self.assertEqual(_limit_pct("301313"), 20.0)
        self.assertEqual(_limit_pct("688585"), 20.0)
        self.assertEqual(_limit_pct("603109"), 10.0)

    def test_supported_code(self):
        self.assertTrue(_supported_code("301313"))
        self.assertTrue(_supported_code("603109"))
        self.assertFalse(_supported_code("920207"))

    def test_build_item_flags_top_leader_failure(self):
        # 前收 100，创业板最高 120（+20% 触板），收盘 98（-2%）→ 回落 22pp
        item = build_item("301313", "凡拓数创", 84.3, _frame(101, 120, 97, 98))
        self.assertTrue(item["hit_limit"])
        self.assertTrue(item["opened_limit"])
        self.assertTrue(item["opened_limit_approx"])
        self.assertTrue(item["leader_break"])
        self.assertTrue(item["fade"])
        self.assertAlmostEqual(item["max_gain"], 20.0)
        self.assertAlmostEqual(item["close_gain"], -2.0)
        self.assertAlmostEqual(item["fade_pp"], 22.0)

    def test_fade_uses_exact_price_difference_before_display_rounding(self):
        # 000989，2025-07-10。相对前收 11 元，回落 0.44 元恰好是 4pp。
        item = build_item("000989", "", 30.4, _frame(11, 12.10, 10.41, 11.66, 11))
        self.assertEqual(item["fade_pp"], 4.0)
        self.assertTrue(item["fade"])
        below = build_item("000989", "", 30.4, _frame(11, 12.10, 10.41, 11.66, 11.01))
        self.assertEqual(below["fade_pp"], 4.0)
        self.assertFalse(below["fade"])

    def test_limit_approximation_includes_exact_threshold(self):
        # 300703，2025-05-28。19.4% 恰好达到 20% × 0.97。
        item = build_item("300703", "", 40.1, _frame(20.02, 23.88, 18.75, 22.2, 20))
        self.assertTrue(item["hit_limit"])
        self.assertTrue(item["opened_limit"])

    def test_flat_limit_bar_has_no_close_location(self):
        item = build_item("000573", "", 40, _frame(6.14, 6.14, 6.14, 6.14, 5.58))
        self.assertIsNone(item["close_loc"])
        self.assertTrue(item["hit_limit"])
        self.assertFalse(item["opened_limit"])

    def test_build_item_ignores_stale_bar(self):
        item = build_item(
            "301313", "凡拓数创", 84.3, _frame(101, 110, 97, 98, date="2026-10-27"),
            expected_date="2026-10-28",
        )
        self.assertEqual(item, {})


class TestLeaderSummary(unittest.TestCase):
    def test_missing_top_return_does_not_mean_leader_passed(self):
        item = build_item("300258", "精锻科技", None, _frame(102, 109, 95, 98))
        result = summarize([item], theme="机器人", session="收盘")
        self.assertFalse(result["top_leader_available"])
        self.assertIn("龙头失败=缺测", " ".join(result["reasons"]))
        self.assertNotEqual(result["stage"], "龙头走弱确认（日线近似）")

    def test_s_point_confirmed_by_leader_and_breadth(self):
        items = [
            _item("301313", 84.3, 6.8, -2.2),
            _item("688071", 76.8, 13.7, 4.5),
            _item("301502", 67.1, 2.9, -1.7),
            _item("688836", 65.7, 15.5, 8.7),
            _item("301428", 62.6, 20.0, 14.0, opened=True),
            _item("688585", 62.6, 20.0, 13.3, opened=True),
            _item("688286", 57.8, 19.5, 8.7, opened=True),
            _item("300307", 56.8, 7.8, 2.3),
            _item("603028", 55.9, 6.5, 0.7),
            _item("003021", 54.6, 10.0, 5.3),
        ]
        summary = summarize(items, theme="机器人", session="收盘")
        self.assertEqual(summary["stage"], "龙头走弱确认（日线近似）")
        self.assertTrue(summary["top_leader_fail"])
        self.assertTrue(summary["broad_fade"])
        self.assertEqual(summary["n_fade"], 9)
        self.assertEqual(summary["n_limit_open"], 3)
        self.assertGreater(summary["score"], 0)

    def test_warning_when_only_breadth_fades(self):
        items = [
            _item("301313", 84.3, 7.0, 1.0),  # 龙头未失败
            _item("688071", 76.8, 13.7, 4.5),
            _item("301502", 67.1, 6.9, -1.0),
            _item("688836", 65.7, 15.5, 8.7),
            _item("301428", 62.6, 20.0, 14.0),
            _item("688585", 62.6, 20.0, 13.3),
            _item("688286", 57.8, 19.5, 8.7),
            _item("300307", 56.8, 7.8, 2.3),
            _item("603028", 55.9, 6.5, 0.7),
            _item("003021", 54.6, 10.0, 5.3),
        ]
        summary = summarize(items, theme="机器人", session="收盘")
        self.assertFalse(summary["top_leader_fail"])
        self.assertTrue(summary["broad_fade"])
        self.assertEqual(summary["stage"], "龙头走弱预警（日线近似）")

    def test_missing_original_top_cannot_be_promoted_or_confirmed(self):
        items = []
        for rank in range(2, 11):
            item = _item(f"60000{rank}", 80.0 - rank, 10.0, -1.0)
            item["rank"] = rank
            items.append(item)
        missing = [{"rank": 1, "code": "301313", "name": "原龙头", "reason": "当日日线缺失"}]

        summary = summarize(
            items,
            theme="机器人",
            session="收盘",
            planned=10,
            missing=missing,
        )

        self.assertIsNone(summary["top_leader"])
        self.assertFalse(summary["top_leader_available"])
        self.assertIn("龙头失败=缺测", " ".join(summary["reasons"]))
        self.assertFalse(summary["top_leader_fail"])
        self.assertTrue(summary["broad_fade"])
        self.assertEqual(summary["stage"], "龙头走弱预警（日线近似）")
        self.assertAlmostEqual(summary["score"], 100.0 * (0.4 * 0.9 + 0.3 * 0.9 + 0.2 * 0.0))

    def test_failure_ratios_use_planned_denominator(self):
        items = []
        for rank in (2, 3):
            items.append(_item(f"60000{rank}", 70.0 - rank, 10.0, -1.0))

        summary = summarize(
            items,
            theme="机器人",
            session="收盘",
            planned=10,
            missing=[{"rank": 1, "code": "301313", "name": "原龙头", "reason": "当日日线缺失"}],
        )

        self.assertEqual(summary["valid"], 2)
        self.assertEqual(summary["coverage"], 0.2)
        self.assertFalse(summary["broad_fade"])
        self.assertEqual(summary["stage"], "未触发")

    def test_no_data(self):
        summary = summarize([], theme="机器人", session="收盘")
        self.assertEqual(summary["stage"], "数据缺口")
        self.assertIsNone(summary["score"])


class TestLeaderAnalyze(unittest.TestCase):
    def test_tool_preserves_the_ranking_when_daily_bars_are_unavailable(self):
        from stocks.ai import tools

        rows = [{"股票代码": "000573.SZ", "股票简称": "粤宏远Ａ"}]
        with (
            mock.patch("stocks.wencai.query", return_value={"rows": rows}),
            mock.patch("stocks.leaders._fetch_frame", return_value=pd.DataFrame()),
        ):
            result = tools.call("leaders", {"top": 3})
        self.assertFalse(tools.complete(result))
        self.assertEqual(result["data"]["summary"]["stage"], "数据缺口")
        self.assertEqual(result["data"]["missing"][0]["code"], "000573")
        self.assertEqual(result["data"]["missing"][0]["rank"], 1)

    def test_weekend_uses_the_ranking_window_end_and_keeps_unreturned_slots(self):
        rows = [{
            "股票代码": "300473.SZ", "股票简称": "德尔股份",
            "区间涨跌幅:前复权[20261016-20261030]": 38.0,
        }]
        with (
            mock.patch("stocks.leaders.recent_date", return_value="2026-10-31"),
            mock.patch("stocks.wencai.query", return_value={"rows": rows}),
            mock.patch("stocks.leaders._fetch_frame", return_value=_frame(101, 110, 97, 98, date="2026-10-30")),
        ):
            result = analyze(top=3)
        self.assertEqual(result["as_of"], "2026-10-30")
        self.assertEqual(result["valid"], 1)
        self.assertEqual([item["rank"] for item in result["missing"]], [2, 3])
        self.assertFalse(result["summary"]["broad_fade"])

    def test_analyze_reports_pool_query_counts_and_ranked_missing(self):
        rows = [
            {
                "股票代码": "301313.SZ",
                "股票简称": "原龙头",
                "区间涨跌幅:前复权[20261014-20261028]": 80.0,
            },
            {
                "股票代码": "688071.SH",
                "股票简称": "第二名",
                "区间涨跌幅:前复权[20261014-20261028]": 70.0,
            },
            {
                "股票代码": "603109.SH",
                "股票简称": "第三名",
                "区间涨跌幅:前复权[20261014-20261028]": 60.0,
            },
        ]

        def fake_frame(code, **_kwargs):
            if code == "301313":
                return pd.DataFrame()
            if code == "688071":
                return _frame(101, 110, 97, 98)
            return _frame(101, 105, 99, 103)

        with mock.patch("stocks.wencai.query", return_value={"rows": rows}) as query, mock.patch(
            "stocks.leaders._fetch_frame", side_effect=fake_frame
        ), mock.patch("stocks.leaders.recent_date", return_value="2026-10-28"):
            result = analyze(theme="机器人", top=3)

        query.assert_called_once_with("近10日涨幅前3的机器人概念股", perpage=3)
        self.assertEqual(result["theme"], "机器人")
        self.assertEqual(result["query"], "近10日涨幅前3的机器人概念股")
        self.assertEqual(result["planned"], 3)
        self.assertEqual(result["returned"], 3)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["missing"][0]["rank"], 1)
        self.assertEqual(result["missing"][0]["code"], "301313")
        self.assertEqual(result["leaders"][0]["rank"], 2)
        self.assertEqual(result["data_granularity"], "daily_ohlc")
        self.assertIsNone(result["summary"]["top_leader"])
        self.assertNotEqual(result["summary"]["stage"], "龙头走弱确认（日线近似）")


if __name__ == "__main__":
    unittest.main()
