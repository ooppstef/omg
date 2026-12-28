import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stocks import review_checks, review_html
from stocks.ai import tools
from tests.test_review_html import minimal_body

DAY = "2026-12-23"


def stock(code, name, boards=1, industry="汽车零部", **extra):
    return {"代码": code, "名称": name, "连板数": boards, "所属行业": industry,
            "首次封板时间": "094245", "最后封板时间": "094245", "炸板次数": 0,
            "换手率": 6.25, "成交额": 150000000, "封板资金": 28000000, **extra}


def evidence(rows):
    tools.clear_tool_cache()
    with patch("stocks.mood.analyze", return_value=[
        {"trade_date": "2026-12-22", "pools": {"zt": rows}},
        {"trade_date": DAY, "pools": {"zt": rows}},
    ]):
        return {"mood": tools.call("mood", {"days": 2})}


def limit_up_panel(page):
    return page.split('id="limit-up">')[1].split("</section>")[0]


class TestLimitUpReview(unittest.TestCase):
    def tearDown(self):
        tools.clear_tool_cache()

    def render(self, source, body=None):
        with tempfile.TemporaryDirectory() as folder, patch("stocks.db.base_names", return_value={}):
            path = review_html.deliver(
                body or "## 结论\n分歧。", title="复盘", data_date=DAY, evidence=source,
                output=Path(folder) / "review.html", archive_file=False, charts=False,
            )
            return path.read_text(encoding="utf-8")

    def test_only_latest_valid_stocks_with_contrasting_seals_and_board_heights(self):
        source = evidence([
            stock("001278", "一彬科技"), stock("301655", "绿控传动", 炸板次数=5, 最后封板时间="131836"),
            stock("600000", "浦发银行", industry="银行", 最后封板时间="095000"),
            stock("002101", "广东鸿图", 2), stock("000573", "粤宏远Ａ", 5, industry="地产"),
            stock("002918", "蒙娜丽莎", 3), stock("000002", "万 科Ａ", 4),
            stock("000001", "平安银行", 0), stock("600003", "*ST退市"),
            stock("600004", "停牌", 成交额=0), stock("920001", "北交所"),
            stock("600005", float("nan")),
        ])
        previous, latest = source["mood"]["data"]
        self.assertNotIn("limit_up_review", previous)
        self.assertNotIn("pools", latest)
        self.assertNotIn("600004", latest["seal_amounts"])
        review = latest["limit_up_review"]
        self.assertEqual(review["counts"], [3, 1, 3])
        self.assertEqual([s["code"] for s in review["stocks"]],
                         ["001278", "301655", "002101", "000573", "000002"])
        self.assertEqual(review["stocks"][0]["industry_count"], 5)
        self.assertEqual(review["stocks"][1]["last"], "13:18:36")

    def test_body_inserts_clickable_cards_and_same_day_reason_inside_rank(self):
        source = evidence([stock("301655", "绿控传动", 炸板次数=5, 最后封板时间="131836")])
        row = {"股票代码": "301655.SZ", "股票简称": "绿控传动"}
        review_checks.add_supplement(source, {"ok": True, "data": {"rows": [
            {**row, "涨停原因类别[20261223]": "传动<测试>", "涨停原因类别[20261222]": "旧线索"},
            {**row, "股票代码": "301655.SH", "涨停原因类别[20261223]": "不同市场"},
            {**row, "股票简称": "错误", "涨停原因类别[20261223]": "不同证券"},
        ]}})
        body = minimal_body().replace("nav</nav>", '<a href="#rank">涨跌榜</a></nav>').replace(
            "<h2>rank</h2>", '<h2>rank</h2><section><a href="#rank">领涨</a></section>判断')
        page = self.render(source, body)
        self.assertEqual(page.count('href="#limit-up"'), 1)
        self.assertIn('判断<div id="limit-up">', page)
        self.assertEqual(review_html._SECTION_RE.findall(page), list(review_html.SECTION_IDS))
        panel = limit_up_panel(page)
        for expected in ("沪深非 ST、非新股样本", "传动&lt;测试&gt;", 'data-symbol="301655.SZ"', "13:18:36", "开板 5 次",
                         "换手 6.25%", "封单 2,800 万元", "成交额 1.50 亿元", "降低关注"):
            self.assertIn(expected, panel)
        for wrong in ("旧线索", "不同市场", "不同证券", "{{"):
            self.assertNotIn(wrong, panel)

    def test_bid_seal_distinct_from_missing_fields_in_markdown(self):
        source = evidence([
            stock("002101", "广东鸿图", 2, 首次封板时间="092500", 最后封板时间="092500"),
            stock("600000", "浦发银行", 1, 首次封板时间=None, 最后封板时间="-",
                  炸板次数=None, 换手率=None, 封板资金=None),
        ])
        page = self.render(source)
        self.assertNotIn('id="rank" hidden', page)
        self.assertIn('href="#limit-up"', page)
        self.assertIn("首次开板后能否回封", page)
        self.assertEqual(page.count("开板 0 次"), 1)
        self.assertEqual(page.count("封单 2,800 万元"), 1)
        self.assertNotIn("00:00:00", page)
        self.assertIn("跟踪", review_html.split_markdown_sections("## 涨停股复盘\n跟踪")["rank"])

    def test_absent_or_stale_pool_does_not_create_cards_or_navigation(self):
        old = evidence([stock("600000", "浦发银行")])
        old["list"] = {"data": {"as_of": DAY}}
        old["mood"]["data"][-1]["trade_date"] = "2026-12-22"
        for source in ({}, old, evidence([])):
            page = self.render(source)
            self.assertNotIn('id="limit-up"', page)
            self.assertNotIn('href="#limit-up"', page)
            self.assertIn('id="rank" hidden', page)

    def test_seal_conflict_never_presents_unverified_amount(self):
        source = evidence([stock("600000", "浦发银行")])
        source["wencai"] = {"data": {"rows": [
            {"股票代码": "600000.SH", "股票简称": "浦发银行", "涨停封单额[20261223]": 90000000}
        ]}}
        self.assertIn("封单 —", self.render(source))

    def test_seal_and_reason_use_the_same_name_with_spaces_and_full_width_letters(self):
        source = evidence([stock("000002", "万 科Ａ")])
        source["wencai"] = {"data": {"rows": [{
            "股票代码": "000002.SZ", "股票简称": "万科A",
            "涨停封单额[20261223]": 28000000, "涨停原因类别[20261223]": "地产",
        }]}}
        panel = limit_up_panel(self.render(source))
        self.assertIn("万 科Ａ", panel)
        self.assertIn("问财线索", panel)
        self.assertIn("封单 2,800 万元", panel)

    def test_reason_accepts_bare_code_and_full_width_name(self):
        source = evidence([stock("000002", "万 科Ａ")])
        source["wencai"] = {"data": {"rows": [{
            "股票代码": "000002", "股票简称": "万科A", "涨停原因类别[20261223]": "地产",
        }]}}
        panel = limit_up_panel(self.render(source))
        self.assertIn("问财线索", panel)
        self.assertIn("地产", panel)

    def test_reason_and_seal_accept_code_without_chinese_code_field(self):
        source = evidence([stock("000002", "万 科Ａ", 封板资金=None)])
        source["wencai"] = {"data": {"rows": [{
            "code": "000002", "股票简称": "万科A", "涨停原因类别[20261223]": "地产",
            "涨停封单额[20261223]": 28000000,
        }]}}
        panel = limit_up_panel(self.render(source))
        self.assertIn("问财线索", panel)
        self.assertIn("地产", panel)
        self.assertIn("封单 2,800 万元", panel)

    def test_reason_rejects_conflicting_or_malformed_identifiers(self):
        source = evidence([stock("000002", "万 科Ａ")])
        for symbol, code in (
            ("000002", "000002.SH"), ("000002.SZ", "000002.SH"),
            ("000002.SH", "000002"), ("000002.SZ", "600000"),
            ("000002.", "000002"), ("000002", "000002."),
        ):
            with self.subTest(symbol=symbol, code=code):
                source["wencai"] = {"data": {"rows": [{
                    "股票代码": symbol, "code": code, "股票简称": "万科A", "涨停原因类别[20261223]": "错配",
                }]}}
                panel = limit_up_panel(self.render(source))
                self.assertIn("万 科Ａ", panel)
                self.assertNotIn("问财线索", panel)
                self.assertNotIn("错配", panel)

    def test_reason_prefers_explicit_market_in_either_field_in_any_order(self):
        source = evidence([stock("000002", "万 科Ａ")])
        bare = {"股票代码": "000002", "股票简称": "万科A", "涨停原因类别[20261223]": "裸码线索"}
        for field in ("股票代码", "code"):
            exact = {**bare, field: " 000002.sz ", "涨停原因类别[20261223]": "精确线索"}
            for rows in ([exact, bare], [bare, exact]):
                with self.subTest(field=field, first=rows[0]):
                    source["wencai"] = {"data": {"rows": rows}}
                    panel = limit_up_panel(self.render(source))
                    self.assertIn("精确线索", panel)
                    self.assertNotIn("裸码线索", panel)

    def test_missing_pool_seal_uses_only_verified_same_day_supplement(self):
        source = evidence([stock("600000", "浦发银行", 封板资金=None)])
        row = {"股票代码": "600000.SH", "股票简称": "浦发银行",
               "涨停封单量[20261223]": 2000000, "收盘价[20261223]": 14}
        for field in ("涨停封单额", "涨停封单金额"):
            source["wencai"] = {"data": {"rows": [{**row, field + "[20261223]": 28000000}]}}
            self.assertIn("封单 2,800 万元", limit_up_panel(self.render(source)))
        for invalid in (
            {"涨停封单额[20261222]": 28000000},
            {"涨停封单额[20261223]": 28000000, "股票代码": "600000.SZ"},
            {"涨停封单额[20261223]": 28000000, "股票简称": "另一只股票"},
            {"涨停封单额[20261223]": 28000000, "涨停封单量[20261223]": 1},
        ):
            with self.subTest(invalid=invalid):
                source["wencai"] = {"data": {"rows": [{**row, **invalid}]}}
                self.assertNotIn("封单", limit_up_panel(self.render(source)))

    def test_conflicting_supplements_do_not_fill_missing_seal_in_either_order(self):
        for amounts in ((28000000, 29000000), (29000000, 28000000)):
            with self.subTest(amounts=amounts):
                source = evidence([stock("600000", "浦发银行", 封板资金=None)])
                for amount in amounts:
                    row = {"股票代码": "600000.SH", "股票简称": "浦发银行", "涨停封单额[20261223]": amount}
                    review_checks.add_supplement(source, {"ok": True, "data": {"rows": [row]}})
                panel = limit_up_panel(self.render(source))
                self.assertIn("浦发银行", panel)
                self.assertNotIn("封单", panel)

    def test_pool_identifies_market_even_when_stock_is_absent_from_other_tools(self):
        source = evidence([stock("600000", "浦发银行")])
        source["wencai"] = {"data": {"rows": [
            {"股票代码": "600000.SZ", "股票简称": "浦发银行", "涨停封单额[20261223]": 28000000}
        ]}}
        self.assertIn("封单 —", self.render(source))
