"""stocks.daily_kline 单元测试（离线）。"""

import unittest
from unittest.mock import patch

import adata
import pandas as pd

from stocks import daily_kline, index_daily


class TestDailyKline(unittest.TestCase):
    def test_market_key(self):
        self.assertEqual(daily_kline.market_key("515210"), "sh515210")
        self.assertEqual(daily_kline.market_key("159530"), "sz159530")
        self.assertEqual(daily_kline.market_key("000300"), "sh000300")
        self.assertEqual(daily_kline.market_key("399001"), "sz399001")

    def test_tencent_rows_keep_column_order_and_convert_lots(self):
        records = daily_kline._records_from_tencent(
            [["2026-12-28", "1.009", "1.018", "1.020", "1.006", "392972"]]
        )

        self.assertEqual(len(records), 1)
        row = records[0]
        self.assertEqual(row["trade_date"], "2026-12-28")
        self.assertEqual(row["open"], 1.009)
        self.assertEqual(row["close"], 1.018)
        self.assertEqual(row["high"], 1.020)
        self.assertEqual(row["low"], 1.006)
        self.assertAlmostEqual(row["volume"], 39_297_200.0)
        self.assertGreater(row["amount"], 0)

    def test_sina_rows_skip_invalid_bars(self):
        records = daily_kline._records_from_sina(
            [
                {"day": "2026-12-28", "open": "1.0", "high": "1.1", "low": "0.9", "close": "1.05", "volume": "100"},
                {"day": "2026-12-27", "open": "0", "high": "1.1", "low": "0.9", "close": "1.05", "volume": "100"},
                {"day": "2026-12-26", "open": "1.0", "high": "1.1", "low": "0.9", "close": "1.05", "volume": "0"},
            ]
        )

        self.assertEqual([row["trade_date"] for row in records], ["2026-12-28"])
        self.assertEqual(records[0]["volume"], 100)
        self.assertAlmostEqual(records[0]["amount"], 101.25)

    def test_fetch_daily_falls_back_to_tencent_and_filters_start(self):
        tencent = [
            {"trade_date": "2026-12-25", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 100, "amount": 100},
            {"trade_date": "2026-12-28", "open": 1.0, "high": 1.2, "low": 0.95, "close": 1.1, "volume": 200, "amount": 220},
        ]
        with (
            patch.object(daily_kline, "_sina_records", side_effect=RuntimeError("down")),
            patch.object(daily_kline, "_tencent_records", return_value=tencent),
        ):
            frame = daily_kline.fetch_daily("sh515210", "2026-12-26")

        self.assertEqual(frame["trade_date"].tolist(), ["2026-12-28"])
        self.assertEqual(frame.attrs["source"], "tencent")
        self.assertAlmostEqual(frame.iloc[0]["change_pct"], 10.0)
        self.assertEqual(
            list(frame.columns),
            ["trade_date", "open", "high", "low", "close", "volume", "amount", "change_pct"],
        )


class TestIndexDaily(unittest.TestCase):
    def test_direct_closes_keep_last_duplicate_and_limit_returns_by_trading_day(self):
        frame = pd.DataFrame({
            "trade_date": ["2026-12-28", "2026-12-24", "bad", "2026-12-25", "2026-12-28"],
            "close": [90, 80, 0, 100, 110],
        })
        with (
            patch.object(daily_kline, "fetch_daily", return_value=frame) as direct,
            patch.object(adata.stock.market, "get_market_index") as fallback,
        ):
            series = index_daily.fetch_index_close("000300", "2026-12-24")

        direct.assert_called_once_with("sh000300", "2026-12-24")
        fallback.assert_not_called()
        self.assertEqual(series.tolist(), [80, 100, 110])
        changes = index_daily.change_map(series, 1)
        self.assertEqual(list(changes), ["2026-12-28"])
        self.assertAlmostEqual(changes["2026-12-28"], 10)

    def test_adata_fallback_filters_invalid_closes_and_keeps_input_unchanged(self):
        frame = pd.DataFrame({
            "trade_time": ["2026-12-28 15:00", "2026-12-24", "2026-12-25", "2026-12-29"],
            "close": ["110", 0, "100", float("inf")],
        })
        original = frame.copy()
        with (
            patch.object(daily_kline, "fetch_daily", return_value=pd.DataFrame()),
            patch.object(adata.stock.market, "get_market_index", return_value=frame),
        ):
            series = index_daily.fetch_index_close("399001", "2026-12-24")

        pd.testing.assert_frame_equal(frame, original)
        self.assertEqual(series.tolist(), [100, 110])
        self.assertEqual(series.index.strftime("%Y-%m-%d").tolist(), ["2026-12-25", "2026-12-28"])


if __name__ == "__main__":
    unittest.main()
