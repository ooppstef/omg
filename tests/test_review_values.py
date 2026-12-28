import json
import unittest
from datetime import date
from unittest.mock import patch

from stocks import review_checks
from stocks.ai.chat import _review_evidence

DAY = date(2026, 12, 24)


def wencai(code, yuan, shares, price):
    return {"code": code, "涨停封单额[20261224]": yuan, "涨停封单量[20261224]": shares, "最新价": price}


@patch("stocks.db.base_names", return_value={})
class TestReviewValues(unittest.TestCase):
    def test_original_card_errors_are_corrected_without_touching_analysis(self, _):
        for code, yuan, shares, price, old, expected in (
            ("000700", "6.86581467E7", "3200846", "21.45", "6.87 亿元", "6,866 万元"),
            ("603113", "1.7935452e7", "4210200", "4.26", "1.79 亿元", "1,794 万元"),
            ("600579", "3486717.0", "525900", "6.63", "0.35 亿元", "349 万元"),
            ("002101", "1.691897256E8", "17460240", "9.69", "1.69 亿元", "1.69 亿元"),
        ):
            with self.subTest(code=code):
                evidence = {"wencai": {"data": {"rows": [wencai(code, yuan, shares, price)]}}}
                card = ('<article class="card watch-card"><span>' + code + '</span>'
                        '<p>首板，收盘封单约 <b>' + old + '</b>、开板 1 次。</p>'
                        '<p>订单 45.65 亿元，但收入贡献有限。</p></article>')
                good = card.replace(old, expected)
                self.assertEqual(review_checks.checked_html(card, DAY, evidence), good)
                token = card.replace(old, "{{seal_amount:" + code + "}}")
                self.assertEqual(review_checks.checked_html(token, DAY, evidence), good)

    def test_same_day_pool_and_shares_are_independent_checks(self, _):
        row = wencai("000700", "6.86581467E7", "3200846", "21.45")
        seals = {"000700": 68_658_147}
        evidence = {"mood": {"data": [{"trade_date": str(DAY), "seal_amounts": seals}]},
                    "wencai": {"data": {"rows": [row]}}}
        text = "<p>000700 封单 6.87 亿，开板 1 次。</p>"
        self.assertIn("6,866 万元", review_checks.checked_html(text, DAY, evidence))
        row["涨停封单量[20261224]"] = "32008460"
        gaps = []
        checked = review_checks.checked_html(text, DAY, evidence, report_gap=gaps.append)
        self.assertEqual(checked, "<p>000700 封单 —，开板 1 次。</p>")
        self.assertIn("股数", gaps[0])
        row["涨停封单量[20261224]"] = "3200846"
        seals["000700"] *= 10
        self.assertIn("封单金额不一致", review_checks.checked_html(text, DAY, evidence))
        self.assertIn("缺少同日", review_checks.checked_html(text, date(2026, 12, 25), evidence))

    def test_missing_numbers_never_become_zero_or_a_different_date(self, _):
        token = "{{seal_amount:000700}}"
        for value in ("nan", "inf", None, False, -1, "", "1.5亿"):
            row = {"code": "000700", "涨停封单额[20261224]": value, "涨停封单额[20261223]": 1e8}
            result = review_checks.checked_html(token, DAY, {"wencai": {"data": {"rows": [row]}}})
            self.assertIn("数据缺口", result)
        pool = {"trade_date": str(DAY), "seal_amounts": {"000700": 0, "000001": 1e8, "000002": 8000.5}}
        text = token + " {{seal_amount:000001}} {{seal_amount:000002}}"
        self.assertEqual(review_checks.checked_html(text, DAY, {"mood": {"data": [pool]}}),
                         "0.00 元 1.00 亿元 8,000.50 元")

    def test_stock_units_are_local_to_label_date_and_security(self, _):
        stock = {"code": "000573", "trade_date": str(DAY), "amount": 1_756_941_780,
                 "large_order_net_inflow": -226_431_200, "large_order_net_inflow_pct": -12.89,
                 "tech": {"as_of": str(DAY), "rel_vol": 4.76, "rv20": 7.0}}
        evidence = {"strength": {"data": {"stocks": [stock]}}}
        text = ('<article class="stock-card">000573<div><span>成交额</span><b>175.69 亿</b></div>'
                '<span>东财大单净额流出 22.64 亿</span><p>东财大单净额流出占成交额 1289%，相对 5 日均量 47.6×，'
                '相对前 20 日均量 0.7 倍。昨日成交额 2 亿元，公告净利润 1.23 亿元。</p></article>')
        expected = (text.replace("175.69 亿", "17.57 亿元").replace("22.64 亿", "2.26 亿元")
                    .replace("1289%", "12.89%").replace("47.6×", "4.76×").replace("0.7 倍", "7.00倍"))
        self.assertEqual(review_checks.checked_html(text, DAY, evidence), expected)
        token = "{{amount:000573}}，{{large_order_net_inflow:000573}}"
        self.assertEqual(review_checks.checked_html(token, DAY, evidence), "17.57 亿元，东财大单净额流出 2.26 亿元")
        self.assertEqual(review_checks.checked_html("{{main_inflow:000573}}", DAY, evidence), "东财大单净额流出 2.26 亿元")
        self.assertEqual(review_checks.checked_html(text, date(2026, 12, 25), evidence), text)

    def test_rank_and_session_do_not_share_a_denominator_or_a_date(self, _):
        row = {"code": "301550", "trade_date": str(DAY), "amount": 2505000000, "change_pct": 20.00}
        close = {"trade_date": str(DAY), "amount": 1198270310000}
        evidence = {"rank": {"data": {"gainers": [row]}}, "list": {"data": {"sh_sz_close": close}}}
        page = ('<header><span>沪深两市全天成交额</span><a href="#"><strong>119,827 亿元</strong></a>'
                '<small>减少 1,127 亿元</small></header><div class="rank-row">'
                '<div class="rank-name">斯菱智驱 <small>301550</small></div>'
                '<span class="rank-pct up">+200.00%</span><span class="rank-amt">250.5 亿</span></div>')
        expected = (page.replace("119,827 亿元", "11,982.70 亿元").replace("250.5 亿", "25.05 亿元")
                    .replace("+200.00%", "+20.00%"))
        self.assertEqual(review_checks.checked_html(page, DAY, evidence), expected)
        self.assertEqual(review_checks.checked_html("{{sh_sz_amount}}", DAY, evidence), "11,982.70 亿元")
        self.assertEqual(review_checks.checked_html(page, date(2026, 12, 23), evidence), page)

    def test_unambiguous_names_legacy_signed_flow_and_wrong_token_owner(self, _):
        stock = {"code": "603113", "trade_date": str(DAY), "large_order_net_inflow": 32630000}
        row = {**wencai("000700", 68658146.7, 3200846, 21.45), "股票简称": "模塑科技"}
        evidence = {"strength": {"data": {"bottom": [stock]}}, "wencai": {"data": {"rows": [row]}}}
        page = ("<p>模塑科技收盘封单约 6.87 亿元。</p><p>603113 东财大单净额 +3.26 亿</p>"
                "<p>000700 {{large_order_net_inflow:603113}}，回封很快。</p>")
        errors = []
        actual = review_checks.checked_html(page, DAY, evidence, report_gap=errors.append)
        self.assertEqual(actual, "<p>模塑科技收盘封单约 6,866 万元。</p><p>603113 东财大单净额流入 3,263 万元</p>"
                         "<p>000700 —，回封很快。</p>")
        self.assertIn("金额字段与所在证券代码不符", errors[0])

    def test_sum_requires_every_distinct_code_and_market_change_is_already_in_yi(self, _):
        close = {"trade_date": str(DAY), "amount": 1198270310000, "change_yi": -1127}
        rows = [{"code": "002146", "trade_date": str(DAY), "amount": 4950000},
                {"code": "600533", "trade_date": str(DAY), "amount": 58140000}]
        evidence = {"list": {"data": {"sh_sz_close": close}}, "rank": {"data": {"losers": rows}}}
        page = ("<div>沪深两市全天成交额 {{sh_sz_amount}}<small>较上一交易日多 11,270 亿元</small></div>"
                "<p>两股合计成交 {{amount:002146,600533}}，较上一交易日少 1 亿元。</p>")
        result = review_checks.checked_html(page, DAY, evidence)
        self.assertIn("较上一交易日少 1,127.00 亿元", result)
        self.assertIn("合计成交 6,309 万元，较上一交易日少 1 亿元", result)
        mixed = "<p>002146 等两股成交额 {{amount:002146,600533}}，5 日平均成交额 1 亿元。</p>"
        self.assertEqual(review_checks.checked_html(mixed, DAY, evidence),
                         "<p>002146 等两股成交额 6,309 万元，5 日平均成交额 1 亿元。</p>")
        duplicate = "{{amount:002146,002146}}"
        self.assertIn("不同的证券代码", review_checks.checked_html(duplicate, DAY, evidence))
        rows[0]["trade_date"] = "2026-12-23"
        self.assertIn("002146 缺少同日金额", review_checks.checked_html(page, DAY, evidence))

    def test_token_does_not_price_a_historical_paragraph_or_repeat_the_unit(self, _):
        evidence = {"mood": {"data": [{"trade_date": str(DAY), "seal_amounts": {"000700": 68658147}}]}}
        text = ("<p>数据日 2026-12-23 000700 封单 {{seal_amount:000700}}</p>"
                "<p>000700 封单 {{seal_amount:000700}} 亿元，开板 1 次。</p>"
                "<p>封单 {{seal_amount:700}}</p>")
        gaps = []
        page = review_checks.checked_html(text, DAY, evidence, report_gap=gaps.append)
        self.assertEqual(page, "<p>数据日 2026-12-23 000700 封单 —</p>"
                         "<p>000700 封单 6,866 万元，开板 1 次。</p><p>封单 —</p>")
        self.assertEqual(len(gaps), 2)

    def test_previous_closes_industries_shares_and_six_digit_yuan_are_distinct(self, _):
        evidence = {"mood": {"data": [{"trade_date": str(DAY), "seal_amounts":
                                       {"000700": 68658147, "603113": 17935452}}]},
                    "rank": {"data": {"gainers": [
                        {"code": "000700", "trade_date": str(DAY), "amount": 1692800000}
                    ]}}}
        page = ("<p>000700 昨日收盘封单 2 亿元，所属板块成交额 342 亿元，封单 300 万股，"
                "封单 123456 元，603113 封单 1.79 亿元。</p>")
        expected = page.replace("123456 元", "6,866 万元").replace("1.79 亿元", "1,794 万元")
        self.assertEqual(review_checks.checked_html(page, DAY, evidence), expected)

    def test_inconsistent_raw_cash_flow_is_not_assumed_to_be_a_text_error(self, _):
        stock = {"code": "000573", "trade_date": str(DAY), "amount": 1e9,
                 "large_order_net_inflow": -1e8, "large_order_net_inflow_pct": -10}
        evidence = {"strength": {"data": {"stocks": [stock]}}}
        page = "<p>000573 东财大单净额流入 10 亿元，东财大单净额流入占成交额 100%。</p>"
        self.assertEqual(review_checks.checked_html(page, DAY, evidence),
                         "<p>000573 东财大单净额流出 1.00 亿元，东财大单净额流出占成交额 10.00%。</p>")
        stock["large_order_net_inflow_pct"] = -100
        checked = review_checks.checked_html(page + "{{large_order_net_inflow:000573}}", DAY, evidence)
        self.assertEqual(checked.count("与占比不一致"), 3)

    def test_proxy_label_checks_direction_amount_and_percentage(self, _):
        stock = {"code": "000573", "trade_date": str(DAY), "amount": 1e9,
                 "large_order_net_inflow": -1e8, "large_order_net_inflow_pct": -10}
        evidence = {"strength": {"data": {"stocks": [stock]}}}
        source = ("<p>000573 东财大单净额代理流入 <b>4 亿元</b>，东财大单净额代理占比 +40%，"
                  "昨日东财大单净额代理 +2 亿。</p>")
        expected = ("<p>000573 东财大单净额代理流出 <b>1.00 亿元</b>，东财大单净额代理流出占比 10.00%，"
                    "昨日东财大单净额代理 +2 亿。</p>")
        self.assertEqual(review_checks.checked_html(source, DAY, evidence), expected)
        self.assertEqual(review_checks.checked_html(expected, DAY, evidence), expected)

    def test_launch_proxy_amount_and_parenthesized_share_are_checked_together(self, _):
        stock = {"code": "600001", "trade_date": str(DAY), "amount": 1e9,
                 "large_order_net_inflow": 1e8, "large_order_net_inflow_pct": 10}
        evidence = {"strength": {"data": {"bottom": [stock]}}}
        text = ("<p>600001 东财大单净额代理 +1.00亿（占比 +100.0%），"
                "昨日东财大单净额代理 +2.00亿（占比 +8.0%），营收 3亿（占比 20%）。</p>")
        expected = text.replace("+100.0%", "+10.00%")
        self.assertEqual(review_checks.checked_html(text, DAY, evidence), expected)
        wrong = "<p>600001 东财大单净额代理流出 −1.00亿，东财大单净额代理流出占比 −10.00%。</p>"
        self.assertEqual(review_checks.checked_html(wrong, DAY, evidence),
                         "<p>600001 东财大单净额代理流入 1.00 亿元，东财大单净额代理流入占比 10.00%。</p>")
        stock["large_order_net_inflow_pct"] = 100
        self.assertNotIn("+100.0%", review_checks.checked_html(text, DAY, evidence))

    def test_chat_keeps_all_supplemental_pages_and_ignores_failed_queries(self, _):
        messages = [{"role": "user"}]
        for idx, row in enumerate([wencai("603113", 17935452, 4210200, 4.26), None,
                                   wencai("600579", 3486717, 525900, 6.63)]):
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": str(idx), "function": {"name": "wencai"}}]},
                {"role": "tool", "tool_call_id": str(idx), "content": json.dumps({
                    "ok": bool(row), "data": {"rows": [row]} if row else None,
                })},
            ])
        text = "{{seal_amount:603113}}、{{seal_amount:600579}}"
        self.assertEqual(review_checks.checked_html(text, DAY, _review_evidence(messages)),
                         "1,794 万元、349 万元")
