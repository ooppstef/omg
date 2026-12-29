import json
import re
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import pandas as pd

from stocks import review_charts, review_html


class TestReviewCharts(unittest.TestCase):
    def test_infer_symbol_only_accepts_known_market_prefixes(self):
        self.assertEqual(review_charts.infer_symbol("600519"), "600519.SH")
        self.assertEqual(review_charts.infer_symbol("300340"), "300340.SZ")
        self.assertEqual(review_charts.infer_symbol("920061"), "920061.BJ")
        self.assertEqual(review_charts.infer_symbol("510300"), "510300.SH")
        self.assertEqual(review_charts.infer_symbol("159915"), "159915.SZ")
        self.assertIsNone(review_charts.infer_symbol("399006"))
        self.assertIsNone(review_charts.infer_symbol("123456"))
        self.assertIsNone(review_charts.infer_symbol("202612"))
        self.assertEqual(review_charts.infer_symbol("000001", "SZ"), "000001.SZ")
        self.assertEqual(review_charts.infer_symbol("688072", "kcb"), "688072.SH")
        self.assertEqual(review_charts.infer_symbol("300340", "CYB"), "300340.SZ")
        self.assertEqual(review_charts.infer_symbol("159915", "SZETF"), "159915.SZ")

    def test_parse_daily_chart_keeps_volume_amount_ma60_and_report_date(self):
        rows = [(f"2026-01-{i:02d}", i + .2, i, i + .5, i - .5, 100 * i, 1000 * i) for i in range(1, 31)]
        bars = review_charts._parse_daily_chart(rows)
        self.assertEqual(len(bars), 30)
        self.assertEqual(bars[-1]["volume"], 3000.0)
        self.assertEqual(bars[-1]["amount"], 30000.0)
        self.assertEqual(bars[-1]["ma5"], 28)
        self.assertEqual(bars[-1]["ma10"], 25.5)
        self.assertEqual(bars[-1]["ma20"], 20.5)
        self.assertIsNone(bars[-1]["ma60"])
        self.assertIsNone(bars[0]["pct"])
        self.assertEqual(bars[1]["pct"], 100.0)
        self.assertEqual(bars[2]["pct"], 50.0)
        self.assertIsNone(bars[3]["ma5"])
        self.assertEqual(bars[4]["ma5"], 3)
        limited = review_charts._parse_daily_chart(rows, "2026-01-10")
        self.assertEqual(limited[-1]["date"], "2026-01-10")
        self.assertEqual(len(limited), 10)
        self.assertIsNone(review_charts._parse_daily_chart([("bad", 3, "-", 4, 2)]))

    def test_daily_ma60_includes_history_before_the_visible_window(self):
        start = date(2026, 1, 1)
        rows = [(start + timedelta(days=i), i, i, i, i, -1, "NaN") for i in range(1, 125)]
        bars = review_charts._parse_daily_chart(rows, start + timedelta(days=120))
        self.assertEqual(len(bars), 60)
        self.assertEqual(bars[0]["pct"], 1.67)
        self.assertEqual(bars[0]["ma60"], 31.5)
        self.assertEqual(bars[-1]["ma60"], 90.5)
        self.assertIsNone(bars[-1]["volume"])
        self.assertIsNone(bars[-1]["amount"])

    def test_intraday_keeps_valid_points_and_rounds_prices(self):
        rows = [
            {"day": "2026-12-25 09:31:00", "open": "1.1039", "close": "NaN"},
            {"day": "2026-12-25 09:32:00", "close": "1.1123"},
        ]
        with patch.object(review_charts, "_get_json", return_value=rows):
            self.assertEqual(review_charts.fetch_intraday("159915.SZ"), {
                "date": "2026-12-25", "points": [[0, 1.104], [2, 1.112]],
            })
        with patch.object(review_charts, "_get_json", return_value=rows[:1] + [{"day": "2026-12-26 09:30:00"}]):
            self.assertIsNone(review_charts.fetch_intraday("159915.SZ"))

    def test_fetch_daily_prefers_adjusted_stock_bars_and_falls_back_to_sina_then_tencent(self):
        ak_frame = pd.DataFrame([
            ("2026-12-24", 10, 10.5, 10.6, 9.9, 100, 1000),
            ("2026-12-25", 10.5, 11, 11.2, 10.4, 200, 2200),
        ], columns=["trade_date", "open", "close", "high", "low", "volume", "amount"])
        with patch("stocks.watch_advice._fetch_kline_akshare", return_value=ak_frame):
            result = review_charts.fetch_daily("000795.SZ", "2026-12-25")
        self.assertEqual(result["source"], "新浪 · 前复权")
        self.assertEqual(len(result["bars"]), 2)
        self.assertEqual(result["bars"][-1]["amount"], 2200.0)
        self.assertIsNone(result["bars"][-1]["ma5"])
        sina_rows = [
            {"day": "2026-12-24", "open": "10", "close": "10.5", "high": "10.6", "low": "9.9", "volume": "100"},
            {"day": "2026-12-25", "open": "10.5", "close": "11", "high": "11.2", "low": "10.4", "volume": "200"},
        ]
        tencent_rows = [["2026-12-25", "10.5", "11", "11.2", "10.4", "200"]]
        with patch("stocks.watch_advice._fetch_kline_akshare", side_effect=RuntimeError("ak down")), \
                patch.object(review_charts, "_get_json", side_effect=[
                    review_charts.requests.ConnectionError("sina down"),
                    {"data": {"sz000795": {"qfqday": tencent_rows}}},
                ]) as get_json:
            fallback = review_charts.fetch_daily("000795.SZ", "2026-12-25")
        self.assertEqual(fallback["source"], "腾讯 · 前复权")
        self.assertEqual(fallback["bars"][0]["close"], 11.0)
        self.assertIn("web.ifzq.gtimg.cn", get_json.call_args.args[0])
        with patch("stocks.watch_advice._fetch_kline_akshare", side_effect=RuntimeError("ak down")), \
                patch.object(review_charts, "_get_json", return_value=sina_rows):
            sina_fallback = review_charts.fetch_daily("000795.SZ", "2026-12-25")
        self.assertEqual(sina_fallback["source"], "新浪 · 日线")
        self.assertIsNone(sina_fallback["bars"][-1]["amount"])

    def test_collect_charts_matches_report_date_and_previous_close(self):
        bars = [
            {"date": "2026-12-24", "open": 10, "close": 10.5, "high": 10.6, "low": 9.9, "volume": 100,
             "ma5": 10, "ma10": 10, "ma20": 10, "ma60": 10},
            {"date": "2026-12-25", "open": 10.6, "close": 11, "high": 11.1, "low": 10.5, "volume": 120,
             "ma5": 10.2, "ma10": 10.1, "ma20": 10, "ma60": 10},
        ]
        with patch.object(review_charts, "fetch_daily", return_value={"bars": bars, "source": "测试"}), \
             patch.object(review_charts, "fetch_intraday", return_value={
                 "date": "2026-12-25", "points": [[0, 10.6], [240, 11.0]],
             }):
            payload = review_charts.collect_charts(
                {"300340": {"symbol": "300340.SZ", "name": "科恒股份"}}, "2026-12-25"
            )
        self.assertEqual(payload["300340"]["previous_close"], 10.5)
        self.assertEqual(payload["300340"]["intraday"]["date"], "2026-12-25")
        with patch.object(review_charts, "fetch_daily", return_value={"bars": bars, "source": "测试"}), \
             patch.object(review_charts, "fetch_intraday", return_value={
                 "date": "2026-12-25", "points": [[0, 10.6]],
             }):
            historical = review_charts.collect_charts(
                {"300340": {"symbol": "300340.SZ", "name": "科恒股份"}}, "2026-12-24"
            )
        self.assertNotIn("intraday", historical["300340"])

    def test_enhance_highlights_mentions_and_injects_chart_data(self):
        body = (
            '<main><p>科恒股份<small>300340</small> 与 恒宝股份 002104，'
            '机器人概念，同花顺数据，代码 123456，小数 123456.78，带后缀 300340.SZ。</p>'
            '<a href="#">链接里的 300340</a><script>const x = "300340";</script>'
            '<article class="card"><h3>拓荆科技</h3><span class="code">688072</span></article></main>'
        )
        evidence = {"strength": {"data": {"stocks": [
            {"code": "300340", "name": "科恒股份"},
            {"code": "002104", "name": "恒宝股份"},
            {"code": "688072", "name": "拓荆科技"},
        ]}}}
        payload = {"300340": {"code": "300340", "symbol": "300340.SZ", "name": "科恒股份"}}
        with patch("stocks.db.base_names", return_value={"300024": "机器人", "300033": "同花顺"}), \
                patch.object(review_charts, "collect_charts", return_value=payload) as collect:
            rendered = review_charts.enhance(body, evidence, "2026-12-25")
        targets = collect.call_args.args[0]
        self.assertEqual(set(targets), {"300340", "002104", "688072"})
        self.assertEqual(collect.call_args.args[1], "2026-12-25")
        self.assertIn('data-code="300340"', rendered)
        self.assertIn('data-code="002104"', rendered)
        self.assertIn('data-code="688072"', rendered)
        self.assertNotIn('data-code="123456"', rendered)
        self.assertIn('data-code="300340" data-symbol="300340.SZ" title="查看 科恒股份 分时 / 日 K">300340.SZ</button>', rendered)
        self.assertIn('<a href="#">链接里的 300340</a>', rendered)
        self.assertIn('const x = "300340";', rendered)
        self.assertIn("机器人概念", rendered)
        self.assertNotIn('>机器人</button>', rendered)
        self.assertNotIn('>同花顺</button>', rendered)
        match = re.search(r'<script id="stock-chart-data" type="application/json">(.*?)</script>', rendered)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1))["300340"]["name"], "科恒股份")

    def test_enhance_keeps_links_when_chart_collection_fails(self):
        with patch("stocks.db.base_names", return_value={}), \
                patch.object(review_charts, "collect_charts", side_effect=RuntimeError("offline")):
            out = review_charts.enhance(
                '<p>科恒股份 300340</p>',
                {"stocks": [{"code": "300340", "name": "科恒股份"}]},
            )
        self.assertIn('data-code="300340"', out)
        self.assertIn('"stock-chart-data"', out)
        self.assertIn("{}", out)

    def test_market_override_and_explicit_suffix_update_symbol(self):
        with patch("stocks.review_charts.db.base_names", return_value={"000001": "平安银行"}):
            out = review_charts.enhance(
                '<p>000001.SH</p>',
                {"stocks": [{"code": "000001", "name": "测试", "market": "SH"}]},
                charts=False,
            )
        self.assertIn('data-symbol="000001.SH"', out)

    def test_amounts_and_share_counts_are_not_chart_targets(self):
        quantities = (
            "成交额 600000 元，封单 300340股、000088 手，成交 600001万元。"
            "成交 <b>600000</b> 元，封单 600000&nbsp;股，合计 600000 万股，金额 600000 元以上。"
        )
        with patch("stocks.db.base_names", return_value={"600000": "浦发银行"}), \
                patch.object(review_charts, "collect_charts", return_value={}) as collect:
            self.assertEqual(review_charts.enhance(quantities), quantities)
            collect.assert_not_called()
            page = review_charts.enhance(f"<p>600000 股价上涨，{quantities}</p>")
        self.assertEqual(page.count('class="stock-ref"'), 1)
        self.assertIn(quantities, page)
        self.assertEqual(set(collect.call_args.args[0]), {"600000"})

    def test_code_used_as_missing_name_cannot_bypass_quantity_checks(self):
        evidence = {"watchlist": [{"code": "600000", "name": "600000"}]}
        text = "600000 收盘，成交 600000 股，金额 600000.12 元。"
        with patch("stocks.db.base_names", return_value={}):
            page = review_charts.enhance(text, evidence, charts=False)
        self.assertEqual(page.count('data-code="600000"'), 1)
        self.assertIn("成交 600000 股，金额 600000.12 元。", page)

    def test_shanghai_index_does_not_share_the_banks_name_or_chart(self):
        evidence = {"indexes": [{"code": "000001", "name": "上证指数"}]}
        with patch("stocks.db.base_names", return_value={"000001": "平安银行"}), \
                patch.object(review_charts, "collect_charts", return_value={}) as collect:
            page = review_charts.enhance("<p>上证指数 000001.SH、平安银行 000001.SZ</p>", evidence)
        self.assertEqual(page.count('data-chart-key="000001.SH"'), 1)
        self.assertIn('data-symbol="000001.SH" title="查看 上证指数 分时 / 日 K"', page)
        self.assertIn('data-symbol="000001.SZ" title="查看 平安银行 分时 / 日 K"', page)
        targets = collect.call_args.args[0]
        self.assertEqual({item["symbol"]: item["name"] for item in targets.values()},
                         {"000001.SH": "上证指数", "000001.SZ": "平安银行"})

    def test_index_daily_does_not_fetch_the_bank_by_bare_code(self):
        rows = [{"day": "2026-12-25", "open": 3100, "close": 3200, "low": 3100, "high": 3200}]
        with patch("stocks.watch_advice._fetch_kline_akshare", return_value=pd.DataFrame()) as stock, \
                patch.object(review_charts, "_get_json", return_value=rows) as get_json:
            result = review_charts.fetch_daily("000001.SH")
        stock.assert_not_called()
        self.assertEqual(get_json.call_args.args[1]["symbol"], "sh000001")
        self.assertEqual(result["bars"][0]["close"], 3200)

    def test_template_has_ma60_volume_and_stock_dialog(self):
        template = review_html.load_template()
        self.assertIn("const periods = [5, 10, 20, 60];", template)
        self.assertIn("amount-bar", template)
        self.assertIn("zero-axis", template)
        self.assertIn("stock-intraday-scale", template)
        self.assertIn("stock-chart-dialog", template)
        self.assertIn("stock-ref", template)
        self.assertNotIn("stock-chart-source", template)


if __name__ == "__main__":
    unittest.main()
