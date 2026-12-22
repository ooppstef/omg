"""stocks.quote 基础清洗原语单测。"""

import math
import unittest

import pandas as pd

from stocks.quote import clean_numeric, close_location, is_valid_trade_row, parse_date_series


class TestParseDateSeries(unittest.TestCase):
    def test_parses_iso_date(self):
        # 契约：单格式 ISO 日期可靠解析；混合格式推断依赖 dateutil，不在契约内
        out = parse_date_series(pd.Series(["2026-07-21", "2026-07-22"]))
        self.assertEqual(out.dt.strftime("%Y-%m-%d").tolist(), ["2026-07-21", "2026-07-22"])

    def test_mixed_date_and_timestamp_formats(self):
        out = parse_date_series(
            pd.Series(["2026-07-21", "2026-07-22 15:30:00"])
        )
        self.assertEqual(
            out.dt.strftime("%Y-%m-%d").tolist(),
            ["2026-07-21", "2026-07-22"],
        )

    def test_invalid_dates_become_nat(self):
        out = parse_date_series(pd.Series(["not-a-date", "2026-07-21"]))
        self.assertTrue(pd.isna(out.iloc[0]))
        self.assertFalse(pd.isna(out.iloc[1]))

    def test_empty_series(self):
        self.assertTrue(parse_date_series(pd.Series(dtype=str)).empty)


class TestCleanNumeric(unittest.TestCase):
    def test_coerces_and_cleans_inf(self):
        out = clean_numeric(pd.Series([1.5, math.inf, -math.inf, "3", "bad"]))
        self.assertEqual(out.iloc[0], 1.5)
        self.assertTrue(pd.isna(out.iloc[1]))
        self.assertTrue(pd.isna(out.iloc[2]))
        self.assertEqual(out.iloc[3], 3.0)
        self.assertTrue(pd.isna(out.iloc[4]))

    def test_nan_preserved_as_na(self):
        out = clean_numeric(pd.Series([float("nan"), 1.0]))
        self.assertTrue(pd.isna(out.iloc[0]))
        self.assertEqual(out.iloc[1], 1.0)

    def test_empty_series(self):
        self.assertTrue(clean_numeric(pd.Series(dtype=float)).empty)


class TestCloseLocation(unittest.TestCase):
    def test_decimal_prices_keep_the_seventy_percent_boundary(self):
        self.assertEqual(close_location(5.20, 5.10, 5.17), 0.70)
        self.assertLess(close_location(5.20, 5.10, 5.1699), 0.70)

    def test_invalid_or_missing_prices_return_none(self):
        for values in ((5.1, 5.1, 5.1), (5.2, 5.1, float("nan")), (5.2, 5.1, None)):
            with self.subTest(values=values):
                self.assertIsNone(close_location(*values))


class TestIsValidTradeRow(unittest.TestCase):
    def test_normal_flat_trade_row_is_valid(self):
        self.assertTrue(is_valid_trade_row({"close": 10.0, "amount": 1000.0, "change_pct": 0.0}))

    def test_suspension_placeholders_are_invalid(self):
        for row in (
            {"close": 10.0, "amount": 0.0, "change_pct": 0.0},
            {"close": 0.0, "amount": 1000.0, "change_pct": -100.0},
            {"close": 10.0, "amount": 1000.0, "change_pct": -100.0},
        ):
            with self.subTest(row=row):
                self.assertFalse(is_valid_trade_row(row))


if __name__ == "__main__":
    unittest.main()
