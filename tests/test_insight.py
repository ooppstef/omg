from datetime import date, timedelta
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from stocks import review_html
from stocks.insight import backtest, cli, config, ebb, factors, labels, predict, report, rps, snapshot, store, themes


def _quote(code, day, close, high=None, change=None, amount=1e8, low=None, open_=None):
    high = close if high is None else high
    low = close if low is None else low
    open_ = close if open_ is None else open_
    return {
        "code": code,
        "trade_date": day,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1e6,
        "amount": amount,
        "change_pct": change,
        "turnover": 1.0,
    }


def _history(codes, days=30):
    rows = []
    base = date(2026, 1, 1)
    for i in range(days):
        day = (base + timedelta(days=i)).isoformat()
        for j, code in enumerate(codes):
            close = 10.0 + i * 0.1 + j * 0.01
            rows.append(_quote(code, day, round(close, 4), change=1.0))
    return rows


class TestInsightFactors(unittest.TestCase):
    def test_leader_is_chosen_before_today_and_missing_members_do_not_vote(self):
        codes = ["000001", "000002", "000003"]
        rows = _history(codes, 4)
        for row in rows:
            if row["code"] == codes[0]:
                row["change_pct"] = -8 if row["trade_date"] == "2026-01-04" else 10
            if row["code"] == codes[1] and row["trade_date"] == "2026-01-04":
                row["change_pct"] = 10
        quotes = pd.DataFrame(rows)
        members = [{"code": code} for code in codes]
        metrics = factors.compute_theme_metrics("2026-01-04", members, quotes)
        self.assertEqual(metrics["leader_code"], "000001")
        self.assertEqual(metrics["leader_status"], "大面")
        missing = [{"code": code} for code in ["600001", "600002", "600003"]]
        self.assertIsNone(factors.compute_theme_metrics("2026-01-04", missing, quotes))

    def test_premium_breadth_and_big_loss(self):
        rows = _history(["000001", "000002", "000003", "000004", "000005"], days=8)
        day5 = "2026-01-05"
        day6 = "2026-01-06"
        for row in rows:
            if row["trade_date"] == day5 and row["code"] in {"000001", "000002"}:
                row.update(close=11.0, high=11.0, change_pct=10.0)
            if row["trade_date"] == day6:
                if row["code"] == "000001":
                    row.update(close=11.33, high=11.4, change_pct=3.0)
                elif row["code"] == "000002":
                    row.update(close=10.34, high=10.4, change_pct=-6.0)
                elif row["code"] == "000003":
                    row.update(close=10.2, high=10.2, change_pct=1.0)
                elif row["code"] == "000004":
                    row.update(close=10.5, high=10.5, change_pct=2.0)
                elif row["code"] == "000005":
                    row.update(close=10.1, high=10.2, change_pct=0.5)
        quotes = pd.DataFrame(rows)
        members = [{"code": "000001", "name": "甲"}, {"code": "000002", "name": "乙"}, {"code": "000003", "name": "丙"}]
        metrics = factors.compute_theme_metrics(day6, members, quotes)
        self.assertEqual(metrics["member_count"], 3)
        self.assertAlmostEqual(metrics["premium_median"], -1.5)
        self.assertAlmostEqual(metrics["big_loss_rate"], 0.5)
        self.assertAlmostEqual(metrics["promotion_rate"], 0.0)
        self.assertAlmostEqual(metrics["up_ratio"], 2 / 3, places=4)
        self.assertEqual(metrics["limit_up_count"], 0)
        self.assertIsNotNone(metrics["excess1"])

    def test_exact_limit_up_pool_overrides_approximation(self):
        rows = _history(["000001", "000002", "000003"], days=6)
        day = "2026-01-06"
        for row in rows:
            if row["trade_date"] == day and row["code"] == "000001":
                row.update(close=11.0, high=11.0, change_pct=10.0)
        quotes = pd.DataFrame(rows)
        prepared = factors.prepare_quotes(quotes, day, limit_up_codes={"000002"}, zhaban_codes=set())
        today = prepared.loc[prepared["trade_date"] == day].set_index("code")
        self.assertTrue(bool(today.at["000002", "hit"]))
        self.assertFalse(bool(today.at["000001", "hit"]))


class TestThemeEbb(unittest.TestCase):
    def test_one_failed_leader_is_not_three_independent_signals(self):
        metrics = {
            "premium_count": 1, "premium_median": -8, "big_loss_rate": 1,
            "leader_status": "大面", "up_ratio": 0.8,
        }
        self.assertEqual(ebb.evaluate(metrics)["state"], "normal")
        self.assertEqual(ebb.evaluate({**metrics, "up_ratio": 0.2})["state"], "confirm")

    def test_no_recovery_from_missing_evidence_or_a_single_bounce(self):
        self.assertEqual(ebb.evaluate({"up_ratio": 0.2}, prev_state="confirm")["state"], "confirm")
        metrics = {"premium_median": 1, "lianban_premium_median": -2, "up_ratio": 0.8}
        self.assertNotEqual(ebb.evaluate(metrics, prev_state="confirm")["state"], "recover")

    def test_warn_confirm_and_recover(self):
        weak = {
            "premium_median": -1.5,
            "lianban_premium_median": -2.0,
            "up_ratio": 0.3,
            "zhaban_rate": 0.45,
            "big_loss_rate": 0.2,
            "leader_status": "断板",
            "leader_fade": 1,
            "excess5": -1.0,
            "amount_share_chg": -0.05,
            "limit_up_count": 2,
        }
        first = ebb.evaluate(weak)
        self.assertEqual(first["state"], "warn")
        second = ebb.evaluate(weak, prev_state=first["state"])
        self.assertEqual(second["state"], "confirm")
        recovered = {
            "premium_median": 2.0,
            "lianban_premium_median": 3.0,
            "up_ratio": 0.6,
            "zhaban_rate": 0.2,
            "big_loss_rate": 0.0,
            "leader_status": "涨停",
            "leader_fade": 0,
            "excess5": 1.0,
            "amount_share_chg": 0.05,
            "limit_up_count": 4,
        }
        self.assertEqual(ebb.evaluate(recovered, prev_state="confirm")["state"], "recover")
        self.assertEqual(ebb.evaluate(recovered, prev_state="recover")["state"], "normal")

    def test_extreme_single_day_confirms(self):
        metrics = {
            "premium_median": -6.0,
            "lianban_premium_median": None,
            "up_ratio": 0.2,
            "zhaban_rate": 0.5,
            "big_loss_rate": 0.5,
            "leader_status": "大面",
            "leader_fade": 1,
            "excess5": -2.0,
            "amount_share_chg": -0.2,
            "limit_up_count": 0,
        }
        self.assertEqual(ebb.evaluate(metrics)["state"], "confirm")


class TestStoreAndSnapshot(unittest.TestCase):
    def test_a_week_away_settles_due_outcomes_but_does_not_extend_tracking(self):
        codes = ["000001", "000002", "000003"]
        quotes = pd.DataFrame(_history(codes, 10))
        theme = {"name": "甲", "board_codes": ["A"], "members": [{"code": c} for c in codes]}
        with store.connection(":memory:") as conn:
            for day in ("2026-01-02", "2026-01-10"):
                snapshot.run(day, conn=conn, themes=[theme], quotes=quotes, use_pools=False)
            result = backtest.evaluate(conn, None)
            self.assertEqual(result["walk_forward"]["5"]["matured"], 1)
            with patch.object(factors, "fetch_member_quotes", side_effect=AssertionError):
                self.assertIsNone(cli._quotes_for_store(conn, "2026-01-10"))

    def test_maturity_tracking_cold_start_and_atomic_rerun(self):
        codes = ["000001", "000002", "000003", "000004", "000005", "000006"]
        quotes = pd.DataFrame(_history(codes, 10))
        first, other = [
            {"name": name, "board_codes": [name], "members": [{"code": c} for c in cs]}
            for name, cs in (("甲", codes[:3]), ("乙", codes[3:]))
        ]
        with store.connection(":memory:") as conn, patch.object(config, "MIN_STATE_DAYS", 2):
            def run(day, selected):
                return snapshot.run(
                    f"2026-01-{day:02d}", conn=conn, quotes=quotes, themes=selected,
                    use_pools=False,
                )
            self.assertEqual(run(2, [first, other])["predictions"], 0)
            self.assertEqual(run(3, [other])["predictions"], 0)
            self.assertEqual(run(4, [other])["predictions"], 2)
            view = report.render_section(conn, "2026-01-04")
            self.assertIn("离榜跟踪", view)
            self.assertIn("1日上涨概率预测", view)
            self.assertIn("3日历史上涨频率", view)
            with patch.object(predict, "predict", side_effect=ValueError("写入失败")):
                with self.assertRaisesRegex(ValueError, "写入失败"):
                    run(4, [other])
            self.assertEqual(report.render_section(conn, "2026-01-04"), view)
            for i in range(5, 8):
                self.assertEqual(run(i, [other])["themes"], 2)
            self.assertEqual(run(8, [other])["themes"], 1)
            stored = backtest.evaluate(conn, None, "2026-01-08")
            self.assertEqual(stored["walk_forward"]["5"]["matured"], 4)
            self.assertEqual(stored, backtest.evaluate(conn, quotes, "2026-01-08"))
            self.assertEqual(backtest.evaluate(conn, None, "2026-01-04")["walk_forward"]["5"]["matured"], 0)
            run(8, [other])
            self.assertEqual(stored, backtest.evaluate(conn, None, "2026-01-08"))

    def test_replacement_removes_stale_derived_rows_and_exact_pool_overrides_streak(self):
        codes = ["000001", "000002", "000003", "000004", "000005", "000006"]
        quotes = pd.DataFrame(_history(codes, 8))
        first, other = [
            {"name": name, "board_codes": [name], "members": [{"code": c} for c in cs]}
            for name, cs in (("甲", codes[:3]), ("乙", codes[3:]))
        ]
        day = "2026-01-08"
        pools = {
            "zt": [{"代码": "000001", "连板数": 4}],
            "prev": [{"代码": "000001", "昨日连板数": 3}],
            "zb": [],
        }
        with store.connection(":memory:") as conn, patch("stocks.mood.fetch_pools_for_date", return_value=pools):
            snapshot.run(day, conn=conn, quotes=quotes, themes=[first, other])
            self.assertEqual(store.load_high_stocks(conn, day)[0]["boards"], 4)
            metrics = store.load_theme_daily(conn, day)[0]
            self.assertEqual(metrics["promotion_rate"], 1)
            self.assertEqual(metrics["lianban_premium_median"], 1)
            snapshot.run(day, conn=conn, quotes=quotes, themes=[other])
            self.assertEqual(store.load_high_stocks(conn, day), [])
            self.assertEqual(len(store.load_theme_state(conn, day)), 1)
            before = store.load_predictions(conn, day)
            self.assertEqual(len(before), 3)
            self.assertEqual(predict.predict(conn, day, prices=pd.DataFrame(), themes=cli._themes_for(conn, day)), [])
            self.assertEqual(store.load_predictions(conn, day), before)
            self.assertEqual(len(store.load_theme_members(conn, day)), 3)
            self.assertIsNotNone(store.load_market_context(conn, day))

    def test_overlapping_themes_survive_and_source_is_as_of_that_day(self):
        members = [{"code": c} for c in ("000001", "000002", "000003")]
        a = {"name": "甲", "board_codes": ["A"], "members": members}
        b = {**a, "name": "乙", "board_codes": ["B"]}
        with store.connection(":memory:") as conn:
            first = store.save_theme_snapshot(conn, "2026-01-05", [a, b])
            self.assertNotEqual(first[0]["theme_id"], first[1]["theme_id"])
            second = store.save_theme_snapshot(conn, "2026-01-06", [b, {**a, "name": "新甲", "source": "watch"}])
            self.assertEqual(first[0]["theme_id"], second[1]["theme_id"])
            before = store.load_themes(conn, "2026-01-05")
            self.assertEqual((before[0]["name"], before[0]["source"]), ("甲", "active"))

    def test_theme_identity_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = store.connect(Path(tmp) / "insight.db")
            themes_day1 = [
                {
                    "name": "机器人",
                    "aliases": [],
                    "board_codes": ["BK1"],
                    "board_names": {"BK1": "机器人"},
                    "source": "active",
                    "members": [
                        {"code": "000001", "name": "甲"},
                        {"code": "000002", "name": "乙"},
                        {"code": "000003", "name": "丙"},
                    ],
                }
            ]
            saved1 = store.save_theme_snapshot(conn, "2026-01-05", themes_day1)
            themes_day2 = [{**themes_day1[0], "name": "人形机器人", "source": "watch"}]
            saved2 = store.save_theme_snapshot(conn, "2026-01-06", themes_day2)
            self.assertEqual(saved1[0]["theme_id"], saved2[0]["theme_id"])
            self.assertEqual(len(store.load_themes(conn)), 1)
            conn.close()

    @patch("subprocess.run")
    def test_snapshot_and_report_do_not_launch_external_clients(self, run_process):
        codes = ["000001", "000002", "000003", "000004", "000005"]
        rows = _history(codes, days=41)
        # 最后两天制造退潮：昨涨停今日大面。
        for row in rows:
            if row["trade_date"] == "2026-02-09" and row["code"] in {"000001", "000002"}:
                row.update(close=11.0, high=11.0, change_pct=10.0)
            if row["trade_date"] == "2026-02-10":
                if row["code"] == "000001":
                    row.update(close=10.5, high=10.6, change_pct=-4.5)
                elif row["code"] == "000002":
                    row.update(close=9.9, high=10.0, change_pct=-10.0)
        quotes = pd.DataFrame(rows)
        themes_in = [
            {
                "name": "机器人",
                "aliases": [],
                "board_codes": ["BK1"],
                "board_names": {"BK1": "机器人"},
                "source": "both",
                "members": [
                    {"code": "000001", "name": "甲"},
                    {"code": "000002", "name": "乙"},
                    {"code": "000003", "name": "丙"},
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with store.connection(Path(tmp) / "insight.db") as conn:
                result = snapshot.run(
                    "2026-02-10",
                    conn=conn,
                    quotes=quotes,
                    themes=themes_in,
                    use_pools=False,
                )
                self.assertEqual(result["trade_date"], "2026-02-10")
                self.assertEqual(result["themes"], 1)
                self.assertEqual(result["predictions"], 0)
                self.assertEqual(result["history"], 3)
                states = store.load_theme_state(conn, "2026-02-10")
                self.assertEqual(states[0]["state"], "confirm")
                predictions = store.load_predictions(conn, "2026-02-10")
                self.assertTrue(any(row["prob_up"] is not None for row in predictions))
                html = report.render_section(conn, "2026-02-10")
                self.assertIn('id="insight"', html)
                self.assertIn("机器人", html)
                self.assertIn("退潮确认", html)
                self.assertIn("历史上涨频率", html)
                self.assertNotIn("上涨概率预测", html)
                self.assertLess(html.index("高位股次日风险"), html.index("题材整体涨跌"))
                run_process.assert_not_called()
                self.assertIn("return-row", html)
                self.assertNotIn("解除条件", html)
                self.assertNotIn("正常跟踪", html)

    def test_predict_rows_use_model_state_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with store.connection(Path(tmp) / "insight.db") as conn:
                model = {
                    "version": predict.MODEL_VERSION,
                    "trained_until": "2026-01-05",
                    "horizons": {
                        "3": {
                            "base_rate": 0.5,
                            "states": {"normal": 0.6, "confirm": 0.2},
                            "counts": {"confirm": 30},
                            "days": {"confirm": 22},
                            "sample": 100,
                        }
                    },
                }
                rows = predict.predict_rows(
                    conn,
                    "2026-01-06",
                    [{"theme_id": 1, "state": "confirm"}],
                    model=model,
                )
                self.assertEqual(rows[0]["horizon"], 3)
                self.assertAlmostEqual(rows[0]["prob_up"], 0.2)


class TestRpsAndBacktest(unittest.TestCase):
    def test_high_alerts_separate_missed_losses_from_false_alarms(self):
        panel = [
            {"trade_date": "01", "end_1": "02", "state": state, "high_loss": losses}
            for state, losses in [("warn", [1, 0]), ("confirm", [1]), ("normal", [0, 1]), ("recover", [])]
        ]
        result = backtest.evaluate_alerts(panel)
        self.assertEqual((result["observed"], result["alerted"]), (5, 3))
        self.assertEqual((result["caught_losses"], result["missed_losses"]), (2, 1))
        self.assertEqual((result["alerted_loss_rate"], result["other_loss_rate"]), (0.6667, 0.5))
        self.assertIsNone(backtest.evaluate_alerts([])["recall"])

    def test_cutoff_and_high_loss_are_independent_of_theme_direction(self):
        codes = ["000001", "000002", "000003"]
        days = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]
        closes = [(10, 10, 10), (11, 10, 10), (12.1, 10, 10), (13.31, 10, 10), (12, 11, 11)]
        quotes = pd.DataFrame([
            _quote(code, day, price) for day, prices in zip(days, closes) for code, price in zip(codes, prices)
        ])
        themes_in = [
            {"name": name, "board_codes": [name], "members": [{"code": c, "name": c} for c in codes]}
            for name in ("甲", "乙")
        ]
        with store.connection(":memory:") as conn:
            snapshot.run(days[3], conn=conn, themes=themes_in, quotes=quotes, use_pools=False)
            stocks = store.load_high_stocks(conn, days[3])
            self.assertEqual([(s["code"], s["boards"]) for s in stocks], [("000001", 3)])
            self.assertIn("日线近似", report.render_section(conn, days[3]))
            before = predict.train(conn, quotes, days[3])
            self.assertEqual(before["high_loss"]["sample"], 0)
            self.assertEqual(before["horizons"]["1"]["sample"], 0)
            after = predict.train(conn, quotes, days[4])
            self.assertEqual(after["high_loss"]["sample"], 1)
            self.assertEqual(after["high_loss"]["hits"]["normal"], 1)
            self.assertEqual(after["horizons"]["1"]["hits"]["normal"], 2)
            self.assertEqual(after["horizons"]["3"]["sample"], 0)
            self.assertIsNone(predict.load_model(conn, days[3]))
            self.assertEqual(predict.load_model(conn, days[4])["trained_until"], days[4])
            self.assertEqual(predict.predict_rows(conn, days[4], store.load_theme_state(conn, days[3])), [])

    def test_walk_forward_waits_for_outcome_and_counts_signal_days(self):
        panel = [
            {"trade_date": f"0{i}", "end_3": f"0{i+3}", "state": "warn", "up_3": int(i != 1)}
            for i in range(1, 6)
        ]
        with patch.object(config, "MIN_STATE_DAYS", 2):
            result = backtest.walk_forward([panel[0], panel[0], *panel[1:]], 3)
        self.assertEqual((result["n"], result["days"]), (1, 1))
        # 到第五日只有第一日两条失败和第二日一条成功已到期。
        self.assertAlmostEqual(result["baseline_brier"], (1 - 3.5 / 8) ** 2, places=6)
        self.assertEqual(result["brier_improvement"], 0.0)
        self.assertEqual(result["brier"], result["baseline_brier"])

    def test_stock_rps_orders_strongest_highest(self):
        rows = []
        base = date(2026, 1, 1)
        for i in range(25):
            day = (base + timedelta(days=i)).isoformat()
            rows.append(_quote("000001", day, 10 + i * 0.5, change=1.0))
            rows.append(_quote("000002", day, 10 + i * 0.1, change=1.0))
            rows.append(_quote("000003", day, 10.0, change=1.0))
        result = rps.stock_rps(pd.DataFrame(rows), "2026-01-25", windows=(20,))
        self.assertGreater(result["000001"]["rps20"], result["000002"]["rps20"])
        self.assertGreater(result["000002"]["rps20"], result["000003"]["rps20"])

    def test_backtest_evaluates_states(self):
        panel = [
            {"state": "normal", "fwd_1": 1.0, "fwd_3": 2.0, "fwd_5": 3.0},
            {"state": "normal", "fwd_1": -1.0, "fwd_3": -2.0, "fwd_5": -3.0},
            {"state": "confirm", "fwd_1": -2.0, "fwd_3": -4.0, "fwd_5": -5.0},
        ]
        result = backtest.evaluate_states(panel)
        self.assertEqual(result["normal"]["n"], 2)
        self.assertAlmostEqual(result["normal"]["up_rate_3"], 0.5)
        self.assertEqual(result["confirm"]["up_rate_1"], 0.0)

    def test_labels_forward_return(self):
        quotes = pd.DataFrame(_history(["000001", "000002"], days=10))
        ret = labels.forward_return(quotes, "2026-01-05", ["000001", "000002"], 3)
        self.assertIsNotNone(ret)
        self.assertAlmostEqual(ret, (10.0 + 7 * 0.1) / (10.0 + 4 * 0.1) * 100 - 100, places=2)


class TestThemes(unittest.TestCase):
    def test_watch_name_with_missing_industry_does_not_hide_later_industries(self):
        spot = pd.DataFrame([
            {"代码": "000001", "名称": "甲", "最新价": 10, "涨跌幅": 1, "所属行业": None},
            {"代码": "000002", "名称": "乙", "最新价": 20, "涨跌幅": 1, "所属行业": "银行"},
        ])
        with patch("stocks.rank._fetch_spot", return_value=spot), patch(
            "stocks.tags.hot_concept_names", return_value=[]
        ):
            names = themes._watch_names(["000001", "000002"])
        self.assertEqual(names, {"000001": [], "000002": ["银行"]})

    def test_stale_or_truncated_board_is_not_a_full_snapshot(self):
        stamp = int(pd.Timestamp("2026-01-06 15:00", tz="Asia/Shanghai").timestamp())
        rows = [{"f12": f"{i:06}", "f14": str(i), "f124": stamp} for i in (1, 2, 3)]
        with patch("stocks.strength._em_page", return_value=(rows, 5)):
            self.assertEqual(themes._board_members("BK1", trade_date="2026-01-06"), [])
        with patch("stocks.strength._em_page", return_value=(rows, 3)):
            self.assertEqual(themes._board_members("BK1", trade_date="2026-01-05"), [])
            self.assertEqual(len(themes._board_members("BK1", trade_date="2026-01-06")), 3)

    def test_eastmoney_member_keys_and_date_guard(self):
        active = {"quote_trade_date": "2026-01-06", "themes": [{"name": "甲", "board_codes": ["BK1"]}]}
        stamp = int(pd.Timestamp("2026-01-06 15:00", tz="Asia/Shanghai").timestamp())
        rows = [
            {"f12": f"{i:06}", "f14": name, "f124": stamp}
            for i, name in enumerate(("甲", "乙", "丙", "ST丁"), 1)
        ]
        with patch("stocks.strength.analyze", return_value=active), patch(
            "stocks.strength._paged_rows", return_value=rows
        ):
            result = themes.collect_themes(watch_codes_list=[], trade_date="2026-01-06")
            self.assertEqual([m["name"] for m in result[0]["members"]], ["甲", "乙", "丙"])
            with self.assertRaisesRegex(ValueError, "报价日"):
                themes.collect_themes(watch_codes_list=[], trade_date="2026-01-05")

    def test_collect_themes_adds_watch_theme_and_marks_both(self):
        active = [
            {"name": "机器人", "aliases": [], "board_codes": ["BK1"]},
        ]
        board_rows = {
            "concept": [{"f12": "BK1", "f14": "机器人"}, {"f12": "BK2", "f14": "固态电池"}],
            "industry": [],
        }
        members = {
            "BK1": [("000001", "甲"), ("000002", "乙"), ("000003", "丙")],
            "BK2": [("000004", "丁"), ("000005", "戊"), ("000006", "己")],
        }
        result = themes.collect_themes(
            active_themes=active,
            board_rows=board_rows,
            members_by_board=members,
            watch_codes_list=["000004"],
            watch_names_by_code={"000004": ["固态电池"]},
        )
        by_name = {item["name"]: item for item in result}
        self.assertIn("固态电池", by_name)
        self.assertEqual(by_name["固态电池"]["source"], "watch")
        self.assertEqual(by_name["机器人"]["source"], "active")


class TestReviewHtmlInsight(unittest.TestCase):
    def _body(self, with_insight=True):
        sections = "".join(
            f'<section class="section" id="{section}"><h2>{section}</h2></section>'
            for section in review_html.SECTION_IDS
        )
        extra = '<section class="section" id="insight"><h2>洞察</h2></section>' if with_insight else ""
        return (
            '<header class="wrap masthead">head</header>'
            '<nav class="toc">nav</nav>'
            '<main id="main" class="wrap">' + sections + extra + "</main>"
        )

    def test_optional_insight_section_is_accepted(self):
        review_html.validate_body(self._body(True))
        review_html.validate_body(self._body(False))
        page = review_html.render_body(self._body(True), title="测试")
        self.assertIn('id="insight"', page)
        self.assertIn("洞察", page)

    def test_markdown_insight_heading_maps_to_last_section(self):
        parts = review_html.split_markdown_sections("## 洞察\n机器人退潮预警。")
        self.assertEqual(parts["insight"], "机器人退潮预警。")
        page = review_html.render_markdown(
            "## 洞察\n机器人退潮预警。", title="复盘", data_date="2026-12-24"
        )
        self.assertIn('id="insight"', page)
        self.assertIn("机器人退潮预警", page)


if __name__ == "__main__":
    unittest.main()
