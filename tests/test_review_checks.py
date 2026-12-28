import unittest
from datetime import date
from unittest.mock import patch

from stocks import review_checks


class TestReviewChecks(unittest.TestCase):
    def test_industry_badge_is_separate_from_stock_name(self):
        catalog = (
            {"300488": "恒锋工具", "300024": "机器人"},
            {"恒锋工具": {"300488"}, "机器人": {"300024"}},
        )
        head = '<h3>恒锋工具<span class="code">300488</span></h3><span class="badge ghost">机器人执行器</span>'
        self.assertEqual(review_checks.find_identity_conflicts(head, catalog), [])
        wrong = head.replace("恒锋工具", "机器人")
        self.assertEqual(review_checks.find_identity_conflicts(wrong, catalog)[0]["code"], "300488")

    def test_explicit_code_name_conflict_is_reported_in_both_orders(self):
        catalog = (
            {"300473": "德尔股份", "300258": "精锻科技"},
            {"德尔股份": {"300473"}, "精锻科技": {"300258"}},
        )
        with patch.object(review_checks, "_load_catalog", return_value=catalog):
            conflicts = review_checks.find_identity_conflicts(
                "300473 精锻科技今日上涨；精锻科技（300473）同步走强。"
            )
        self.assertEqual(len(conflicts), 2)
        self.assertEqual({row["mentioned"] for row in conflicts}, {"精锻科技"})

    def test_correct_name_elsewhere_in_window_does_not_hide_adjacent_conflict(self):
        catalog = (
            {"300473": "德尔股份", "300258": "精锻科技"},
            {"德尔股份": {"300473"}, "精锻科技": {"300258"}},
        )
        with patch.object(review_checks, "_load_catalog", return_value=catalog):
            conflicts = review_checks.find_identity_conflicts(
                "300473 精锻科技，德尔股份（300473）跟涨。"
            )
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["code"], "300473")

    def test_correct_identity_and_normal_comparison_are_not_flagged(self):
        catalog = (
            {"300473": "德尔股份", "300258": "精锻科技"},
            {"德尔股份": {"300473"}, "精锻科技": {"300258"}},
        )
        with patch.object(review_checks, "_load_catalog", return_value=catalog):
            self.assertEqual(
                review_checks.find_identity_conflicts("300473 德尔股份上涨，精锻科技 300258 跟涨。"),
                [],
            )


class TestReviewEvidence(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 22)
        self.stock = {
            "market": "SH", "code": "688489", "name": "三未信安", "trade_date": self.day.isoformat(),
            "change_pct": -1.65, "excess3": 20.52, "space": {"label": "空间充足"}, "action": "低吸",
        }
        self.evidence = {"strength": {"data": {"stocks": [self.stock]}}}
        names = patch("stocks.db.base_names", return_value={})
        names.start()
        self.addCleanup(names.stop)

    def test_stock_card_checks_only_its_own_rounded_fields(self):
        card = (
            '<article class="card stock-card"><h3>三未信安<span>688489</span></h3>'
            '<div><b>−1.65%</b><span>今日</span></div><div><b>+38.24%</b><span>5 日</span></div>'
            '<p>3 日偏离 +20.5pp，空间仍充足，action 为“低吸”。</p></article>'
        )
        self.assertEqual(review_checks.checked_html(card, self.day, self.evidence), card)
        for old, new in (("−1.65", "−2.65"), ("20.5", "28.1"), ("充足", "偏紧"), ("低吸", "追高")):
            with self.subTest(field=new):
                checked = review_checks.checked_html(card.replace(old, new), self.day, self.evidence)
                self.assertIn("数据缺口（688489", checked)
                self.assertNotIn(new, checked)

    def test_card_checks_keep_other_facts_and_distinguish_position_from_gain(self):
        for kind in ("stock", "bottom", "rec"):
            with self.subTest(kind=kind):
                card = (
                    f'<article class="card {kind}-card"><div><h3>三未信安</h3>'
                    '<span>688489</span><b>−1.65%</b></div>'
                    '<p>形态 MA20 +8.9%、收盘 88%</p><p>前三季营收 +101.49%</p>'
                    '<p>3 日偏离 +20.5pp，空间充足。</p></article>'
                )
                self.assertEqual(review_checks.checked_html(card, self.day, self.evidence), card)
                result = review_checks.checked_html(card.replace("20.5", "28.1"), self.day, self.evidence)
                self.assertIn("数据缺口（688489 3日偏离", result)
                self.assertIn("−1.65%", result)
                self.assertIn("收盘 88%", result)
                self.assertIn("营收 +101.49%", result)
                self.assertNotIn("28.1pp", result)

    def test_watch_quote_uses_its_own_date_and_market(self):
        evidence = {"list": {"data": {"watchlist": [{
            "code": "920978", "market": "BJ", "name": "样本", "price": 10.12,
            "change_percent": 2.0, "as_of": "2026-12-22T15:00:00+08:00",
        }]}}}
        card = (
            '<article class="card watch-card"><div>样本 920978</div>'
            '<div><span>10.12 元</span><b>+2.00%</b></div></article>'
        )
        self.assertEqual(review_checks.checked_html(card, self.day, evidence), card)
        wrong_market = card.replace("920978", "920978.SH")
        self.assertIn("证券市场与代码不符", review_checks.checked_html(wrong_market, self.day, evidence))
        for field in ("10.12", "2.00"):
            self.assertIn("数据缺口（920978", review_checks.checked_html(
                card.replace(field, "9.90"), self.day, evidence
            ))

    def test_explicit_name_uses_the_quote_even_without_a_local_catalog(self):
        evidence = {"leaders": {"data": {"leaders": [{
            "market": "SZ", "code": "300473", "name": "德尔股份", "trade_date": "2026-12-22",
        }]}}}
        for source in (
            "<p>精锻科技 300473：最高 +7.48%；丰立智能 301368：最高 +20.01%。</p>",
            '<article class="stock-card"><h3>精锻科技<span class="code">300473</span></h3></article>',
            '<article class="watch-card"><h3>精锻科技</h3><span class="code">300473</span></article>',
        ):
            result = review_checks.checked_html(source, self.day, evidence)
            self.assertIn("数据缺口（300473 简称与代码不符）", result)
            correct = source.replace("精锻科技", "德尔股份")
            self.assertEqual(review_checks.checked_html(correct, self.day, evidence), correct)
        for prose in ("<p>对比 300473 和其他成分的表现。</p>", "<p>10日龙头德尔股份 300473：最高 +7.48%。</p>"):
            self.assertEqual(review_checks.checked_html(prose, self.day, evidence), prose)

    def test_explicitly_missing_benchmark_cannot_support_a_numeric_deviation(self):
        self.stock["excess3"] = None
        text = "<p>三未信安 688489，3 日偏离 +20.5pp。</p>"
        self.assertIn("数据缺口（688489", review_checks.checked_html(text, self.day, self.evidence))
        self.assertEqual(review_checks.checked_html(text, self.day, {}), text)

    def test_prior_day_cannot_override_current_and_same_day_mismatch_is_reported(self):
        row = {"market": "SH", "code": "688489", "name": "德尔股份", "trade_date": "2026-12-21"}
        self.evidence["leaders"] = {"data": {"leaders": [row]}}
        text = "<p>三未信安 688489 收 −1.65%</p>"
        self.assertEqual(review_checks.checked_html(text, self.day, self.evidence), text)
        row["trade_date"] = "2026-12-22"
        self.assertIn("证券身份不一致", review_checks.checked_html(text, self.day, self.evidence))

    def test_report_date_does_not_replace_or_reprice_a_dated_leader_pool(self):
        source = "<p>问财龙头 非当日（数据日 2026-12-21）三未信安 688489 收 +2.00%</p>"
        page = (
            "<title>数据日 2026-12-23</title><header>数据日 2026.12.23 星期三</header>"
            f"<main>{source}</main><footer>行情数据日为 2026 年 12 月 23 日</footer>"
        )
        result = review_checks.checked_html(page, self.day, self.evidence)
        self.assertIn(source, result)
        self.assertIn("数据日 2026-12-22 星期二", result)
        self.assertEqual(result.count("2026-12-22"), 3)
        self.assertEqual(review_checks.declared_day(result), "2026-12-22")
        self.assertIsNone(review_checks.declared_day(f"<header>行情复盘</header><main>{source}</main>"))

    def test_reported_deviation_can_contradict_space_without_a_saved_snapshot(self):
        text = "<p>三未信安 688489，3 日偏离 +28.1pp，空间仍充足。</p>"
        self.assertIn("空间与3日偏离不符", review_checks.checked_html(text, self.day, {}))

    def test_name_spacing_difference_is_not_an_identity_conflict(self):
        row = {"market": "SZ", "code": "000088", "name": "盐田港", "trade_date": self.day.isoformat()}
        self.evidence["strength"]["data"]["stocks"].append(dict(row, name="盐　田 港", change_pct=5.02))
        self.evidence["leaders"] = {"data": {"leaders": [row]}}
        text = "<p>盐 田 港 000088 今日 +5.02%。</p>"
        self.assertEqual(review_checks.checked_html(text, self.day, self.evidence), text)
        row["name"] = "盐田港口"
        self.assertIn("证券身份不一致", review_checks.checked_html(text, self.day, self.evidence))

    def test_card_name_ignores_spacing_but_still_rejects_a_different_stock(self):
        for quoted, displayed in (("盐田港", "盐&nbsp;田 港"), ("盐　田 港", "盐田港")):
            with self.subTest(quoted=quoted):
                self.stock.update(code="000088", market="SZ", name=quoted)
                card = (f'<article class="stock-card"><h3>{displayed}</h3>'
                        '<span class="code">000088</span></article>')
                self.assertEqual(review_checks.checked_html(card, self.day, self.evidence), card)
                wrong = card.replace(displayed, "盐 田 股份")
                self.assertIn("简称与代码不符", review_checks.checked_html(wrong, self.day, self.evidence))


if __name__ == "__main__":
    unittest.main()
