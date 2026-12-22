import unittest
from unittest.mock import patch

import pandas as pd

from stocks import rot


class TestRotationConstituents(unittest.TestCase):
    @patch("stocks.ths_quotes.quotes")
    @patch("stocks.rot.adata.stock.info.concept_constituent_ths")
    def test_fetch_stocks_uses_public_quotes_and_keeps_supported_prefixes(
        self,
        constituents,
        quotes,
    ):
        expected_codes = [
            "600001",
            "601001",
            "603001",
            "605001",
            "000001",
            "001001",
            "002001",
            "003001",
            "300001",
            "301001",
            "302001",
            "688001",
            "689001",
        ]
        constituents.return_value = pd.DataFrame(
            {"stock_code": [*expected_codes, "430001", "920001"]}
        )

        def quote_rows(symbols):
            return {
                symbol: {
                    "name": f"股票{symbol[:6]}",
                    "pct": 1.0,
                    "price": 10.0,
                    "as_of": "2026-12-22T15:00:00+08:00",
                }
                for symbol in symbols
            }

        quotes.side_effect = quote_rows

        features, leaders = rot._fetch_stocks("881001", top_n=20)

        expected_symbols = [
            f"{code}.{'SH' if code.startswith('6') else 'SZ'}"
            for code in expected_codes
        ]
        quotes.assert_called_once_with(expected_symbols)
        self.assertEqual([row["code"] for row in leaders], expected_codes)
        self.assertTrue(features["breadth_available"])
        self.assertEqual(features["coverage_ratio"], 1.0)
        self.assertEqual(features["as_of"], "2026-12-22")
        self.assertEqual(features["date_status"], "aligned_latest")
        self.assertGreater(rot._stock_score(features), 0.0)

    @patch("stocks.ths_quotes.quotes")
    @patch("stocks.rot.adata.stock.info.concept_constituent_ths")
    def test_missing_quote_date_keeps_breadth_unavailable(
        self,
        constituents,
        quotes,
    ):
        codes = ["600001", "000001"]
        constituents.return_value = pd.DataFrame({"stock_code": codes})
        quotes.return_value = {
            "600001.SH": {"name": "股票600001", "pct": 1.0, "price": 10.0},
            "000001.SZ": {"name": "股票000001", "pct": 2.0, "price": 11.0},
        }

        features, leaders = rot._fetch_stocks("881001", top_n=20)

        self.assertEqual([row["code"] for row in leaders], ["000001", "600001"])
        self.assertEqual(features["coverage_ratio"], 1.0)
        self.assertFalse(features["breadth_available"])
        self.assertIsNone(features["as_of"])
        self.assertEqual(
            features["date_status"],
            "provider_trade_date_unavailable",
        )
        self.assertEqual(rot._stock_score(features), 0.0)

    @patch("stocks.ths_quotes.quotes", side_effect=RuntimeError("报价源不可用"))
    @patch("stocks.rot.adata.stock.info.concept_constituent_ths")
    def test_quote_source_failure_keeps_breadth_unavailable(
        self,
        constituents,
        quotes,
    ):
        constituents.return_value = pd.DataFrame({"stock_code": ["600001"]})

        features, leaders = rot._fetch_stocks("881001", top_n=20)

        quotes.assert_called_once_with(["600001.SH"])
        self.assertEqual(leaders, [])
        self.assertFalse(features["breadth_available"])
        self.assertEqual(features["date_status"], "unavailable")
        self.assertEqual(rot._stock_score(features), 0.0)


class TestRotationMath(unittest.TestCase):
    def test_stock_confirm_uses_all_valid_constituents_for_breadth(self):
        quotes = pd.DataFrame(
            {
                "change_pct": [10.0] * 5 + [-1.0] * 95,
            }
        )

        features = rot.stock_confirm(quotes)

        self.assertEqual(features["top5_avg_change_pct"], 10.0)
        self.assertEqual(features["positive_ratio"], 0.05)
        self.assertFalse(features["breadth_available"])
        self.assertEqual(rot._stock_score(features), 0.0)

    def test_stock_score_does_not_reward_leader_concentration(self):
        concentrated = {
            "top5_avg_change_pct": 5.0,
            "positive_ratio": 0.80,
            "leader_concentration": 0.95,
        }
        distributed = {
            "top5_avg_change_pct": 5.0,
            "positive_ratio": 0.80,
            "leader_concentration": 0.40,
        }

        self.assertGreaterEqual(
            rot._stock_score(distributed),
            rot._stock_score(concentrated),
        )

    def test_incomplete_constituent_snapshot_cannot_confirm_breadth(self):
        partial = pd.DataFrame(
            {
                "code": [f"{index:06d}" for index in range(5)],
                "change_pct": [10.0] * 5,
            }
        )

        features = rot.stock_confirm(partial, expected_count=100)

        self.assertFalse(features["breadth_available"])
        self.assertEqual(features["coverage_ratio"], 0.05)
        self.assertEqual(rot._stock_score(features), 0.0)

    def test_breadth_coverage_gate_stays_at_eighty_percent(self):
        quotes = pd.DataFrame(
            {
                "code": [f"{index:06d}" for index in range(4)],
                "change_pct": [1.0] * 4,
                "as_of": ["2026-12-22"] * 4,
            }
        )

        features = rot.stock_confirm(quotes, expected_count=5)
        self.assertEqual(features["coverage_ratio"], 0.8)
        self.assertTrue(features["breadth_available"])

        features = rot.stock_confirm(quotes.head(3), expected_count=4)
        self.assertEqual(features["coverage_ratio"], 0.75)
        self.assertFalse(features["breadth_available"])

    def test_breadth_uses_one_latest_quote_date(self):
        quotes = pd.DataFrame(
            {
                "code": ["600001", "600002", "600003"],
                "change_pct": [1.0, -1.0, 10.0],
                "as_of": ["2026-07-21", "2026-07-21", "2026-07-18"],
            }
        )

        features = rot.stock_confirm(quotes, expected_count=3)

        self.assertEqual(features["as_of"], "2026-07-21")
        self.assertEqual(features["constituent_count"], 2)
        self.assertAlmostEqual(features["positive_ratio"], 0.5)
        self.assertFalse(features["breadth_available"])

    def test_mismatched_quote_day_is_a_gap_even_at_full_coverage(self):
        quotes = pd.DataFrame({"change_pct": [6.0, 7.0], "as_of": ["2026-12-21"] * 2})
        feat = rot.stock_confirm(quotes, expected_count=2, expected_date="2026-12-22")
        self.assertEqual(feat["date_status"], "date_mismatch")
        self.assertFalse(feat["breadth_available"])
        self.assertEqual(rot._stock_score(feat), 0)
        for group in ("回流优先", "升温接力", "放弃观察"):
            reason = rot._reason(group, {"reengage": True}, {}, feat, {"rank": 2})
            self.assertIn("成分确认不可用", reason)
            self.assertIn("2026-12-21", reason)
            self.assertNotIn("结构转弱", reason)

    def test_daily_strength_excludes_missing_or_nonpositive_turnover(self):
        concepts = pd.DataFrame(
            {
                "trade_date": [
                    "2026-07-17",
                    "2026-07-18",
                    "2026-07-19",
                    "2026-07-20",
                ],
                "change_pct": [2.0, None, 1.0, 1.0],
                "amount": [100.0, 100.0, None, 0.0],
            }
        )
        benchmark = {
            "2026-07-17": 1.0,
            "2026-07-18": 1.0,
            "2026-07-19": 1.0,
            "2026-07-20": 1.0,
        }

        result = rot.daily_strength(concepts, benchmark)

        self.assertEqual(result["trade_date"].tolist(), ["2026-07-17"])

    def test_daily_strength_excludes_invalid_trade_dates(self):
        concepts = pd.DataFrame(
            {
                "trade_date": ["not-a-date", "2026-07-17"],
                "change_pct": [9.0, 2.0],
                "amount": [100.0, 100.0],
            }
        )
        benchmark = {"not-a-date": 0.0, "2026-07-17": 1.0}

        result = rot.daily_strength(concepts, benchmark)

        self.assertEqual(result["trade_date"].tolist(), ["2026-07-17"])


if __name__ == "__main__":
    unittest.main()
