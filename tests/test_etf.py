import datetime
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from stocks import daily_kline
from stocks.etf import (
    CHANGE_SOURCE_ADATA,
    CHANGE_SOURCE_EM_SPOT,
    STATE_DOWN,
    STATE_START,
    STATES,
    _scale_em_price,
    _normalize_etf_frame,
    analyze_one,
    build_comment,
    build_reason_block,
    classify_etf,
    classify_horizon,
    compute_features,
    ensure_etf_as_of,
    fetch_etf_spot_em,
    load_universe,
    resolve_target_as_of,
    session_path_from_bar,
)
from stocks.util import finite_float


def _series(values, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=len(values))
    return pd.Series(values, index=idx, dtype=float)


def _session_frame(dates):
    close = [1.0] * len(dates)
    close[-1] = 1.02
    return pd.DataFrame(
        {
            "trade_date": dates.strftime("%Y-%m-%d"),
            "open": [1.05] * len(dates),
            "high": [1.06] * len(dates),
            "low": [0.99] * len(dates),
            "close": close,
            "amount": [1e8] * len(dates),
            "change_pct": [0.0] * len(dates),
        }
    )


class TestUniverse(unittest.TestCase):
    def test_load_universe_has_reps(self):
        rows = load_universe()
        self.assertGreaterEqual(len(rows), 50)
        self.assertIn("code", rows[0])
        self.assertIn("theme", rows[0])
        codes = [r["code"] for r in rows]
        self.assertEqual(len(codes), len(set(codes)))
        by_code = {r["code"]: r for r in rows}
        self.assertEqual(by_code["159814"]["theme"], "创业板大盘")
        self.assertEqual(by_code["159814"]["name"], "创业大盘ETF西部利得")
        self.assertEqual(by_code["159638"]["theme"], "航空航天科技")
        self.assertEqual(by_code["159638"]["name"], "航空航天ETF嘉实")


class TestFeaturesAndState(unittest.TestCase):
    def test_direct_change_source_survives_normalization_and_date_alignment(self):
        sina = [{"day": "2026-07-20", "open": 1, "high": 1.2, "low": 1, "close": 1.1, "volume": 1000}]
        tencent = {"data": {"sh510300": {"day": [["2026-07-20", 1, 1.1, 1.2, 1, 10]]}}}
        for source, payloads in (("sina", [sina]), ("tencent", [[], tencent])):
            for target in (None, "2026-07-20"):
                with (
                    self.subTest(source=source, target=target),
                    patch.object(daily_kline, "_session") as session,
                    patch("stocks.etf.adata.fund.market.get_market_etf") as fallback,
                ):
                    session.return_value.get.return_value.json.side_effect = payloads
                    row = analyze_one({"code": "510300"}, _series([1.1]), "2026-07-01", target)
                    fallback.assert_not_called()
                    self.assertEqual(row["change_source"], source)
                    self.assertEqual(row["as_of"], "2026-07-20")

    def test_normalize_etf_frame_drops_invalid_latest_price_and_date(self):
        raw = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 1.0,
                    "amount": 100.0,
                    "change_pct": 1.0,
                },
                {
                    "trade_date": "2026-07-21",
                    "close": float("inf"),
                    "amount": 100.0,
                    "change_pct": 2.0,
                },
                {
                    "trade_date": "not-a-date",
                    "close": 1.1,
                    "amount": 100.0,
                    "change_pct": 3.0,
                },
            ]
        )

        out = _normalize_etf_frame(raw, "2026-01-01")

        self.assertEqual(out["trade_date"].tolist(), ["2026-07-20"])

    def test_compute_features_basic(self):
        n = 120
        close = _series(np.linspace(1.0, 1.5, n))
        amount = _series([1e9] * n)
        bench = _series(np.linspace(1.0, 1.1, n))
        feat = compute_features(close, amount, bench)
        self.assertIn("ret_10", feat)
        self.assertIn("excess_10", feat)
        self.assertIn("ma20", feat)
        self.assertIn("vol_ratio", feat)
        self.assertTrue(np.isfinite(feat["ret_10"]))

    def test_classify_uptrend_start(self):
        n = 120
        values = [1.0] * (n - 15) + list(np.linspace(1.0, 1.12, 15))
        close = _series(values)
        amount = _series([1e9] * (n - 8) + [2.0e9] * 8)
        bench = _series([1.0] * n)
        feat = compute_features(close, amount, bench)
        short, reasons = classify_horizon(feat, "short")
        self.assertIn(short, STATES)
        self.assertTrue(reasons)
        result = classify_etf(close, amount, bench)
        self.assertIn(result["short_state"], STATES)
        self.assertIn(result["mid_state"], STATES)
        self.assertTrue(result["short_reasons"])

    def test_classify_chop(self):
        n = 120
        rng = np.random.default_rng(42)
        noise = 1.0 + 0.01 * np.sin(np.linspace(0, 20, n)) + rng.normal(0, 0.002, n)
        close = _series(noise)
        amount = _series([1e9] * n)
        bench = _series(noise * 0.99)
        feat = compute_features(close, amount, bench)
        state, reasons = classify_horizon(feat, "short")
        self.assertEqual(state, "无效震荡")
        self.assertTrue(any("缠绕" in r or "震荡" in r or "平缓" in r for r in reasons))

    def test_classify_weaken_near_high(self):
        n = 120
        up = list(np.linspace(1.0, 1.4, n - 8))
        down = list(np.linspace(1.4, 1.32, 8))
        close = _series(up + down)
        amount = _series([1e9] * (n - 5) + [2.2e9] * 5)
        bench = _series(np.linspace(1.0, 1.15, n))
        feat = compute_features(close, amount, bench)
        state, reasons = classify_horizon(feat, "short")
        self.assertIn(state, ("见顶迹象", "空头趋势", "无效震荡"))
        self.assertTrue(reasons)

    def test_zero_range_position_remains_real_low(self):
        features = {
            "ok": True,
            "ma20_slope": -0.01,
            "vol_ratio": 1.0,
            "range_pos_60": 0.0,
            "ma_spread": 0.1,
            "vol_20": 0.02,
            "vol_60": 0.02,
            "excess_10": -0.05,
            "ret_10": -0.10,
            "ret_5": -0.05,
            "above_ma20": False,
            "ma_bull": False,
            "ma_bear": True,
        }
        state, _ = classify_horizon(features, "short")
        self.assertEqual(state, STATE_DOWN)

    def test_build_comment_and_reason_block(self):
        row = {
            "short_state": "启动趋势",
            "mid_state": "无效震荡",
            "change_pct": 2.5,
            "as_of": "2026-07-21",
            "target_as_of": "2026-07-21",
            "change_source": "adata",
            "short_reasons": ["短线启动：站上MA20", "量比1.50"],
            "mid_reasons": ["中线均线缠绕"],
            "features": {
                "ret_10": 0.06,
                "excess_10": 0.03,
                "vol_ratio": 1.5,
                "range_pos_60": 0.7,
                "ma20_slope": 0.01,
            },
        }
        text = build_comment(row)
        self.assertIn("站上MA20", text)
        self.assertIn("当日涨跌", text)
        block = build_reason_block(row)
        self.assertIn("短线理由", block)
        self.assertIn("中线理由", block)
        self.assertIn("当日涨跌", block)

    def test_reason_block_marks_stale_as_of(self):
        row = {
            "change_pct": 4.6,
            "as_of": "2026-07-20",
            "target_as_of": "2026-07-21",
            "change_source": "adata",
            "short_reasons": ["短线强趋势"],
            "mid_reasons": [],
        }
        block = build_reason_block(row)
        self.assertIn("截至2026-07-20", block)
        self.assertIn("非目标日2026-07-21", block)
        self.assertNotIn("当日涨跌:", block)

    def test_ensure_etf_as_of_patches_from_spot(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 4.6,
                }
            ]
        )
        frame.attrs["source"] = "sina"
        spot = {
            "code": "512690",
            "name": "酒ETF鹏华",
            "close": 0.425,
            "change_pct": -1.62,
            "amount": 1.1e9,
            "trade_date": "2026-07-21",
        }
        with patch("stocks.etf.fetch_etf_spot_em", return_value=spot):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-21")
        self.assertTrue(meta["patched"])
        self.assertEqual(meta["as_of"], "2026-07-21")
        self.assertEqual(meta["change_source"], CHANGE_SOURCE_EM_SPOT)
        self.assertEqual(str(out.iloc[-1]["trade_date"]), "2026-07-21")
        self.assertAlmostEqual(float(out.iloc[-1]["change_pct"]), -1.62)

    def test_spot_does_not_calculate_one_day_return_from_an_older_close(self):
        frame = pd.DataFrame([{"trade_date": "2026-07-17", "close": 1.0}])
        spot = {"trade_date": "2026-07-21", "close": 1.02}
        with patch("stocks.etf.fetch_etf_spot_em", return_value=spot):
            out, _ = ensure_etf_as_of(frame, "512690", "2026-07-21")
            self.assertTrue(pd.isna(out.iloc[-1]["change_pct"]))
            spot["prev_close"] = 1.01
            out, _ = ensure_etf_as_of(frame, "512690", "2026-07-21")
            self.assertAlmostEqual(out.iloc[-1]["change_pct"], (1.02 / 1.01 - 1) * 100)

    def test_ensure_etf_as_of_trims_rows_after_target(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 1.2,
                },
                {
                    "trade_date": "2026-07-21",
                    "close": 0.425,
                    "amount": 1.1e9,
                    "change_pct": -1.62,
                },
            ]
        )

        with patch("stocks.etf.fetch_etf_spot_em", return_value=None):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-20")

        self.assertEqual(meta["as_of"], "2026-07-20")
        self.assertFalse(meta["patched"])
        self.assertEqual(out["trade_date"].tolist(), ["2026-07-20"])
        self.assertAlmostEqual(float(out.iloc[-1]["change_pct"]), 1.2)

    def test_ensure_keeps_patched_close_when_amount_missing(self):
        """amount 缺失时保留补齐价，但不得伪造量比。"""
        n = 80
        idx = pd.bdate_range("2026-03-01", periods=n)
        hist = pd.DataFrame(
            {
                "trade_date": idx.strftime("%Y-%m-%d"),
                "close": np.linspace(0.4, 0.43, n),
                "amount": [1e9] * n,
                "change_pct": [0.1] * n,
            }
        )
        spot = {
            "code": "512690",
            "name": "酒ETF",
            "close": 0.425,
            "change_pct": -1.62,
            "amount": None,
            "trade_date": "2026-07-21",
        }
        with patch("stocks.etf.fetch_etf_spot_em", return_value=spot):
            out, meta = ensure_etf_as_of(hist, "512690", "2026-07-21")
        self.assertTrue(meta["patched"])
        self.assertTrue(pd.isna(out.iloc[-1]["amount"]))
        close = out.set_index("trade_date")["close"]
        amount = out.set_index("trade_date")["amount"]
        bench = close * 0.99
        feat = compute_features(close, amount, bench)
        self.assertTrue(feat["ok"])
        self.assertAlmostEqual(float(feat["close"]), 0.425, places=4)
        self.assertIsNone(feat["vol_ratio"])
        self.assertFalse(feat["volume_available"])

    def test_missing_latest_amount_cannot_trigger_volume_start(self):
        n = 80
        close = _series([1.0] * (n - 15) + list(np.linspace(1.0, 1.12, 15)))
        amount = _series([1e9] * n)
        amount.iloc[-1] = np.nan
        bench = _series([1.0] * n)

        feat = compute_features(close, amount, bench)
        state, reasons = classify_horizon(feat, "short")

        self.assertTrue(feat["ok"])
        self.assertIsNone(feat["vol_ratio"])
        self.assertNotEqual(state, STATE_START)
        self.assertFalse(any("启动" in reason and "放量" in reason for reason in reasons))

    def test_missing_latest_benchmark_keeps_price_but_not_excess_signal(self):
        n = 80
        close = _series([1.0] * (n - 15) + list(np.linspace(1.0, 1.12, 15)))
        amount = _series([1e9] * (n - 8) + [2e9] * 8)
        bench = _series([1.0] * n)
        bench.iloc[-1] = np.nan

        feat = compute_features(close, amount, bench)
        state, reasons = classify_horizon(feat, "short")

        self.assertTrue(feat["ok"])
        self.assertAlmostEqual(feat["close"], 1.12)
        self.assertIsNone(feat["excess_10"])
        self.assertNotEqual(state, STATE_START)
        self.assertFalse(any("超额转正" in reason for reason in reasons))

    def test_partial_session_spot_does_not_compare_partial_volume_to_full_days(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 1.2,
                }
            ]
        )
        spot = {
            "code": "512690",
            "name": "酒ETF",
            "close": 0.425,
            "change_pct": -1.62,
            "amount": 8e8,
            "trade_date": "2026-07-21",
        }

        with (
            patch("stocks.etf.fetch_etf_spot_em", return_value=spot),
            patch("stocks.etf._is_partial_spot_day", return_value=True),
        ):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-21")

        self.assertTrue(pd.isna(out.iloc[-1]["amount"]))
        self.assertEqual(meta["volume_status"], "partial_session")

    def test_existing_intraday_bar_also_disables_partial_volume(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 1.2,
                },
                {
                    "trade_date": "2026-07-21",
                    "close": 0.425,
                    "amount": 8e8,
                    "change_pct": -1.62,
                },
            ]
        )

        with patch("stocks.etf._is_partial_spot_day", return_value=True):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-21")

        self.assertFalse(meta["patched"])
        self.assertTrue(pd.isna(out.iloc[-1]["amount"]))
        self.assertEqual(meta["volume_status"], "partial_session")

    def test_ensure_refuses_bad_spot(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-20",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 4.6,
                }
            ]
        )
        with patch("stocks.etf.fetch_etf_spot_em", return_value=None):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-21")
        self.assertFalse(meta["patched"])
        self.assertEqual(meta["as_of"], "2026-07-20")
        self.assertEqual(len(out), 1)

    def test_ensure_refuses_snapshot_from_different_trade_date(self):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-17",
                    "close": 0.432,
                    "amount": 1e9,
                    "change_pct": 1.2,
                }
            ]
        )
        spot = {
            "close": 0.425,
            "change_pct": -1.62,
            "amount": 1.1e9,
            "trade_date": "2026-07-21",
        }

        with patch("stocks.etf.fetch_etf_spot_em", return_value=spot):
            out, meta = ensure_etf_as_of(frame, "512690", "2026-07-20")

        self.assertFalse(meta["patched"])
        self.assertEqual(meta["as_of"], "2026-07-17")
        self.assertEqual(out["trade_date"].tolist(), ["2026-07-17"])

    def test_scale_em_price_rejects_outlier(self):
        self.assertIsNone(_scale_em_price(999999, prev_close=0.432))
        self.assertAlmostEqual(_scale_em_price(425, prev_close=0.432), 0.425, places=4)

    def test_fetch_etf_spot_includes_snapshot_trade_date(self):
        response = Mock()
        response.json.return_value = {
            "data": {
                "f43": 425,
                "f47": 100,
                "f48": 1.1e9,
                "f57": "512690",
                "f58": "酒ETF",
                "f60": 432,
                "f86": 1784621505,
                "f169": -7,
                "f170": -162,
            }
        }
        session = Mock()
        session.get.return_value = response

        with patch("stocks.etf._em_session", return_value=session):
            spot = fetch_etf_spot_em("512690", prev_close=0.432)

        assert spot is not None
        self.assertEqual(spot["trade_date"], "2026-07-21")

    def test_change_label_for_patched_spot(self):
        row = {
            "change_pct": -1.62,
            "as_of": "2026-07-21",
            "target_as_of": "2026-07-21",
            "change_source": CHANGE_SOURCE_EM_SPOT,
            "short_reasons": ["短线强趋势"],
            "mid_reasons": [],
        }
        block = build_reason_block(row)
        self.assertIn("东财实时补齐", block)

    def test_resolve_target_uses_bench_last_when_current(self):
        frame = pd.DataFrame(
            [{"trade_date": "2026-07-21", "close": 4.787, "amount": 1.0, "change_pct": 2.9}]
        )
        with patch("stocks.etf.datetime") as mock_dt, patch(
            "stocks.etf.fetch_etf_spot_em"
        ) as mock_spot:
            mock_dt.date.today.return_value = datetime.date(2026, 7, 21)
            mock_dt.datetime.now.return_value = datetime.datetime(2026, 7, 21, 16, 0, 0)
            self.assertEqual(resolve_target_as_of(frame), "2026-07-21")
            mock_spot.assert_not_called()

    def test_resolve_target_rejects_stale_snapshot_with_positive_amount(self):
        frame = pd.DataFrame(
            [{"trade_date": "2026-07-20", "close": 4.65, "amount": 1.0}]
        )
        stale_spot = {
            "close": 4.65,
            "amount": 1.2e10,
            "trade_date": "2026-07-20",
        }
        with patch("stocks.etf.datetime") as mock_dt, patch(
            "stocks.etf.fetch_etf_spot_em", return_value=stale_spot
        ):
            mock_dt.date.today.return_value = datetime.date(2026, 7, 21)
            mock_dt.datetime.now.return_value = datetime.datetime(2026, 7, 21, 10, 0, 0)
            self.assertEqual(resolve_target_as_of(frame), "2026-07-20")

    def test_resolve_target_uses_current_snapshot_with_positive_amount(self):
        frame = pd.DataFrame(
            [{"trade_date": "2026-07-20", "close": 4.65, "amount": 1.0}]
        )
        current_spot = {
            "close": 4.787,
            "amount": 1.2e10,
            "trade_date": "2026-07-21",
        }
        with patch("stocks.etf.datetime") as mock_dt, patch(
            "stocks.etf.fetch_etf_spot_em", return_value=current_spot
        ):
            mock_dt.date.today.return_value = datetime.date(2026, 7, 21)
            mock_dt.datetime.now.return_value = datetime.datetime(2026, 7, 21, 10, 0, 0)
            self.assertEqual(resolve_target_as_of(frame), "2026-07-21")

    def test_normalize_missing_close_returns_empty(self):
        from stocks.etf import _normalize_etf_frame

        df = pd.DataFrame({"trade_date": ["2026-07-21"], "open": [1.0]})
        out = _normalize_etf_frame(df, "2026-01-01")
        self.assertTrue(out.empty)

    def test_normalize_keeps_open_high_low(self):
        raw = pd.DataFrame(
            [
                {
                    "trade_date": "2026-08-07",
                    "open": 1.0,
                    "high": 1.02,
                    "low": 0.99,
                    "close": 1.01,
                    "amount": 1e8,
                    "change_pct": 1.0,
                },
                {
                    "trade_date": "2026-08-10",
                    "open": 1.05,
                    "high": 1.08,
                    "low": 1.02,
                    "close": 1.03,
                    "amount": 1.2e8,
                    "change_pct": 2.0,
                },
            ]
        )
        out = _normalize_etf_frame(raw, "2026-01-01")
        self.assertEqual(list(out.columns), [
            "trade_date", "open", "high", "low", "close", "amount", "change_pct"
        ])
        self.assertAlmostEqual(float(out.iloc[-1]["open"]), 1.05)
        self.assertAlmostEqual(float(out.iloc[-1]["high"]), 1.08)


class TestSessionPath(unittest.TestCase):
    def test_analyze_one_verifies_previous_bar_against_benchmark_calendar(self):
        dates = pd.bdate_range("2026-01-01", periods=80)
        frame = _session_frame(dates)
        bench_close = pd.Series(1.0, index=dates)

        with patch("stocks.etf.fetch_etf_frame", return_value=frame):
            row = analyze_one(
                {"code": "512010", "name": "测试ETF"},
                bench_close,
                "2025-01-01",
            )

        self.assertEqual(row["session_path"]["path_status"], "ok")
        self.assertAlmostEqual(row["session_path"]["open_pct"], 5.0)

    def test_analyze_one_without_benchmark_calendar_leaves_previous_close_missing(self):
        dates = pd.bdate_range("2026-01-01", periods=80)
        frame = _session_frame(dates)
        with patch("stocks.etf.fetch_etf_frame", return_value=frame):
            row = analyze_one(
                {"code": "512010", "name": "测试ETF"},
                pd.Series(dtype=float),
                "2025-01-01",
            )
        self.assertEqual(row["session_path"]["path_status"], "ohl_missing")
        self.assertIsNone(row["session_path"]["open_pct"])

    def test_analyze_one_does_not_use_older_close_when_previous_session_missing(self):
        dates = pd.bdate_range("2026-01-01", periods=80)
        frame = _session_frame(dates.delete(-2))
        bench_close = pd.Series(1.0, index=dates)

        with patch("stocks.etf.fetch_etf_frame", return_value=frame):
            row = analyze_one(
                {"code": "512010", "name": "测试ETF"},
                bench_close,
                "2025-01-01",
            )

        self.assertEqual(row["session_path"]["path_status"], "ohl_missing")
        self.assertIsNone(row["session_path"]["open_pct"])
        self.assertIsNone(row["session_path"]["path_label"])

    def test_gaokai_dizou(self):
        path = session_path_from_bar(
            open_=1.05, high=1.06, low=1.00, close=1.01, prev_close=1.00
        )
        self.assertAlmostEqual(path["open_pct"], 5.0)
        self.assertLess(path["close_vs_open"], -1.0)
        self.assertEqual(path["path_label"], "高开低走")

    def test_chonggao_huiluo(self):
        path = session_path_from_bar(
            open_=1.01, high=1.06, low=1.00, close=1.02, prev_close=1.00
        )
        self.assertEqual(path["path_label"], "冲高回落")
        self.assertGreater(path["upper_wick_pct"], 1.0)

    def test_dikai_gaozou(self):
        path = session_path_from_bar(
            open_=0.97, high=1.03, low=0.96, close=1.02, prev_close=1.00
        )
        self.assertEqual(path["path_label"], "低开高走")

    def test_missing_ohl_returns_gap(self):
        path = session_path_from_bar(
            open_=None, high=None, low=None, close=1.02, prev_close=1.00
        )
        self.assertIsNone(path["path_label"])
        self.assertEqual(path["path_status"], "ohl_missing")
        block = build_reason_block(
            {
                "short_reasons": ["短线震荡"],
                "mid_reasons": [],
                "session_path": path,
            }
        )
        self.assertIn("日内路径: 数据缺口(ohl_missing)", block)

    def test_neutral_path_comment_has_single_intraday_prefix(self):
        path = session_path_from_bar(
            open_=1.0, high=1.003, low=0.997, close=1.0, prev_close=1.0
        )
        self.assertEqual(path["path_label"], "震荡")
        comment = build_comment(
            {
                "short_reasons": ["短线震荡"],
                "mid_reasons": [],
                "session_path": path,
            }
        )
        self.assertIn("日内震荡", comment)
        self.assertNotIn("日内日内", comment)

    @patch("stocks.etf.fetch_etf_spot_em")
    def test_ensure_as_of_full_patch_keeps_spot_ohl(self, mock_spot):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-08-07",
                    "open": 1.0,
                    "high": 1.02,
                    "low": 0.99,
                    "close": 1.0,
                    "amount": 1e8,
                    "change_pct": 0.0,
                }
            ]
        )
        mock_spot.return_value = {
            "code": "512010",
            "name": "医药",
            "open": 1.03,
            "high": 1.08,
            "low": 1.01,
            "close": 1.04,
            "change_pct": 4.0,
            "amount": 2e8,
            "trade_date": "2026-08-10",
        }
        out, meta = ensure_etf_as_of(frame, "512010", "2026-08-10")
        self.assertTrue(meta["patched"])
        self.assertFalse(meta["ohl_patched"])
        self.assertEqual(meta["change_source"], CHANGE_SOURCE_EM_SPOT)
        last = out.iloc[-1]
        self.assertAlmostEqual(float(last["open"]), 1.03)
        self.assertAlmostEqual(float(last["high"]), 1.08)
        path = session_path_from_bar(
            open_=finite_float(last["open"]),
            high=finite_float(last["high"]),
            low=finite_float(last["low"]),
            close=finite_float(last["close"]),
            prev_close=1.0,
        )
        self.assertIsNotNone(path["path_label"])

    @patch("stocks.etf.fetch_etf_spot_em")
    def test_ensure_as_of_backfills_ohl_when_same_day_missing(self, mock_spot):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-08-07",
                    "open": 1.0,
                    "high": 1.02,
                    "low": 0.99,
                    "close": 1.0,
                    "amount": 1e8,
                    "change_pct": 0.0,
                },
                {
                    "trade_date": "2026-08-10",
                    "open": float("nan"),
                    "high": float("nan"),
                    "low": float("nan"),
                    "close": 1.04,
                    "amount": 2e8,
                    "change_pct": 4.0,
                },
            ]
        )
        mock_spot.return_value = {
            "code": "512010",
            "name": "医药",
            "prev_close": 1.0,
            "open": 1.03,
            "high": 1.08,
            "low": 1.01,
            "close": 1.04,
            "change_pct": 4.0,
            "amount": 2e8,
            "trade_date": "2026-08-10",
        }
        out, meta = ensure_etf_as_of(frame, "512010", "2026-08-10")
        self.assertFalse(meta["patched"])
        self.assertTrue(meta["ohl_patched"])
        self.assertEqual(meta["prev_close"], 1.0)
        self.assertEqual(meta["change_source"], CHANGE_SOURCE_ADATA)
        last = out.iloc[-1]
        self.assertAlmostEqual(float(last["close"]), 1.04)
        self.assertAlmostEqual(float(last["open"]), 1.03)
        self.assertAlmostEqual(float(last["high"]), 1.08)
        self.assertAlmostEqual(float(last["low"]), 1.01)
        mock_spot.assert_called_once()

    @patch("stocks.etf.fetch_etf_spot_em")
    def test_ensure_as_of_rejects_ohl_from_mismatched_snapshot(self, mock_spot):
        frame = pd.DataFrame(
            [
                {
                    "trade_date": "2026-08-07",
                    "open": 1.0,
                    "high": 1.0,
                    "low": 1.0,
                    "close": 1.0,
                    "amount": 1e8,
                    "change_pct": 0.0,
                },
                {
                    "trade_date": "2026-08-10",
                    "open": float("nan"),
                    "high": float("nan"),
                    "low": float("nan"),
                    "close": 1.01,
                    "amount": 2e8,
                    "change_pct": 1.0,
                },
            ]
        )
        mock_spot.return_value = {
            "open": 1.03,
            "high": 1.08,
            "low": 1.00,
            "close": 1.07,
            "change_pct": 7.0,
            "amount": 3e8,
            "trade_date": "2026-08-10",
        }

        out, meta = ensure_etf_as_of(frame, "512010", "2026-08-10")

        self.assertFalse(meta["patched"])
        self.assertFalse(meta["ohl_patched"])
        self.assertEqual(meta["change_source"], CHANGE_SOURCE_ADATA)
        self.assertTrue(pd.isna(out.iloc[-1]["open"]))
        self.assertAlmostEqual(float(out.iloc[-1]["close"]), 1.01)


if __name__ == "__main__":
    unittest.main()
