"""洞察 HTML 片段展示高位股风险和题材整体涨跌。"""

from __future__ import annotations

import html
from collections import defaultdict

from stocks.insight import config, predict, store


def _fmt_pct(value, *, signed: bool = False) -> str:
    if value is None:
        return "—"
    number = float(value) * 100.0
    return f"{number:+.0f}%" if signed else f"{number:.0f}%"


def _risk_card(stocks, themes, states, daily):
    lines = []
    for stock in stocks:
        theme_id = stock["theme_id"]
        state = config.STATE_LABELS[states[theme_id]["state"]]
        sample = stock["sample"] or 0
        days = stock["days"] or 0
        risk = "同状态暂无到期样本"
        if sample:
            label = "模型预测" if days >= config.MIN_STATE_DAYS else "历史发生频率"
            risk = f"{label} {_fmt_pct(stock['loss_rate'])}（同状态 {sample} 股次 / {days} 日）"
        name = html.escape(stock["name"])
        theme = html.escape(themes[theme_id]["name"])
        source = html.escape(daily[theme_id]["pool_source"] or "日线近似")
        lines.append(
            f'<li><b>{name} {html.escape(stock["code"])} · {stock["boards"]} 板</b>'
            f'{theme} · {state} · {source} · {risk}</li>'
        )
    if not lines:
        lines.append("<li>本次覆盖的题材中未识别到三板及以上个股。</li>")
    return (
        '<article class="card card-top"><h3>高位股次日风险</h3>'
        '<p>今日三板及以上，观察下一交易日收盘较今日下跌至少 5% 的风险。'
        '同一只股票按风险最高的关联题材统计一次。</p>'
        '<ul class="line-list">' + "".join(lines) + '</ul></article>'
    )


def _return_row(rows: list[dict]) -> str:
    values = {r["horizon"]: r for r in rows if r["model_version"] in (predict.HISTORY_VERSION, predict.MODEL_VERSION)}
    items = []
    for horizon in config.HORIZONS:
        row = values.get(horizon)
        text, label, detail = "—", "样本不足", ""
        if row:
            label = "上涨概率预测" if row["model_version"] == predict.MODEL_VERSION else "历史上涨频率"
            text = _fmt_pct(row["prob_up"])
            detail = html.escape(" · ".join(row["drivers"]))
        items.append(
            f'<div class="return-item"><b>{text}</b><span>{horizon}日{label}</span><span>{detail}</span></div>'
        )
    return '<div class="return-row">' + "".join(items) + "</div>"


def _metric_chips(daily: dict) -> str:
    chips = [f"成员覆盖 {_fmt_pct(daily.get('coverage'))}"]
    if daily.get("premium_count"):
        chips.append(f"昨涨停样本 {daily['premium_count']} 家")
    if daily.get("limit_up_count") is not None:
        chips.append(f"涨停 {int(daily['limit_up_count'])} 家")
    if daily.get("max_board") is not None:
        chips.append(f"最高 {int(daily['max_board'])} 板")
    if daily.get("up_ratio") is not None:
        chips.append(f"上涨占比 {_fmt_pct(daily['up_ratio'])}")
    if daily.get("amount_share_chg") is not None:
        chips.append(f"成交占比 {_fmt_pct(daily['amount_share_chg'], signed=True)}")
    if daily.get("leader_name"):
        chips.append(f"昨最高板 {daily['leader_name']}（{daily.get('leader_status') or '—'}）")
    return '<div class="stock-meta">' + "".join(
        f"<span>{html.escape(chip)}</span>" for chip in chips
    ) + "</div>"


def _theme_card(
    theme: dict,
    daily: dict,
    state: dict,
    probs: list[dict],
) -> str:
    name = html.escape(str(theme.get("name") or ""))
    state_name = state.get("state") or config.STATE_NORMAL
    state_label = config.STATE_LABELS[state_name]
    if state_name == config.STATE_NORMAL:
        badge = "badge ghost"
    elif state_name == config.STATE_RECOVER:
        badge = "badge accent"
    else:
        badge = "badge warn"
    source = theme.get("source") or "active"
    source_badge = (
        '<span class="badge ghost">自选</span>' if source in {"both", "watch"}
        else '<span class="badge ghost">离榜跟踪</span>' if source == "tracking" else ""
    )
    signals = state.get("signals") or []
    signal_html = ""
    if signals:
        items = "".join(f"<li>{html.escape(str(item))}</li>" for item in signals)
        signal_html = f'<ul class="line-list">{items}</ul>'
    return f"""<article class="card stock-card">
  <div class="stock-head"><h3>{name}</h3><div>{source_badge}<span class="{badge}">{state_label}</span></div></div>
  {_return_row(probs)}
  {_metric_chips(daily)}
  {signal_html}
</article>"""


def render_section(conn, trade_date: str, *, max_themes: int = 8) -> str:
    themes = {int(row["theme_id"]): row for row in store.load_themes(conn, trade_date)}
    daily = {int(row["theme_id"]): row for row in store.load_theme_daily(conn, trade_date)}
    states = {int(row["theme_id"]): row for row in store.load_theme_state(conn, trade_date)}
    if not daily or not states or not themes:
        return ""
    predictions = defaultdict(list)
    for row in store.load_predictions(conn, trade_date):
        predictions[int(row["theme_id"])].append(row)
    risk_card = _risk_card(store.load_high_stocks(conn, trade_date), themes, states, daily)
    order = []
    for theme_id, state in states.items():
        theme = themes[theme_id]
        priority = 0 if theme.get("source") in {"both", "watch"} else 1
        risk = config.RISK_ORDER.index(state["state"])
        order.append((risk, priority, -state["score"], theme_id))
    order.sort()
    cards = []
    for _, _, _, theme_id in order[:max_themes]:
        theme = themes[theme_id]
        cards.append(
            _theme_card(
                theme,
                daily.get(theme_id, {}),
                states[theme_id],
                predictions[theme_id],
            )
        )
    if not cards:
        return ""
    return (
        '<section class="section" id="insight">\n'
        '  <div class="section-head"><span class="section-num">09</span>'
        "<div><h2>洞察</h2></div></div>\n"
        f'  {risk_card}\n'
        '  <h3>题材整体涨跌</h3>'
        '  <p>固定当日成员，比较等权收盘收益是否为正。历史频率仅回看当前成员。'
        f'同状态至少有 {config.MIN_STATE_DAYS} 个已到期信号日才展示模型预测，预测效果需另看逐日验证。</p>'
        '  <div class="stock-grid">\n    '
        + "\n    ".join(cards)
        + "\n  </div>\n</section>"
    )
