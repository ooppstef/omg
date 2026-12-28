"""日复盘数值。金额在取证和校验时始终用元，只在交付时按显示精度换算。"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from unicodedata import normalize

from stocks.util import finite_float

_WAN = 10_000
_YI = 100_000_000
_SCALE = {"元": 1, "万": _WAN, "亿": _YI, "万亿": _WAN * _YI}


def name_key(value) -> str:
    return re.sub(r"\s+", "", normalize("NFKC", str(value)))


def _number(value):
    if finite_float(value) is None:
        return None
    return Decimal(str(value))


def _money(yuan):
    if abs(yuan) >= _YI:
        scale, unit, digits = _YI, "亿元", 2
    elif abs(yuan) >= _WAN:
        scale, unit, digits = _WAN, "万元", 0 if abs(yuan) >= 100 * _WAN else 2
    else:
        scale, unit, digits = 1, "元", 2
    scaled = (yuan / scale).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return f"{scaled:,} {unit}"


def add_quote(fact, row, day):
    tech = row.get("tech") or {}
    if tech.get("as_of") != day:
        tech = {}
    fields = ("amount", "main_inflow", "main_inflow_pct", "rel_vol", "rv20")
    values = {key: _number(row.get(key, tech.get(key))) for key in fields}
    for field, value in values.items():
        if value is not None and (value >= 0 or field.startswith("main_inflow")):
            fact.setdefault(field, value)
    # 东财 f184 已是百分数，保留两位小数。只比较同一条记录中的三个原始字段。
    amount, flow, pct = values["amount"], values["main_inflow"], values["main_inflow_pct"]
    if row.get("amount") is not None and amount and amount > 0 and flow is not None and pct is not None:
        if abs(flow * 100 / amount - pct) > Decimal("0.005"):
            fact["flow_error"] = "主力净流入、成交额与占比不一致"


def add_seals(facts, mood, rows, day):
    """问财封单量是股，东财封板资金为整元。不同交易日不互相补数。"""
    for session in mood:
        if session.get("trade_date") != day:
            continue
        for code, raw in session.get("seal_amounts", {}).items():
            amount = _number(raw)
            if amount is not None and amount >= 0:
                facts.setdefault(code, {})["seal_amount"] = amount

    suffix = "[" + day.replace("-", "") + "]"
    for row in rows:
        raw = row.get("涨停封单额" + suffix, row.get("涨停封单金额" + suffix))
        if raw is None:
            continue
        symbol, _, market = str(row.get("股票代码") or "").partition(".")
        code = str(row.get("code") or symbol)
        if not re.fullmatch(r"\d{6}", code):
            continue
        fact = facts.setdefault(code, {})
        name = row.get("股票简称")
        amount = _number(raw)
        previous = fact.get("seal_amount")
        shares = _number(row.get("涨停封单量" + suffix))
        price = _number(row.get("收盘价" + suffix, row.get("最新价", fact.get("price"))))
        if ((symbol and symbol != code) or (market and market != fact.get("market", market))
                or (name and name_key(name) != name_key(fact.get("name", name)))):
            fact["seal_error"] = "封单证券身份不一致"
        elif amount is None or amount < 0:
            fact["seal_error"] = "封单金额无效"
        elif shares is not None and price is not None and abs(shares * price - amount) > 1:
            fact["seal_error"] = "封单金额与封单股数乘股价不符"
        elif previous is not None and abs(previous - amount) > 1:
            fact["seal_error"] = "同日封单金额不一致"
        else:
            fact["seal_amount"] = amount
            if name:
                fact.setdefault("name", name)


STOCK_FIELD = re.compile(
    r"\{\{(seal_amount|amount|main_inflow):([^{}]*)\}\}(?:\s*(?:[亿万]元?|元)(?![\u4e00-\u9fff]))?"
)
INLINE_TAG = r"</?(?:span|b|strong|a|em)\b[^>]*>"
_INLINE = rf"(?:\s|{INLINE_TAG})*"
QUANTITY_UNIT = r"(?:[亿万]?[元股手]|[亿万]|%)(?=以[上下]|[^\u4e00-\u9fff]|$)"
_VALUE = r"(?P<number>[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
_MONEY = _VALUE + r"(?P<unit>万亿|亿|万|元)元?(?!\s*[股手])"
_MARKET = re.compile(r"沪深两市全天成交额" + _INLINE + _MONEY)
_CHANGE = re.compile(
    r"(?P<prefix>沪深两市全天成交额(?:[^<]|</?(?:a|strong|span|em|small)\b[^>]*>)*?较上一交易日)"
    r"(?P<direction>少|多)\s*" + _MONEY
)
_STOCK = re.compile(
    r"(?P<label>(?:涨停)?封单(?:金额|额)?|封板资金|主力净流[入出](?:占成交额|占比)?|"
    r"(?<!占)成交额|全天成交|主力(?=\s*[+−-])|相对前?\s*(?:5|20)\s*日均量)"
    r"(?:为|约为|约|仅|[：:])?" + _INLINE + _VALUE + r"(?P<unit>万亿|亿|万|元|%|×|倍)元?(?!\s*[股手])"
)
_RANK = re.compile(r'<span\b[^>]*\brank-(?P<label>amt|pct)\b[^>]*>\s*' + _VALUE + r"(?P<unit>万亿|亿|万|元|%)元?")
_UNRELATED = re.compile(
    r"(?:昨日|昨天|上日|前日|上一交易日|明日|明天|若|盘中|早盘|午间|开盘|峰值|最高|行业|板块|两市|市场|合计|"
    r"累计|平均|上周|\d+\s*[日天])"
    r"\s*(?:收盘|全天)?\s*$"
)


def _matches(match, expected):
    raw = Decimal(match["number"].replace(",", "").replace("−", "-"))
    scale = _SCALE.get(match["unit"], 1)
    half = Decimal("0.5").scaleb(raw.as_tuple().exponent)
    return bool(raw) == bool(expected) and abs(raw - expected / scale) <= half


def _replace_value(match, replacement):
    return match[0][:match.start("number") - match.start()] + replacement


def _error(fact, key):
    if key == "seal_amount":
        return fact.get("seal_error") or (None if key in fact else "缺少同日封单金额")
    if key in ("amount", "main_inflow", "main_inflow_pct"):
        return fact.get("flow_error")


def render_fields(rendered, facts, gap, *, owner=None):
    def field(match):
        key, symbols = match.groups()
        if not re.fullmatch(r"\d{6}(?:,\d{6})*", symbols):
            return gap("金额", "证券代码格式有误")
        codes = symbols.split(",")
        if len(codes) > 1 and (key != "amount" or len(set(codes)) != len(codes)):
            return gap(symbols, "成交额合计须使用不同的证券代码")
        if owner and len(codes) == 1 and symbols != owner:
            return gap(symbols, "金额字段与所在证券代码不符")
        value = Decimal(0)
        for code in codes:
            fact = facts.get(code, {})
            if fact.get("conflict"):
                return gap(code, "同日工具的证券身份不一致")
            error = _error(fact, key)
            if error or key not in fact:
                return gap(code, error or "缺少同日金额")
            value += fact[key]
        if key == "main_inflow":
            return ("主力净流出 " if value < 0 else "主力净流入 ") + _money(abs(value))
        return _money(value)

    return STOCK_FIELD.sub(field, rendered)


def render_market(rendered, listing, day, gap):
    close = listing.get("sh_sz_close") or {}
    value = _number(close.get("amount"))
    token = "{{sh_sz_amount}}"
    if close.get("trade_date") != day or value is None or value <= 0:
        return rendered.replace(token, gap("沪深两市", "缺少同日全天成交额")) if token in rendered else rendered
    rendered = rendered.replace(token, _money(value))
    rendered = _MARKET.sub(lambda m: m[0] if _matches(m, value) else _replace_value(m, _money(value)), rendered)
    change = _number(close.get("change_yi"))
    if change is not None:
        direction = "少" if change < 0 else "多"

        def comparison(match):
            if match["direction"] == direction and _matches(match, abs(change) * _YI):
                return match[0]
            return match["prefix"] + direction + " " + _money(abs(change) * _YI)

        rendered = _CHANGE.sub(comparison, rendered)
    return rendered


def check_literals(fragment, code, fact, gap, *, rank=False):
    """兼容旧稿，按原显示精度核对明确标注的数值，不重写同段分析、营收与订单金额。"""
    def correct(match):
        if _UNRELATED.search(fragment[:match.start()]):
            return match[0]
        label = match["label"]
        unit = match["unit"]
        if label == "pct":
            key = "change_pct"
        elif label.startswith("相对"):
            key = "rv20" if "20" in label else "rel_vol"
            if unit not in ("×", "倍"):
                return match[0]
        elif "占" in label:
            key = "main_inflow_pct"
            if unit != "%":
                return match[0]
        elif unit not in _SCALE:
            return match[0]
        elif label.startswith("主力"):
            key = "main_inflow"
        elif label in ("成交额", "全天成交", "amt"):
            key = "amount"
        else:
            key = "seal_amount"

        value = _number(fact.get(key))
        if error := _error(fact, key):
            return _replace_value(match, gap(code, error))
        if value is None:
            return match[0]
        if "流出" in label:
            value = -value
        if _matches(match, value):
            return match[0]
        if key == "change_pct":
            return _replace_value(match, f"{value:+.2f}%".replace("-", "−"))
        if label == "主力":
            return _replace_value(match, ("+" if value >= 0 else "−") + _money(abs(value)))
        if key.startswith("main_inflow") and value < 0:
            direction = "流出" if "流入" in label else "流入"
            prefix = _replace_value(match, "").replace(label[:5], "主力净" + direction, 1)
            return prefix + (_money(-value) if key == "main_inflow" else f"{-value:.2f}%")
        replacement = _money(value) if unit in _SCALE else f"{value:.2f}{unit}"
        return _replace_value(match, replacement)

    return (_RANK if rank else _STOCK).sub(correct, fragment)
