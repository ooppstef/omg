import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import render_daily_review
from stocks import review_checks, review_html
from stocks.ai import chat as ai_chat


def minimal_body() -> str:
    sections = "".join(
        f'<section class="section" id="{section}"><h2>{section}</h2></section>'
        for section in review_html.SECTION_IDS
    )
    return (
        '<header class="wrap masthead">head</header>'
        '<nav class="toc">nav</nav>'
        '<main id="main" class="wrap">' + sections + "</main>"
        '<footer class="wrap footer">foot</footer>'
    )


class TestReviewHTML(unittest.TestCase):
    def test_workbench_link_uses_configured_local_port(self):
        with patch.dict(os.environ, OMG_THS_WEB_PORT="9123"):
            page = review_html.render_body(minimal_body(), title="测试")
        self.assertIn('href="http://127.0.0.1:9123/" target="_blank" rel="noopener noreferrer"', page)

    def test_render_removes_legacy_explanations_and_print_but_keeps_market_data(self):
        body = minimal_body().replace(
            'head</header>',
            '<div class="masthead-note"><div>行情快照</div>接口日志</div></header>',
        ).replace(
            'nav</nav>',
            '<button id="print">打印</button><button id="theme">夜间</button></nav>',
        ).replace(
            '<h2>market</h2>',
            '<h2>市场</h2><p class="muted section-sub">阅读提示</p>'
            '<div class="ticker">成交额 11,983 亿</div><p class="section-note">指标解释</p>'
            '<details><summary>领涨股</summary><b>恒锋工具</b></details>',
        )
        page = review_html.render_body(body, title="测试")
        for unwanted in ("行情快照", "接口日志", "打印", "阅读提示", "指标解释", "<footer"):
            self.assertNotIn(unwanted, page)
        for keep in ("成交额 11,983 亿", "夜间", "恒锋工具", "<summary>领涨股</summary>"):
            self.assertIn(keep, page)

    def test_partial_markdown_has_no_generated_commentary_or_links_to_empty_sections(self):
        page = review_html.render_markdown(
            "## 口径说明\n行情快照\n## 自选股\n维宏股份 +12.26%\n## 免责声明\n仅供学习",
            title="复盘", data_date="2026-12-24",
        )
        self.assertIn('href="#watch"', page)
        self.assertIn("维宏股份 +12.26%", page)
        self.assertNotIn("行情快照", page)
        self.assertIn('<section id="market" hidden>', page)
        self.assertNotIn('href="#market"', page)
        for text in ("该维度未返回", "HTML 自动生成", "完整逐票明细", "规则标签", "仅供学习", "打印", "<footer"):
            self.assertNotIn(text, page)

    def test_render_body_injects_shell_and_title(self):
        html = review_html.render_body(minimal_body(), title="测试复盘")
        self.assertIn("<title>测试复盘</title>", html)
        self.assertIn('id="conclusion"', html)
        self.assertNotIn("{{TITLE}}", html)
        self.assertNotIn("{{BODY}}", html)
        self.assertEqual(html.count('id="to-top"'), 1)
        self.assertEqual(html.count('id="progress-bar"'), 1)

    def test_render_body_rejects_missing_section(self):
        body = minimal_body().replace('id="rank"', 'id="not-rank"')
        with self.assertRaises(review_html.ReviewHTMLError):
            review_html.validate_body(body)

    def test_render_body_rejects_duplicate_section(self):
        body = minimal_body().replace(
            '<footer class="wrap footer">foot</footer>',
            '<section class="section" id="market"></section>'
            '<footer class="wrap footer">foot</footer>',
        )
        with self.assertRaises(review_html.ReviewHTMLError):
            review_html.validate_body(body)

    def test_render_body_rejects_script(self):
        body = minimal_body().replace(
            '<footer class="wrap footer">foot</footer>',
            '<footer class="wrap footer">foot</footer><script>alert(1)</script>',
        )
        with self.assertRaises(review_html.ReviewHTMLError):
            review_html.validate_body(body)

    def test_render_body_rejects_fixed_chrome(self):
        body = minimal_body().replace(
            '<header class="wrap masthead">head</header>',
            '<a class="skip" href="#main">skip</a>'
            '<header class="wrap masthead">head</header>',
        )
        with self.assertRaises(review_html.ReviewHTMLError):
            review_html.validate_body(body)

    def test_markdown_fallback_has_all_sections(self):
        md = """## 结论
- **结构**：主题抱团。

## 依据
量能缺口。

## 涨跌榜
机器人。

## 近期强势
电机Ⅱ +6.90%。

## 自选操作建议
不宜低吸。

## 底部启动
只跟踪。

## 推荐关注
观察。

## 风险
炸板率 41%。

## 操作建议
宜等。

## 关注建议
涨停数 >60。
"""
        html = review_html.render_markdown(
            md, title="Markdown 复盘", data_date="2026-10-27"
        )
        for section in review_html.SECTION_IDS:
            self.assertIn(f'id="{section}"', html)
        self.assertIn("主题抱团", html)
        self.assertIn("<strong>", html)

    def test_archive_uses_run_date_folder_and_data_date_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "review.html"
            source.write_text("x", encoding="utf-8")
            dest = review_html.archive(
                source,
                "2026-10-27",
                run_date="2026-10-28",
                desktop=root,
            )
            self.assertEqual(
                dest,
                root / "2026_10_28_复盘" / "2026_10_27_复盘.html",
            )
            self.assertTrue(dest.is_file())

    def test_deliver_writes_work_copy_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output" / "review.html"
            dest = review_html.deliver(
                "## 结论\n- 测试。\n",
                title="交付测试",
                data_date="2026-10-27",
                output=output,
                desktop=root / "Desktop",
                run_date="2026-10-27",
            )
            self.assertTrue(output.is_file())
            self.assertTrue(dest.is_file())
            self.assertEqual(
                dest,
                root / "Desktop" / "2026_10_27_复盘" / "2026_10_27_复盘.html",
            )

    def test_should_deliver(self):
        self.assertFalse(review_html.should_deliver("ok"))
        self.assertTrue(
            review_html.should_deliver("## 结论\n" + "很长的复盘内容。" * 40)
        )
        with patch.dict(os.environ, {"OMG_CHAT_HTML": "0"}):
            self.assertFalse(
                review_html.should_deliver("## 结论\n" + "很长的复盘内容。" * 40)
            )

    def test_index_and_bank_remain_distinct_through_validation_and_chart_collection(self):
        day = "2026-12-25"
        bank = {"code": "000001", "market": "SZ", "name": "平安银行", "as_of": day, "change_percent": 2}
        evidence = {"list": {"data": {"as_of": day, "watchlist": [bank]}}}
        body = minimal_body().replace("<h2>market</h2>", (
            "<p>上证指数 000001.SH 今日 +1.00%，平安银行 000001.SZ 今日 +2.00%。</p>"
            "<p>000001.ZS</p>"
        ))
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("stocks.db.base_names", return_value={}),
            patch("stocks.review_charts.fetch_intraday", return_value=None),
            patch("stocks.review_charts.fetch_daily", return_value={"bars": [{"date": day, "close": 10}]}),
        ):
            path = review_html.deliver(body, title="复盘", data_date=day, output=Path(tmp) / "report.html",
                                       archive_file=False, evidence=evidence)
            page = path.read_text(encoding="utf-8")
        self.assertIn(">000001.SH</button> 今日 +1.00%", page)
        self.assertIn('title="查看 上证指数 分时 / 日 K">000001.ZS</button>', page)
        self.assertIn(">000001.SZ</button> 今日 +2.00%", page)
        charts = json.loads(re.search(r'<script id="stock-chart-data" type="application/json">(.*?)</script>', page)[1])
        self.assertEqual({(v["code"], v["symbol"], v["name"]) for v in charts.values()}, {
            ("000001", "000001.SH", "上证指数"), ("000001", "000001.SZ", "平安银行"),
        })

    def test_render_cli_reads_daily_market_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = root / "review.md"
            body.write_text("## 近期强势\n- 688489 三未信安 3 日偏离 +28.1pp", encoding="utf-8")
            market = root / "market.json"
            market.write_text(json.dumps({"strength": {"ok": True, "data": {
                "quote_trade_date": "2026-12-22",
                "stocks": [{"code": "688489", "name": "三未信安", "market": "SH",
                            "trade_date": "2026-12-22", "excess3": 20.52}],
            }}}), encoding="utf-8")
            output = root / "review.html"
            result = subprocess.run([
                sys.executable, "scripts/render_daily_review.py", str(body),
                "--evidence", str(market), "--output", str(output), "--no-archive",
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("数据日 2026-12-22", rendered)
            self.assertIn("数据缺口（688489", result.stderr)
            self.assertNotIn("数据缺口", rendered)
            self.assertNotIn("28.1pp", rendered)

    def test_render_cli_writes_work_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = root / "body.html"
            body.write_text(minimal_body(), encoding="utf-8")
            output = root / "review.html"
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/render_daily_review.py",
                    str(body),
                    "--title",
                    "CLI 测试",
                    "--date",
                    "2026-10-27",
                    "--output",
                    str(output),
                    "--no-archive",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(output.is_file())
            self.assertIn('id="conclusion"', output.read_text(encoding="utf-8"))

    @patch("stocks.db.base_names", return_value={})
    @patch("stocks.review_charts.collect_charts", return_value={})
    def test_cli_merges_supplements_and_checks_both_html_and_markdown(self, collect, _names):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "out.html"
            first = root / "market.json"
            first.write_text(json.dumps({"mood": {"data": [{"trade_date": "2026-12-24"}]}}))
            args = ["-", "--evidence", str(first), "--no-archive", "--output", str(output)]
            for code, value in (("000700", "6.86581467E7"), ("600579", "3486717.0")):
                extra = root / f"{code}.json"
                data = {"ok": True, "data": {"rows": [{"code": code, "涨停封单额[20261224]": value}]}}
                extra.write_text(json.dumps({"wencai_zt": data} if code == "000700" else data))
                args.extend(["--supplement", str(extra)])
            for content in (
                "## 自选\n- 000700 封单 6.87 亿\n- 600579 封单 {{seal_amount:600579}}",
                minimal_body().replace("<h2>watch</h2>", "<p>000700 封单 6.87 亿</p><p>600579 封单 {{seal_amount:600579}}</p>"),
            ):
                collect.reset_mock()
                with patch("sys.stdin", io.StringIO(content)), redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(render_daily_review.main(args), 0)
                self.assertEqual(stdout.getvalue().strip(), str(output))
                collect.assert_called_once()
                self.assertEqual(set(collect.call_args.args[0]), {"000700", "600579"})
                page = output.read_text(encoding="utf-8")
                self.assertIn("6,866 万元", page)
                self.assertIn("349 万元", page)
                self.assertNotIn("6.87 亿", page)


class TestChatHTMLReview(unittest.TestCase):
    def test_bootstrap_adds_html_system_for_daily_review(self):
        with patch(
            "stocks.ai.chat.llm_client", return_value=(MagicMock(), "demo")
        ):
            _, _, messages, research = ai_chat._bootstrap(
                False,
                skill={"name": "omg-daily-review", "body": "x"},
            )
        self.assertTrue(research)
        self.assertTrue(
            any(
                message.get("content") == ai_chat.SYSTEM_HTML_REVIEW
                for message in messages
                if message.get("role") == "system"
            )
        )

    def test_review_data_date_prefers_strength_quote_date(self):
        messages = [
            {"role": "user", "content": "今日复盘"},
            {"role": "tool", "tool_call_id": "daily_market", "content": json.dumps({
                "list": {"data": {"as_of": "2026-12-18"}},
                "strength": {"data": {"quote_trade_date": "2026-12-21"}},
            })},
        ]
        self.assertEqual(review_checks.data_day(ai_chat._review_evidence(messages)), "2026-12-21")

    def test_deliver_uses_only_current_turn_market_date(self):
        answer = "## 结论\n" + "内容。" * 100
        messages = [
            {"role": "user", "content": "上一份复盘"},
            {"role": "tool", "tool_call_id": "daily_market", "content": json.dumps({
                "strength": {"data": {"quote_trade_date": "2026-12-22"}}
            })},
            {"role": "user", "content": "12 月 21 日复盘"},
            {"role": "tool", "tool_call_id": "daily_market", "content": json.dumps({
                "mood": {"data": [{"trade_date": "2026-12-21", "target_trade_date": "2026-12-22"}]}
            })},
        ]
        with patch("stocks.review_html.deliver", return_value="/tmp/review.html") as deliver:
            path = ai_chat._deliver_html_review(answer, messages)
        self.assertEqual(path, "/tmp/review.html")
        self.assertEqual(deliver.call_args.kwargs["data_date"].isoformat(), "2026-12-21")

        with patch("stocks.review_html.deliver") as deliver:
            self.assertIsNone(ai_chat._deliver_html_review(answer, messages + [{"role": "user"}]))
            deliver.assert_not_called()

    def test_deliver_checks_supplemental_leaders_and_preserves_adjacent_rows(self):
        day = "2026-12-21"
        messages = [
            {"role": "user", "content": "每日复盘"},
            {"role": "tool", "tool_call_id": "daily_market", "content": json.dumps({
                "strength": {"data": {"quote_trade_date": day}}
            })},
            {"role": "assistant", "tool_calls": [{"id": "pool", "function": {"name": "leaders"}}]},
            {"role": "tool", "tool_call_id": "pool", "content": json.dumps({
                "ok": True, "data": {"leaders": [
                    {"code": "300473", "name": "德尔股份", "trade_date": day, "max_gain": 7.48},
                    {"code": "300258", "name": "精锻科技", "trade_date": day, "max_gain": 2.5},
                ]}
            })},
        ]
        body = minimal_body().replace("head</header>", "数据日 2026.12.22 星期二</header>").replace(
            "<h2>themes</h2>", "<p>精锻科技 <b>300473</b>：最高 +7.48%；精锻科技 300258：最高 +2.50%。</p>"
        )
        with tempfile.TemporaryDirectory() as tmp, patch("stocks.db.base_names", return_value={}):
            result = review_html.deliver(
                body, title="数据日 2026-12-22", data_date=day, output=Path(tmp) / "review.html",
                desktop=tmp, run_date="2026-12-22", evidence=ai_chat._review_evidence(messages), charts=False,
            )
            rendered = result.read_text(encoding="utf-8")
            self.assertEqual(result.name, "2026_12_21_复盘.html")
            self.assertIn("数据日 2026-12-21 星期一", rendered)
            self.assertNotIn("数据日 2026-12-22", rendered)
            self.assertNotIn("精锻科技 <b>300473", rendered)
            self.assertNotIn("数据缺口", rendered)
            text = re.sub(r"<[^>]+>", "", rendered)
            self.assertIn("—；精锻科技", text)
            self.assertIn("精锻科技 300258：最高 +2.50%", text)

    @patch("stocks.ai.chat._deliver_html_review", return_value="/tmp/review.html")
    @patch("stocks.ai.chat.ask_once", return_value="## 结论\n" + "内容。" * 100)
    @patch("stocks.ai.chat.llm_client", return_value=(MagicMock(), "demo"))
    def test_run_once_returns_html_path_for_daily_review(
        self, _client, _ask, _deliver
    ):
        result = ai_chat.run_once("今日复盘", skill="omg-daily-review")
        self.assertEqual(result, "已生成 HTML 日复盘：/tmp/review.html")
        _deliver.assert_called_once()


if __name__ == "__main__":
    unittest.main()
