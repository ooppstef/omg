"""从当日涨停池选取代表股，给复盘正文和固定版式共用。"""

import re
from collections import Counter
from html import escape

from stocks import review_checks
from stocks.review_values import name_key
from stocks.universe import market_prefix
from stocks.util import finite_float


def _clock(raw):
    text = str(raw or "").strip()
    if (len(text) == 6 and text.isdigit() and "092500" <= text <= "150000"
            and text[2:4] < "60" and text[4:] < "60"):
        return f"{text[:2]}:{text[2:4]}:{text[4:]}"
    return None


def select(rows):
    """每档最多两只，优先展示有同行响应的股票，并对照回封与未开板的表现。"""
    from stocks.mood import _board_count
    from stocks.strength import _is_a_share, _is_new_listing, _is_st

    tiers = {1: [], 2: [], 3: []}
    industries = Counter()
    for row in rows:
        code = str(row["代码"]).strip()
        boards = _board_count(row, "连板数")
        if not boards or len(code) != 6 or not code.isdigit() or not _is_a_share(code):
            continue
        raw_name = row.get("名称")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name or _is_st(name) or _is_new_listing(name):
            continue
        raw_industry = row.get("所属行业")
        industry = raw_industry.strip() if isinstance(raw_industry, str) else ""
        if industry and industry != "-":
            industries[industry] += 1
        opens = finite_float(row.get("炸板次数"))
        turnover = finite_float(row.get("换手率"))
        tiers[min(boards, 3)].append({
            "code": code, "name": name, "market": market_prefix(code).upper(),
            "boards": boards, "industry": industry,
            "first": _clock(row.get("首次封板时间")), "last": _clock(row.get("最后封板时间")),
            "opens": int(opens) if opens is not None and opens.is_integer() and opens >= 0 else None,
            "turnover": turnover if turnover is not None and turnover >= 0 else None,
            "amount": finite_float(row.get("成交额")),
        })

    def priority(stock):
        return (-stock["boards"], -industries[stock["industry"]], stock["last"] or "—", stock["code"])

    picks = []
    for tier in tiers.values():
        if not tier:
            continue
        tier.sort(key=priority)
        first = tier[0]
        picks.append(first)
        if len(tier) > 1:
            contrast = next((
                s for s in tier[1:] if first["opens"] is not None and s["opens"] is not None
                and (s["opens"] == 0) != (first["opens"] == 0)
            ), tier[1])
            picks.append(contrast)
    for stock in picks:
        stock["industry_count"] = industries[stock["industry"]]
    return {"counts": [len(tier) for tier in tiers.values()], "stocks": picks}


def _outlook(stock, stocks):
    boards, opens = stock["boards"], stock["opens"]
    if stock["first"] == "09:25:00" and opens == 0:
        return "竞价就封住，尚未经历开板考验。看首次开板后能否回封，若放量回落且无法收复，撤销观察。"
    if boards >= 3:
        return "先看同题材的首板、二板能否继续走强。若只剩高位股冲高，随后开板又难以回封，优先防范回落。"
    if boards == 2:
        if opens:
            return "二板靠回封守住。看早盘回踩时能否守住今日涨停价，若跌破后反弹无力，撤销观察。"
        return "看同题材首板能否接力。若该股冲高后跌破开盘价，板块也同步回落，撤销观察。"
    if opens and opens >= 2:
        return "反复开板，买卖分歧较大。看回踩后能否站回今日涨停价，若反弹无力且同行转弱，降低关注。"
    if stock["industry_count"] > 1:
        leader = next((s for s in stocks if s["industry"] == stock["industry"] and s["boards"] >= 2), None)
        if leader:
            return f'与同行的{leader["name"]}对照。若连板股保持强势，看这只首板能否跟上，若两者同步走弱，降低关注。'
        return "同业有多只涨停。看强势能否扩散到更多同行，若同板块普遍低开且修复失败，降低关注。"
    return "先核实是否有公告或业务进展支撑。看回踩后能否收复今日涨停价，若缺少跟随且持续走低，撤销观察。"


def _card(stock, reason, has_seal, outlook):
    code = stock["code"]
    boards = stock["boards"]
    tier = {1: "首板", 2: "二板"}.get(boards, f"{boards} 连板")
    industry = stock["industry"]
    count = stock["industry_count"]
    if count:
        tier += f" · {escape(industry)} {count} 只涨停"
    stats = []
    if stock["first"]:
        stats.append("首封 " + stock["first"])
    if stock["last"] and stock["last"] != stock["first"]:
        stats.append("末封 " + stock["last"])
    if stock["opens"] is not None:
        stats.append(f'开板 {stock["opens"]} 次')
    trading = []
    if stock["turnover"] is not None:
        trading.append(f'换手 {stock["turnover"]:.2f}%')
    if stock["amount"] is not None:
        trading.append(f"成交额 {{{{amount:{code}}}}}")
    if has_seal:
        trading.append(f"封单 {{{{seal_amount:{code}}}}}")
    metrics = "".join(f"<span>{escape(text)}</span>" for text in stats)
    amounts = "".join(f"<span>{text}</span>" for text in trading)
    topic = f'<p class="stock-note"><b>问财线索</b>　{escape(reason)}</p>' if reason else ""
    return (
        '<article class="card stock-card"><div class="stock-head">'
        f'<h3>{escape(stock["name"])}<span class="code">{code}</span></h3>'
        f'<span class="label">{tier}</span></div>'
        f'<div class="limit-up-path">{metrics}</div><div class="stock-meta">{amounts}</div>{topic}'
        f'<p class="stock-note"><b>次日观察</b>　{escape(outlook)}</p></article>'
    )


def _reason_key(row):
    """两列都可带市场后缀。任一列明确给出的市场都不能降级为裸码。"""
    name = row.get("股票简称")
    if not name:
        return None
    code = market = ""
    for field in ("股票代码", "code"):
        raw = str(row.get(field) or "").strip().upper()
        if not raw:
            continue
        match = re.fullmatch(r"([0-9]{6})(?:\.([A-Z]{2}))?", raw)
        if not match:
            return None
        number, suffix = match.groups("")
        if (code and code != number) or (market and suffix and market != suffix):
            return None
        code, market = number, suffix or market
    return (code, market, name_key(name)) if code else None


def render(evidence, day, *, facts=None):
    review = review_checks.limit_up_review(evidence, day)
    stocks = review.get("stocks")
    if not stocks:
        return ""
    if facts is None:
        facts = review_checks.stock_facts(evidence, day)
    seals = evidence["mood"]["data"][-1].get("seal_amounts", {})
    rows = (evidence.get("wencai") or {}).get("data") or {}
    field = f'涨停原因类别[{day.replace("-", "")}]'
    reasons = {}
    for row in rows.get("rows", []):
        reason = row.get(field)
        if reason and (key := _reason_key(row)):
            reasons[key] = str(reason)
    cards = []
    for stock in stocks:
        code = stock["code"]
        name = name_key(stock["name"])
        reason = reasons.get((code, stock["market"], name)) or reasons.get((code, "", name))
        fact = facts[code]
        # 池内封单有冲突时保留「—」。池内缺失时只展示校验通过的补查金额。
        has_seal = code in seals or ("seal_amount" in fact and not fact.get("seal_error"))
        cards.append(_card(stock, reason, has_seal, _outlook(stock, stocks)))
    counts = "".join(
        f'<span>{tier} <b>{n}</b> 只</span>'
        for tier, n in zip(("首板", "二板", "三板及以上"), review["counts"])
    )
    return (
        '<div id="limit-up"><div class="limit-up-head"><h3>涨停股复盘</h3>'
        f'<div class="limit-up-counts"><span>沪深非 ST、非新股样本</span>{counts}</div></div>'
        f'<div class="stock-grid">{"".join(cards)}</div></div>'
    )
