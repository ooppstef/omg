from contextlib import redirect_stderr, redirect_stdout
import io
import sys
import types
import unittest
from unittest.mock import patch

import pandas as pd

import main_controller
from stocks import main
from stocks.filter import entry


class TestCli(unittest.TestCase):
    def test_retired_local_watchlist_commands_are_rejected(self):
        with patch("main_controller.run_command") as dispatch, redirect_stderr(io.StringIO()):
            for command in ("copy", "notice", "list"):
                with self.subTest(command=command), patch("sys.argv", ["omg", command]):
                    with self.assertRaises(SystemExit) as error:
                        main_controller.main()
                    self.assertEqual(error.exception.code, 2)
        dispatch.assert_not_called()

    def test_init_command_is_available(self):
        self.assertIn("init", main_controller.COMMANDS)

    def test_web_command_opens_local_workbench(self):
        self.assertIn("web", main_controller.COMMANDS)
        with patch("stocks.ths_web.main", return_value=None) as web_main:
            main_controller.run_command("web")
        web_main.assert_called_once_with()

    def test_non_tty_filter_selection_reads_one_line(self):
        with patch("sys.stdin", io.StringIO("1\n")):
            self.assertEqual(main._read_key(), "1")

    def test_windows_tty_filter_selection_uses_msvcrt(self):
        stdin = io.StringIO()
        stdin.isatty = lambda: True
        fake_msvcrt = types.SimpleNamespace(getwch=lambda: "1")
        with (
            patch("sys.platform", "win32"),
            patch("sys.stdin", stdin),
            patch.dict(sys.modules, {"msvcrt": fake_msvcrt}),
        ):
            self.assertEqual(main._read_key(), "1")

    @patch("main_controller.run_command", return_value=False)
    def test_main_returns_nonzero_when_command_fails(self, _run):
        with patch("sys.argv", ["omg", "mood"]):
            self.assertEqual(main_controller.main(), 1)


class TestFilterEntry(unittest.TestCase):
    def test_current_pool_uses_current_names_and_counts_unknown_identity(self):
        all_data = {
            "000001": object(),
            "000002": object(),
            "000003": object(),
            "000004": object(),
            "000005": object(),
            "000099": object(),
        }
        universe = {
            "000001": "当期正常",
            "000002": "ST样本",
            "000003": "退市样本",
            "000004": "",
            "000005": "",
        }
        name_map = {"000001": "ST旧名", "000004": "基础表名称"}

        pool, names, stats = entry._build_current_pool(all_data, universe, name_map)

        self.assertEqual(list(pool), ["000001", "000004"])
        self.assertEqual(names, {"000001": "当期正常", "000004": "基础表名称"})
        self.assertEqual(
            stats,
            {"not_current": 1, "st_or_delisted": 2, "unknown": 1},
        )

    def test_run_strategy_filters_to_current_universe_and_target_date(self):
        universe = {
            "000001": "当期正常",
            "000002": "ST样本",
            "000003": "退市样本",
            "000004": "",
        }
        all_data = {
            code: pd.DataFrame({"close": [10.0]})
            for code in ("000001", "000002", "000003", "000004", "000099")
        }
        screened = []

        def strategy(code, _df):
            screened.append(code)
            return {"code": code, "name": "", "总分": 1.0}

        output = io.StringIO()
        with (
            patch.object(entry.filter_db, "get_current_universe", return_value=universe),
            patch.object(entry.filter_db, "ensure_data", return_value="2026-07-17") as ensure,
            patch.object(entry.filter_db, "load_all", return_value=all_data) as load,
            patch.object(entry, "_get_name_map", return_value={}),
            patch.object(entry.indicator, "compute_all", side_effect=lambda df: df),
            patch.object(entry, "STRATEGIES", {"1": ("测试策略", strategy)}),
            redirect_stdout(output),
        ):
            self.assertTrue(entry.run_strategy("1"))

        ensure.assert_called_once_with(progress=True, codes=["000001", "000004"])
        load.assert_called_once_with(min_rows=60, target_date="2026-07-17")
        self.assertEqual(screened, ["000001"])
        text = output.getvalue()
        self.assertIn("实际筛选池 1 只", text)
        self.assertIn("排除非当期 1", text)
        self.assertIn("ST/退市 2", text)
        self.assertIn("身份未知 1", text)
        self.assertIn("000001 当期正常", text)

    def test_result_lines_show_trigger_type_and_unmet_conditions(self):
        hit = {
            "code": "000001",
            "name": "测试股",
            "形态": "窄幅企稳",
            "候选类型": "高风险修复",
            "触发类型": "修复入选",
            "未满足关键条件": "触发量能不足；PPO修复不足",
            "风险说明": "触发量能不足，PPO修复不足",
        }

        text = "\n".join(entry._result_lines(1, hit))

        self.assertIn("触发类型:修复入选", text)
        self.assertIn("未满足关键条件:触发量能不足；PPO修复不足", text)


if __name__ == "__main__":
    unittest.main()
