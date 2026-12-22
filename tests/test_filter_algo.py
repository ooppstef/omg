import unittest
from unittest import mock

import numpy as np
import pandas as pd

from stocks.filter import algo, indicator
from stocks.filter.algo import _nan, _pullback_state


class TestPullbackIndexing(unittest.TestCase):
    def test_nonfinite_indicator_is_missing(self):
        self.assertTrue(_nan(float("inf")))
        self.assertTrue(_nan(float("-inf")))

    def test_shifted_index_does_not_change_pullback_result(self):
        rows = []
        for pos in range(20):
            before_peak = pos <= 14
            rows.append(
                {
                    "high": 12.0 if pos == 14 else 11.0,
                    "low": 10.0,
                    "close": 10.8,
                    "volume": 200.0 if before_peak else 100.0,
                    "ma20": 10.7,
                    "atr": 0.5,
                    "change_pct": 1.0 if before_peak else -0.5,
                    "rv20": 1.0,
                    "close_loc": 0.5,
                }
            )
        normal = pd.DataFrame(rows)
        shifted = normal.copy()
        shifted.index = range(100, 120)

        normal_state = _pullback_state(normal)
        shifted_state = _pullback_state(shifted)

        self.assertEqual(shifted_state["days_since_peak"], 5)
        self.assertEqual(shifted_state["days_since_peak"], normal_state["days_since_peak"])
        self.assertEqual(shifted_state["ok"], normal_state["ok"])


class TestTrendRules(unittest.TestCase):
    @staticmethod
    def _rally_frame():
        close = np.array([10.0] * 60 + list(np.linspace(11.0, 13.0, 12)) + [12.9, 13.5, 14.0])
        return pd.DataFrame({
            "open": close, "high": close + 0.1, "low": close - 0.1,
            "close": close, "volume": 1e6,
        })

    def test_clear_uptrend_measures_rally_from_trough_to_peak(self):
        frame = self._rally_frame()
        self.assertTrue(algo._has_clear_uptrend(indicator.compute_all(frame)))
        frame.loc[len(frame) - 3, "low"] = 9.8
        # 近低点到峰值只有 3 根 K 线，不能用整段 lookback 冒充 5 日上升段。
        self.assertFalse(algo._has_clear_uptrend(indicator.compute_all(frame)))

    def test_limit_up_filter_respects_stock_board(self):
        frame = indicator.compute_all(self._rally_frame())
        state = {"ok": True, "score": 10, "notes": [], "risks": [],
                 "drawdown": 0.1, "dryup_ratio": 0.8, "unmet": [], "trigger_type": "完整触发"}
        with mock.patch.object(algo, "_pick_signal", return_value="窄幅企稳"), mock.patch.object(
            algo, "_trend_state", return_value=state
        ), mock.patch.object(algo, "_pullback_state", return_value=state), mock.patch.object(
            algo, "_trigger_state", return_value=state
        ):
            for code, change, accepted in (
                ("600001", 10.0, False), ("000001", 10.0, False),
                ("300001", 10.0, True), ("688001", 10.0, True),
                ("689009", 10.0, True), ("300001", 20.0, False),
                ("688001", 20.0, False),
            ):
                with self.subTest(code=code, change=change):
                    frame.loc[frame.index[-3:-1], "change_pct"] = change
                    self.assertEqual(algo.trend_pullback(code, frame) is not None, accepted)


class TestCloseLocationBoundary(unittest.TestCase):
    def test_indicator_uses_decimal_close_location_at_boundary(self):
        frame = pd.DataFrame(
            [{"open": 5.15, "high": 5.20, "low": 5.10, "close": 5.17, "volume": 100}]
        )
        result = indicator.compute_all(frame)
        self.assertEqual(result.iloc[-1]["close_loc"], 0.70)
        self.assertGreaterEqual(result.iloc[-1]["close_loc"], algo.TREND_PULLBACK_RULES["close_loc_trigger_min"])

    def test_indicator_preserves_missing_close_location_for_zero_range(self):
        frame = pd.DataFrame(
            [{"open": 5.10, "high": 5.10, "low": 5.10, "close": 5.10, "volume": 100}]
        )
        result = indicator.compute_all(frame)
        self.assertTrue(pd.isna(result.iloc[-1]["close_loc"]))

    def test_close_location_preserves_scores_and_strict_boundaries(self):
        frame = pd.DataFrame([
            {"high": 10.82, "low": 10.58, "close": 10.76, "volume": 100},  # 600797
            {"high": 5.20, "low": 5.10, "close": 5.1699, "volume": 100},
            {"high": 5.20, "low": 5.10, "close": 5.16, "volume": 100},
            {"high": 5.20, "low": 5.10, "close": 5.125, "volume": 100},
        ])
        loc = indicator.compute_all(frame)["close_loc"]
        self.assertEqual(loc.iloc[0], 0.75)
        self.assertLess(loc.iloc[1], 0.70)
        self.assertEqual(loc.iloc[2], 0.60)
        self.assertEqual(loc.iloc[3], 0.25)


class TestPatternNames(unittest.TestCase):
    def test_narrow_stabilization_allows_a_down_close(self):
        frame = pd.DataFrame(
            [
                {"open": 10.0, "high": 10.2, "low": 9.8, "close": 10.1, "change_pct": 0.5, "amplitude": 2.0},
                {"open": 10.1, "high": 10.3, "low": 9.9, "close": 10.2, "change_pct": 0.5, "amplitude": 2.0},
                {"open": 10.2, "high": 10.4, "low": 10.0, "close": 10.3, "change_pct": 0.5, "amplitude": 2.0},
                {"open": 10.3, "high": 10.4, "low": 10.26, "close": 10.28, "change_pct": -0.2, "amplitude": 1.0},
            ]
        )
        self.assertEqual(algo._detect_pattern(frame), "窄幅企稳")

    def test_small_body_sideways_does_not_require_volume(self):
        frame = pd.DataFrame(
            [
                {"open": 10.00, "high": 10.03, "low": 9.996, "close": 10.01},
                {"open": 10.01, "high": 10.04, "low": 9.996, "close": 10.02},
                {"open": 10.02, "high": 10.05, "low": 9.995, "close": 10.03},
            ]
        )
        self.assertEqual(algo._detect_pattern(frame), "小实体横住")

    def test_falling_slowdown_includes_a_turn_up(self):
        frame = pd.DataFrame(
            [
                {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "change_pct": -2.0},
                {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "change_pct": -3.0},
                {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "change_pct": 1.0},
            ]
        )
        with mock.patch.object(algo, "_detect_pattern", return_value=None):
            self.assertEqual(algo._pick_signal(frame), "跌势放缓")


class TestTriggerClassification(unittest.TestCase):
    @staticmethod
    def _frame(
        rv20=1.2,
        close_loc=0.8,
        ppo_hist=(-1.0, 0.0, 1.0),
        ppo=(-3.0, -2.0, -1.0),
        ppo_signal=(0.0, 0.0, 0.0),
        adosc=(0.0, 1.0, 2.0),
        prev_high=10.0,
    ):
        return pd.DataFrame(
            [
                {
                    "close": 10.0,
                    "ma5": 9.9,
                    "high": prev_high if pos == 1 else 10.1,
                    "rv20": rv20,
                    "close_loc": close_loc,
                    "ppo_hist": ppo_hist[pos],
                    "ppo": ppo[pos],
                    "ppo_signal": ppo_signal[pos],
                    "adosc": adosc[pos],
                }
                for pos in range(3)
            ]
        )

    def test_full_trigger_has_no_unmet_key_conditions(self):
        state = algo._trigger_state(self._frame(), "窄幅企稳")
        self.assertTrue(state["ok"])
        self.assertEqual(state["trigger_type"], "完整触发")
        self.assertEqual(state["unmet"], [])

    def test_volume_warning_exists_on_both_sides_of_repair_threshold(self):
        for rv20 in (0.6995, 0.70):
            with self.subTest(rv20=rv20):
                state = algo._trigger_state(self._frame(rv20=rv20), "窄幅企稳")
                self.assertTrue(state["ok"])
                self.assertEqual(state["trigger_type"], "修复入选")
                self.assertEqual("触发量能不足" in state["risks"], rv20 >= 0.70)
                self.assertIn("触发量能不足", state["unmet"])

    def test_repair_selected_by_adosc_still_reports_weak_ppo(self):
        state = algo._trigger_state(
            self._frame(
                ppo_hist=(0.0, 0.0, 0.0),
                ppo=(-1.0, -1.0, -1.0),
            ),
            "窄幅企稳",
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["trigger_type"], "修复入选")
        self.assertNotIn("PPO修复不足", state["risks"])
        self.assertIn("PPO修复不足", state["unmet"])

    def test_repair_selected_by_ppo_still_reports_weak_fund_flow(self):
        state = algo._trigger_state(
            self._frame(
                ppo_hist=(-1.0, -1.0, 0.0),
                ppo=(-3.0, -2.0, -2.0),
                adosc=(2.0, 1.0, 0.0),
            ),
            "窄幅企稳",
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["trigger_type"], "修复入选")
        self.assertNotIn("资金流确认不足", state["risks"])
        self.assertIn("资金流确认不足", state["unmet"])

    def test_trend_pullback_outputs_trigger_type_and_unmet_conditions(self):
        frame = indicator.compute_all(TestTrendRules._rally_frame())
        state = {
            "ok": True,
            "score": 10,
            "notes": [],
            "risks": [],
            "drawdown": 0.1,
            "dryup_ratio": 0.8,
        }
        trigger = {
            "ok": True,
            "score": 20,
            "notes": [],
            "risks": [],
            "trigger_type": "修复入选",
            "unmet": ["触发量能不足", "PPO修复不足"],
        }
        with mock.patch.object(algo, "_pick_signal", return_value="窄幅企稳"), mock.patch.object(
            algo, "_trend_state", return_value=state
        ), mock.patch.object(algo, "_pullback_state", return_value=state), mock.patch.object(
            algo, "_trigger_state", return_value=trigger
        ):
            result = algo.trend_pullback("600001", frame)

        self.assertEqual(result["触发类型"], "修复入选")
        self.assertEqual(result["候选类型"], "标准企稳")
        self.assertIn("触发量能不足", result["未满足关键条件"])
        self.assertIn("PPO修复不足", result["未满足关键条件"])
        self.assertIn("PPO修复不足", result["风险说明"])
        self.assertNotEqual(result["风险说明"], "无明显风险")


if __name__ == "__main__":
    unittest.main()
