# AGENTS.md

## 交付前：loop review-fix

完成代码、模板或页面修改后，必须按 `loop-review-fix`（基础：`simplify-code`）执行「审查 → 修复 → 验证 → 再审查」：每轮完整检查过度防御、过度设计、过度 fallback、理论问题复杂化、dead code、复用与现有基建，并运行相关验证；至少完成 3 轮真实审查，最后一轮必须无问题且不修改代码才能结束，前两轮无问题也不能替代第 3 轮；任何修复后必须进入下一轮重新完整审查。

## 日复盘：默认交付固定版式 HTML

由当前 Agent 使用项目的 Python 环境获取行情、撰写并归档报告。无需启动 `omg chat` 或配置 `OMG_LLM_*`。

当用户说「今日复盘 / 帮我复盘 / 复盘一下 / 今天怎么看 / 做个日复盘 / 做个复盘」时，先阅读 [日复盘规则](stocks/ai/bundled_skills/omg-daily-review/SKILL.md)，再从项目根目录执行以下步骤。

1. 已有本轮行情时直接复用。否则先创建 `output/` 目录（如尚不存在），再执行一次 `python -m stocks.ai.daily_review > output/review_data.json` 批量获取 10 项行情。
2. 按主线和候选补查龙头、问财和最新消息。在 Python 中用 `from stocks.ai import tools` 导入项目工具，再用 `tools.call(name, args)` 调用。`leaders`、`wencai`、`web_search` 的参数字典分别用 `theme`、`question`、`query` 指定查询内容。
3. 按日复盘规则中的 HTML 骨架将正文片段写入 `output/review_body.html`，保留全部 8 个章节的 `id`。样式参考 `stocks/templates/daily_review.html`，不要重复写入模板外壳。
   在涨跌榜 `rank` 内用当日 `mood.data[-1].limit_up_review` 的代表股写涨停复盘，比较同题材的首板、二板和高位股，给出值得跟踪的理由和撤销条件。渲染器追加梯队统计与个股卡片，正文不重复列数。
4. 使用日复盘规则里的金额字段，让渲染器按同日原始金额换算。保留本轮问财、龙头的完整 `tools.call` 结果，按查询名合并到 `output/review_extra.json`。有补查时给下方命令追加 `--supplement output/review_extra.json`。

   ```sh
   python scripts/render_daily_review.py output/review_body.html \
     --mode body --evidence output/review_data.json --archive
   ```

5. 渲染器将 **HTML 文件** 归档到桌面 `<运行日 YYYY_MM_DD>_复盘/<数据日 YYYY_MM_DD>_复盘.html`。成功后只回复脚本返回的路径和 1～3 句结论摘要。
6. 正文精简：不写解释性/元信息文字（规则标签、口径、数据缺口说明、重复来源与日期等）；必要缺口只在一处一行说明。
7. 若环境不能写文件，输出完整 HTML 正文片段并明确写「未归档」，不要贴 Markdown 全文。

`.cursor/` 不是本项目日复盘流程的依赖；不要只把规则写在那里。
