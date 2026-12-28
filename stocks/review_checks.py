"""在复盘交付前核对明确标注的股票身份、报价与规则结果。"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from datetime import date

from stocks import db, review_values
from stocks.review_values import name_key
from stocks.util import finite_float

# 保留上证指数的市场后缀，避免按平安银行的同日行情核对。
SH_INDEX = "000001.SH"
SH_INDEX_SYMBOLS = (SH_INDEX, "000001.ZS")
_INDEX = "|".join(map(re.escape, SH_INDEX_SYMBOLS))
_CODE = re.compile(rf"(?<!\d)(?<!\d\.)({_INDEX}|\d{{6}})(?!\d|(?:\.\d+)?\s*{review_values.QUANTITY_UNIT})")
_SEAL_NAME = re.compile(r"([\u4e00-\u9fffA-Za-zＡ-Ｚ*]{2,12}?)\s*(?:收盘|涨停)?(?:封单|封板资金)")
_AFTER = re.compile(r"\s*[（(\-—:：]?\s*([\u4e00-\u9fffA-Za-zＡ-Ｚ*]{2,12})")
_BEFORE = re.compile(r"([\u4e00-\u9fffA-Za-zＡ-Ｚ*]{2,12})\s*[（(]?\s*$")
_DATA_DAY = re.compile(
    r"(?<![\u4e00-\u9fff])(?:行情)?数据日(?:为)?[：:\s]*(\d{4})\s*[-._年]\s*(\d{1,2})"
    r"\s*[-._月]\s*(\d{1,2})(?:\s*日)?(\s*星期[一二三四五六日])?"
)
_REPORT_PART = re.compile(r"<(title|header|h1|footer)\b[^>]*>.*?</\1>", re.I | re.S)
_BLOCK = re.compile(
    r"<(?P<tag>article(?=[^>]*\b(?:stock|watch|bottom|rec)-card\b)|div(?=[^>]*\brank-name\b)|p|li|tr|h3)\b[^>]*>"
    r"(?P<body>.*?)</(?P=tag)>"
    r"(?P<rank>\s*<span\b[^>]*\brank-pct\b[^>]*>[^<]*</span>\s*"
    r"<span\b[^>]*\brank-amt\b[^>]*>[^<]*</span>)?", re.S | re.I,
)
_PARAGRAPH = re.compile(r"<p\b[^>]*>(?P<body>.*?)</p>", re.S | re.I)
_CARD_NAME = re.compile(r"<h3\b[^>]*>([^<]+?)(?:</h3>)?\s*<span\b[^>]*>\s*\d{6}\b", re.I)
_LEADER_NAME = re.compile(r"(?:^|\u3000)\s*(\S+)\s+\d{6}\s*[：:]\s*最高")
_NUMBER = r"\s*[：:]?\s*([+−-]?\d+(?:\.\d+)?)\s*"
_REFERENCE = re.compile(r"\s*[（(]\s*相对\s*(上证综指|深证成指|创业板综|科创50|沪深300)")
_DEV3 = re.compile(r"(?<!\d)(?:3|三)\s*日\s*偏离" + _NUMBER + r"pp", re.I)
_FIELDS = (
    ("dev3", "3日偏离", _DEV3),
    ("dev10", "10日偏离", re.compile(r"(?<!\d)(?:10|十)\s*日\s*偏离" + _NUMBER + r"pp", re.I)),
    ("excess3", "3日超额", re.compile(r"(?<!\d)(?:3|三)\s*日\s*超额" + _NUMBER + r"pp", re.I)),
    ("excess10", "10日超额", re.compile(r"(?<!\d)(?:10|十)\s*日\s*超额" + _NUMBER + r"pp", re.I)),
    ("max_gain", "最高涨幅", re.compile(r"最高(?:涨幅)?" + _NUMBER + "%")),
    ("change_pct", "收盘涨幅", re.compile(r"(?:收盘涨幅|今日涨幅|今日)" + _NUMBER + "%")),
    # 启动卡的「收盘 88%」表示日内位置，财报的「营收 +10%」也不是股价涨幅。
    ("change_pct", "收盘涨幅", re.compile(r"(?<![\u4e00-\u9fff])收(?:盘)?\s*([+−-]\d+(?:\.\d+)?)\s*%")),
    ("change_pct", "当日涨幅", re.compile(r"(?<!\d)\d{6}\s*([+−-]\d+(?:\.\d+)?)\s*%\s*\|")),
    ("change_pct", "当日涨幅", re.compile(_NUMBER + r"%\s*今日\s*\|")),
    ("price", "收盘价", re.compile(_NUMBER + r"元\s*[+−-]?\d+(?:\.\d+)?%")),
    ("change_pct", "当日涨幅", re.compile(r"元" + _NUMBER + "%")),
    ("fade_pp", "回落", re.compile(r"回落" + _NUMBER + "pp", re.I)),
)
_STANCE = re.compile(r"(?:stance|观察倾向|观察口径|规则倾向|操作口径)\s*[为是:：]?\s*[「“]?(观察|谨慎|回避|待核实)", re.I)
_SPACE = re.compile(r"空间(?:仍|为)?(充足|偏紧|受限)")
_CLAUSE = r"[^，,。；;！？!?\n|]*"
_CONDITION = re.compile(
    rf"(?:如果|若(?!干)|假如|一旦|否则[，,]?){_CLAUSE}(?:[，,]\s*(?:则|那么|就){_CLAUSE})?"
)


def declared_day(text: str) -> str | None:
    # 复盘页的正文可能还列出了单独的问财数据日，不能拿它作为归档日。
    labels = " ".join(part[0] for part in _REPORT_PART.finditer(text))
    match = _DATA_DAY.search(labels or text)
    return date(*map(int, match.groups()[:3])).isoformat() if match else None


def _data(evidence, name):
    return (evidence.get(name) or {}).get("data") or {}


def add_supplement(evidence, result):
    """合并本轮问财分页和多个龙头池，失败查询不能清掉已取得的证据。"""
    if not isinstance(result, dict) or not result.get("ok"):
        return
    data = result.get("data")
    if not isinstance(data, dict):
        return
    for tool, field in (("leaders", "leaders"), ("wencai", "rows")):
        if isinstance(data.get(field), list):
            previous = _data(evidence, tool).get(field, [])
            evidence[tool] = {"ok": True, "data": {field: previous + data[field]}}


def data_day(evidence: dict) -> str | None:
    """只读各行情工具的主日期，忽略请求时点、日线历史和新闻日期。"""
    mood = _data(evidence, "mood")
    return (
        _data(evidence, "strength").get("quote_trade_date")
        or _data(evidence, "list").get("as_of")
        or (mood[-1].get("trade_date") if mood else None)
        or _data(evidence, "style").get("as_of")
    )


def limit_up_review(evidence, day):
    mood = _data(evidence, "mood")
    if mood and mood[-1].get("trade_date") == day:
        return mood[-1].get("limit_up_review") or {}
    return {}


def _add_returns(fact, row, market, day):
    space = row.get("space") or {}
    reference = space.get("benchmark")
    for horizon in (3, 10):
        excess, dev = f"excess{horizon}", f"dev{horizon}"
        if excess in row:
            fact[excess] = row[excess]
        if dev in space:
            fact[dev] = space[dev]  # 显式缺测不能借用其他基准。
        elif reference in (None, "沪深300", "沪深300（近似）"):
            if excess in row:
                fact[dev] = row[excess]
        elif reference == "基准缺口":
            fact[dev] = None
        elif "benchmark" in market:
            # 过渡版只存了板块基准名，同日快照仍能按原指数还原偏离。
            from stocks.strength import _space_benchmark

            key, name = _space_benchmark(row["code"])
            change = finite_float(row.get(f"ret{horizon}"))
            base = finite_float((market["benchmark"] or {}).get(f"ret{horizon}_{key}"))
            aligned = market.get("benchmark_as_of") == day and reference == name
            fact[dev] = round(change - base, 2) if aligned and change is not None and base is not None else None


def stock_facts(evidence, day):
    strength = _data(evidence, "strength")
    market = strength.get("market") or {}
    rank = _data(evidence, "rank")
    facts = {}
    for row in (
        *strength.get("stocks", []), *strength.get("bottom", []),
        *(leader for theme in strength.get("themes", []) for leader in theme["leaders"]),
        *_data(evidence, "leaders").get("leaders", []),
        *_data(evidence, "watch_advice").get("items", []),
        *_data(evidence, "list").get("watchlist", []),
        *rank.get("gainers", []), *rank.get("losers", []),
        *({**stock, "trade_date": day} for stock in limit_up_review(evidence, day).get("stocks", [])),
    ):
        code = row["code"]
        row_day = row.get("trade_date") or row.get("quote_as_of") or row.get("as_of")
        if not row_day or row_day[:10] != day:
            continue
        fact = facts.setdefault(code, {})
        _add_returns(fact, row, market, day)
        for key in ("name", "market", "price", "space", "stance", "max_gain", "fade_pp"):
            value = row.get(key)
            if value is None or (key == "name" and value in ("", code)):
                continue
            if key in ("name", "market") and key in fact and name_key(fact[key]) != name_key(value):
                fact["conflict"] = True
                break
            fact[key] = value
        change = row.get("close_gain", row.get("change_pct", row.get("change_percent")))
        if change is not None:
            fact.setdefault("change_pct", change)
        review_values.add_quote(fact, row, day)
    review_values.add_seals(facts, _data(evidence, "mood"), _data(evidence, "wencai").get("rows", []), day)
    return facts


def _load_catalog(facts=None):
    names = db.base_names()
    names.update({code: row["name"] for code, row in (facts or {}).items() if row.get("name")})
    codes = {}
    for code, name in names.items():
        codes.setdefault(name, set()).add(code)
    return names, codes


def _visible(fragment):
    fragment = review_values.STOCK_FIELD.sub("", fragment)
    # 卡片右侧的行业标签可能以另一个证券简称开头，如「机器人执行器」。
    fragment = re.sub(r"""<span\b[^>]*\bclass=["'][^"']*\bbadge\b[^"']*["'][^>]*>""", " | ", fragment, flags=re.I)
    # 固定卡片里百分比在标签前面，隔开相邻的「今日」「5 日」等指标。
    return html.unescape(re.sub(r"<[^>]*>", " ", fragment.replace("</div>", " | ")))


def find_identity_conflicts(text: str, catalog=None) -> list[dict]:
    """只认代码紧邻的已知简称，不把比较句中的其他股票当成该代码的简称。"""
    names, codes = catalog if catalog is not None else _load_catalog()
    text = _visible(text)
    conflicts = []
    for match in _CODE.finditer(text):
        code = match[1]
        if code not in names:
            continue
        after = _AFTER.match(text, match.end())
        before = _BEFORE.search(text, max(0, match.start() - 20), match.start())
        for token, direction in ((after, 1), (before, -1)):
            if not token:
                continue
            word = token[1]
            for size in range(len(word), 1, -1):
                name = word[:size] if direction == 1 else word[-size:]
                if name in codes:
                    if code not in codes[name]:
                        conflicts.append({"code": code, "expected": names[code], "mentioned": name})
                    break
    return conflicts


def _fact_gap(code, text, fact, fragment):
    if fact.get("conflict"):
        return "同日工具的证券身份不一致"
    # 固定卡片和龙头明细有独立的简称栏，不依赖本地表能否反查到写错的名字。
    name = _CARD_NAME.search(fragment) or _LEADER_NAME.search(text)
    if name and fact.get("name"):
        expected = name_key(fact["name"])
        mentioned = name_key(html.unescape(name[1]))
        if not mentioned.endswith(expected):
            return "简称与代码不符"
    market = re.search(rf"{code}\.(SH|SZ|BJ)\b", text, re.I)
    if market and fact.get("market") and market[1].upper() != fact["market"]:
        return "证券市场与代码不符"
    space = fact.get("space") or {}
    # 先去掉「若羽臣」等简称，再排除条件分句，保留同段中其余事实。
    stock_name = fact.get("name")
    statements = _CONDITION.sub(" ", text.replace(stock_name, " ") if stock_name else text)
    for key, label, pattern in _FIELDS:
        if key not in fact:
            continue
        value = fact[key]
        relative = key.startswith(("dev", "excess"))
        for match in pattern.finditer(statements if relative else text):
            if value is None:
                return f"{label}缺少同日基准或涨幅"
            raw = match[1].replace("−", "-")
            digits = len(raw.partition(".")[2])
            if abs(float(raw) - value) > 0.5 * 10 ** -digits + 1e-9:
                return f"{label}与同日行情不符"
            if relative and (ref := _REFERENCE.match(statements, match.end())):
                expected = "沪深300"
                if key.startswith("dev"):
                    expected = space.get("benchmark" + key[3:]) or space.get("benchmark") or expected
                if not expected.startswith(ref[1]):
                    return f"{label}与同日基准不符"
    for stance in _STANCE.finditer(statements):
        if fact.get("stance") and stance[1] != fact["stance"]:
            return "倾向与规则结果不符"
    for reported in _SPACE.finditer(statements):
        if space and "空间" + reported[1] != space["label"]:
            return "空间与规则结果不符"
        if not space and reported[1] == "充足" and (dev := _DEV3.search(statements)):
            from stocks.strength import SPACE_ROOMY, _space_of

            value = float(dev[1].replace("−", "-"))
            if _space_of(code, dev3=value)["label"] != SPACE_ROOMY:
                return "空间与3日偏离不符"
    return None


def checked_html(
    rendered: str, target: date, evidence: dict, *, facts: dict | None = None,
    report_gap: Callable[[str], None] | None = None,
) -> str:
    """核对卡片、表格行和段落。交付时单独输出诊断，页面只为冲突项留空。"""
    day = target.isoformat()
    if facts is None:
        facts = stock_facts(evidence, day)
    names, codes = _load_catalog(facts)

    def gap(code, reason):
        message = f"数据缺口（{code} {reason}）"
        if report_gap is None:
            return message
        report_gap(message)
        return "—"

    def check(fragment, card_code=None):
        text = _visible(fragment)
        conflicts = find_identity_conflicts(fragment, (names, codes))
        if conflicts:
            return gap(conflicts[0]["code"], "简称与代码不符")
        if declared_day(text) not in (None, day):
            return review_values.STOCK_FIELD.sub(lambda m: gap("金额", "段落与复盘交易日不同"), fragment)
        symbols = set(_CODE.findall(text))
        if not symbols and card_code:
            symbols.add(card_code)
        if not symbols:
            symbols = {code for m in _SEAL_NAME.finditer(text) for code in codes.get(m[1], ())}
        if len(symbols) == 1:
            code = symbols.pop()
            reason = _fact_gap(code, text, facts.get(code, {}), fragment)
            if reason:
                return gap(code, reason)
            if not card_code:
                # 先查旧稿。占位符可能是多股合计，不能在填好后按单只股票再次换算。
                fragment = review_values.check_literals(fragment, code, facts.get(code, {}), gap)
                return review_values.render_fields(fragment, facts, gap, owner=code)
        return fragment

    def check_block(match):
        body = match["body"]
        symbols = set(_CODE.findall(_visible(body)))
        if not symbols and "封单" not in body and "封板资金" not in body and "{{" not in body:
            return match[0]
        if match["tag"] == "article" and len(symbols) == 1:
            # 数值冲突只遮掉对应说明，保留同一张卡片内仍可信的报价和其他段落。
            code = symbols.pop()

            def note(m):
                return m[0].replace(m["body"], check(m["body"], code), 1)

            checked = check(_PARAGRAPH.sub(note, body))
        elif match["tag"] in ("p", "li") and len(symbols) > 1:
            checked = "".join(check(part) for part in re.split(r"([；。]|[,，/、](?=\s*\d{6}\b))", body))
        else:
            checked = check(body)
        if match["rank"] and len(symbols) == 1 and body == checked:
            code = symbols.pop()
            rank = review_values.check_literals(match["rank"], code, facts.get(code, {}), gap, rank=True)
            rank = review_values.render_fields(rank, facts, gap, owner=code)
            return match[0].replace(match["rank"], rank, 1)
        if body == checked:
            return match[0]
        if match["tag"] == "tr":
            checked = f"<td>{checked}</td>"
        return match[0].replace(body, checked, 1)

    def day_label(match):
        weekday = " 星期" + "一二三四五六日"[target.weekday()] if match[4] else ""
        return f"数据日 {target}{weekday}"

    rendered = _REPORT_PART.sub(lambda m: _DATA_DAY.sub(day_label, m[0]), rendered)
    rendered = _BLOCK.sub(check_block, rendered)
    rendered = review_values.render_fields(rendered, facts, gap)
    return review_values.render_market(rendered, _data(evidence, "list"), day, gap)
