"""日复盘 HTML 的个股高亮与分时 / 日 K 数据。

只服务于归档后的静态复盘页：在交付时识别正文提到的股票，把行情快照内嵌进
HTML，点击个股即可离线查看分时、日 K（MA5/10/20/60）和成交额。
"""

from __future__ import annotations

import html as html_lib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from html.parser import HTMLParser

import requests

from stocks import db, review_checks, review_values, ths_quotes
from stocks.util import finite_float

_CODE_RE = re.compile(r"(?<![\d.])(\d{6})(?:\.(SH|SZ|BJ|ZS))?(?!\d|\.\d)")
_QUANTITY_AFTER = re.compile(rf"(?:\s|&nbsp;|{review_values.INLINE_TAG})*{review_values.QUANTITY_UNIT}", re.I)
_SKIP_TAGS = {
    "script", "style", "svg", "button", "a", "textarea", "option",
    "select", "title", "head", "dialog",
}
# 这些词在复盘里通常指概念 / 工具而非个股，不做简称匹配。
_STOP_NAMES = {"机器人", "同花顺", "指南针", "数字人"}
_TIMEOUT = 2.5
_DAILY_LENGTH = 180  # 60 根可见 K 线 + MA60 所需的 59 根预热 + 历史报告余量
_QUOTE_ERRORS = (requests.RequestException, AttributeError, KeyError, TypeError, ValueError, IndexError)


def infer_symbol(code: str, market: str | None = None) -> str | None:
    code = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return None
    if market:
        suffix = str(market).upper()
        if f"{code}.{suffix}" in review_checks.SH_INDEX_SYMBOLS:
            return review_checks.SH_INDEX
        if suffix in ths_quotes.STOCK_PREFIXES:
            return f"{code}.{ths_quotes.STOCK_PREFIXES[suffix].upper()}"
        if suffix in {"SHETF", "SZETF"}:
            return f"{code}.{suffix[:2]}"
    if code.startswith(("6", "50", "51", "52", "56", "58")):
        return f"{code}.SH"
    if code.startswith(("0", "300", "301", "302", "15", "16", "18")):
        return f"{code}.SZ"
    if code.startswith(("43", "83", "87", "88", "92")):
        return f"{code}.BJ"
    return None


def _quantity(row, index):
    value = finite_float(row[index]) if len(row) > index else None
    return round(value, 2) if value is not None and value >= 0 else None


def _parse_daily_chart(rows, data_date=None):
    """计算收盘均线并保留成交量；按复盘数据日截断后取最近 60 根。"""
    if not rows:
        return None
    bars = []
    closes = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            return None
        day = str(row[0])[:10]
        prices = [finite_float(p) for p in row[1:5]]
        if any(p is None or p <= 0 for p in prices):
            return None
        opening, close, high, low = prices
        volume = _quantity(row, 5)
        amount = _quantity(row, 6)
        previous = closes[-1] if closes else None
        closes.append(close)
        bar = {
            "date": day,
            "open": round(opening, 3),
            "close": round(close, 3),
            "high": round(high, 3),
            "low": round(low, 3),
            "pct": round((close - previous) / previous * 100, 2) if previous else None,
            "volume": volume,
            "amount": amount,
        }
        for n in (5, 10, 20, 60):
            bar[f"ma{n}"] = round(sum(closes[-n:]) / n, 3) if len(closes) >= n else None
        bars.append(bar)
    if data_date:
        target = str(data_date)[:10]
        bars = [bar for bar in bars if bar["date"] <= target]
    return bars[-60:] if bars else None


def _get_json(url, params):
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(url, params=params, timeout=_TIMEOUT)
        response.raise_for_status()
        return response.json()


def _sina_daily_rows(key):
    rows = _get_json(
        "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
        {"symbol": key, "scale": 240, "ma": "no", "datalen": _DAILY_LENGTH},
    )
    return [
        (r.get("day"), r.get("open"), r.get("close"), r.get("high"), r.get("low"), r.get("volume"))
        for r in rows
    ]


def _stock_daily_chart(code, data_date=None):
    from stocks import watch_advice

    try:
        anchor = date.fromisoformat(str(data_date)[:10]) if data_date else date.today()
    except ValueError:
        anchor = date.today()
    start = (anchor - timedelta(days=300)).isoformat()
    df = watch_advice._fetch_kline_akshare(code, start=start)
    if df is None or df.empty:
        return None
    rows = [
        (
            r["trade_date"], r["open"], r["close"], r["high"], r["low"],
            r.get("volume"), r.get("amount"),
        )
        for _, r in df.iterrows()
    ]
    bars = _parse_daily_chart(rows, data_date)
    if not bars:
        return None
    source = "腾讯 · 前复权" if df.attrs.get("source") == "tencent" else "新浪 · 前复权"
    return {"bars": bars, "source": source}


def fetch_daily(symbol: str, data_date=None):
    key = ths_quotes._secid(symbol)
    if not key:
        return None
    # 个股接口按裸代码推断市场，会把上证指数当成 000001.SZ。
    if symbol not in review_checks.SH_INDEX_SYMBOLS:
        code = symbol.partition(".")[0]
        try:
            chart = _stock_daily_chart(code, data_date)
            if chart:
                return chart
        except Exception:
            pass
    try:
        bars = _parse_daily_chart(_sina_daily_rows(key), data_date)
        if bars:
            return {"bars": bars, "source": "新浪 · 日线"}
    except _QUOTE_ERRORS:
        pass
    if key.startswith("bj"):
        return None
    try:
        payload = _get_json(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            {"param": f"{key},day,,,{_DAILY_LENGTH},qfq"},
        )
        data = payload["data"][key]
        adjusted = data.get("qfqday")
        rows = adjusted or data["day"]
        source = "腾讯 · 前复权" if adjusted else "腾讯 · 不复权"
        bars = _parse_daily_chart(rows, data_date)
        return {"bars": bars, "source": source} if bars else None
    except _QUOTE_ERRORS:
        return None


def fetch_intraday(symbol: str):
    key = ths_quotes._secid(symbol)
    if not key:
        return None
    try:
        rows = _get_json(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            {"symbol": key, "scale": 1, "ma": "no", "datalen": 240},
        )
        series = ths_quotes._parse_intraday(rows)
        if not series:
            return None
        points = [[minute, round(price, 3)] for minute, price in series["points"]]
        return {"date": series["date"], "points": points}
    except _QUOTE_ERRORS:
        return None


def _previous_close(daily, intraday):
    bars = (daily or {}).get("bars") or []
    if not bars:
        return None
    if intraday and intraday.get("date"):
        day = str(intraday["date"])[:10]
        prior = [bar["close"] for bar in bars if str(bar["date"])[:10] < day]
        return prior[-1] if prior else None
    return bars[-2]["close"] if len(bars) >= 2 else None


def collect_charts(targets: dict[str, dict], data_date=None) -> dict:
    """并发抓取提及股票的日 K 与分时；失败项静默跳过，不阻塞复盘交付。"""
    if not targets:
        return {}
    target_day = str(data_date)[:10] if data_date else None

    def job(key, info):
        symbol = info.get("symbol")
        if not symbol:
            return key, None
        daily = fetch_daily(symbol, target_day)
        intraday = fetch_intraday(symbol)
        if target_day and intraday and str(intraday.get("date"))[:10] != target_day:
            intraday = None
        if not daily and not intraday:
            return key, None
        payload = {
            "code": key.partition(".")[0],
            "symbol": symbol,
            "name": info.get("name") or "",
        }
        if daily:
            payload["daily"] = daily
        if intraday:
            payload["intraday"] = intraday
        previous = _previous_close(daily, intraday)
        if previous is not None:
            payload["previous_close"] = previous
        return key, payload

    results = {}
    workers = min(12, len(targets))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(job, key, info) for key, info in targets.items()]
        for future in as_completed(futures):
            try:
                key, payload = future.result()
            except Exception:
                continue
            if payload:
                results[key] = payload
    return results


def _walk_evidence(value):
    if isinstance(value, dict):
        code = value.get("code")
        if isinstance(code, (str, int)) and re.fullmatch(r"\d{6}", str(code)):
            name = value.get("name") or value.get("股票简称")
            market = value.get("market")
            yield str(code), name, market
        raw = value.get("股票代码") or value.get("symbol")
        if isinstance(raw, str) and "." in raw:
            code, _, market = raw.partition(".")
            if re.fullmatch(r"\d{6}", code):
                yield code, value.get("股票简称") or value.get("name"), market
        for item in value.values():
            yield from _walk_evidence(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_evidence(item)


def _is_index_name(name) -> bool:
    text = str(name or "").strip()
    return text.endswith(("指数", "成指")) or text in {
        "创业板指", "科创50", "上证50", "沪深300", "中证500", "中证1000",
    }


def _catalog(rendered: str, evidence: dict) -> dict[str, dict]:
    entries: dict[str, dict] = {}

    def add(code, name=None, market=None):
        code = str(code or "").strip()
        if _is_index_name(name):
            return
        symbol = infer_symbol(code, market)
        if not symbol or symbol in review_checks.SH_INDEX_SYMBOLS:
            return
        item = entries.setdefault(code, {"symbol": symbol, "name": ""})
        clean = str(name or "").strip()
        if len(clean) >= 2 and not item["name"]:
            item["name"] = clean
        if market and not item.get("_market_fixed"):
            item["symbol"] = symbol
            item["_market_fixed"] = True

    try:
        for code, name in db.base_names().items():
            add(code, name)
    except Exception:
        pass
    for code, name, market in _walk_evidence(evidence):
        add(code, name, market)
    # 兜底从卡片 / 涨跌榜标记里取简称，避免本地基础表未初始化时缺名称。
    for match in re.finditer(
        r'class=["\'][^"\']*\brank-name\b[^"\']*["\'][^>]*>\s*([^<]{2,20}?)\s*<small[^>]*>\s*(\d{6})\s*</small>',
        rendered,
    ):
        add(match.group(2), match.group(1))
    for match in re.finditer(
        r'<h3[^>]*>\s*([^<]{2,20}?)\s*(?:<span[^>]*class=["\'][^"\']*\bcode\b[^"\']*["\'][^>]*>\s*(\d{6})\s*</span>)?\s*</h3>\s*'
        r'(?:<span[^>]*class=["\'][^"\']*\bcode\b[^"\']*["\'][^>]*>\s*(\d{6})\s*</span>)?',
        rendered,
    ):
        code = match.group(2) or match.group(3)
        if code:
            add(code, match.group(1))
    return entries


class _TextScanner(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.lines = [0] + [m.end() for m in re.finditer("\n", source)]
        self.segments: list[tuple[int, int, str]] = []
        self.skip: list[str] = []

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip.append(tag)

    def handle_endtag(self, tag):
        if tag in self.skip:
            while self.skip:
                last = self.skip.pop()
                if last == tag:
                    break

    def handle_data(self, data):
        if self.skip or not data:
            return
        start = self._offset()
        self.segments.append((start, start + len(data), data))


def _name_map(entries: dict[str, dict]) -> dict[str, str | None]:
    mapping: dict[str, str | None] = {}
    for code, item in entries.items():
        name = item["name"]
        if not name or name == code or name in _STOP_NAMES:
            continue
        mapping[name] = None if name in mapping else code
    return mapping


def _plan_links(rendered, entries):
    scanner = _TextScanner(rendered)
    scanner.feed(rendered)
    scanner.close()
    name_to_code = _name_map(entries)
    names = sorted((name for name, code in name_to_code.items() if code), key=len, reverse=True)
    name_re = re.compile("|".join(re.escape(name) for name in names)) if names else None
    plans = []
    markets: dict[str, str | None] = {}

    def add(spans, match, code, market=None):
        symbol = infer_symbol(code, market) or entries.get(code, {}).get("symbol")
        if not symbol:
            return
        key = symbol if symbol == review_checks.SH_INDEX else code
        spans.append((*match.span(), key, symbol))
        # 图表按首次明确标注的交易所取数，简称和裸代码不覆盖它。
        markets[key] = markets.get(key) or market

    for start, end, text in scanner.segments:
        spans = []
        for match in _CODE_RE.finditer(text):
            code, market = match.groups()
            if not market and _QUANTITY_AFTER.match(rendered, start + match.end()):
                continue
            add(spans, match, code, market)
        if name_re:
            for match in name_re.finditer(text):
                s, e = match.span()
                if any(s < ce and e > cs for cs, ce, _, _ in spans):
                    continue
                add(spans, match, name_to_code[match[0]])
        if spans:
            spans.sort()
            plans.append((start, end, text, spans))
    targets = {}
    for key, market in markets.items():
        if key == review_checks.SH_INDEX:
            targets[key] = {"symbol": key, "name": "上证指数"}
            continue
        item = entries.get(key, {})
        symbol = infer_symbol(key, market) if market else item.get("symbol") or infer_symbol(key)
        targets[key] = {"symbol": symbol, "name": item.get("name", "")}
    return plans, targets


def _apply_links(source: str, plans, targets) -> str:
    parts = []
    cursor = 0
    for start, end, text, spans in plans:
        parts.append(source[cursor:start])
        pos = 0
        for s, e, key, symbol in spans:
            parts.append(text[pos:s])
            item = targets[key]
            code = key.partition(".")[0]
            chart_key = f' data-chart-key="{key}"' if key != code else ""
            name = item["name"] or text[s:e]
            title = html_lib.escape(f"查看 {name} 分时 / 日 K", quote=True)
            parts.append(
                f'<button type="button" class="stock-ref"{chart_key} data-code="{code}" '
                f'data-symbol="{html_lib.escape(symbol, quote=True)}" title="{title}">'
                f"{text[s:e]}</button>"
            )
            pos = e
        parts.append(text[pos:])
        cursor = end
    parts.append(source[cursor:])
    return "".join(parts)


def _inject_data(rendered: str, charts: dict) -> str:
    payload = json.dumps(charts, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    script = f'<script id="stock-chart-data" type="application/json">{payload}</script>\n'
    index = rendered.lower().rfind("</body>")
    if index < 0:
        return rendered + script
    return rendered[:index] + script + rendered[index:]


def enhance(rendered: str, evidence: dict | None = None, data_date=None, *, charts: bool = True) -> str:
    entries = _catalog(rendered, evidence or {})
    plans, targets = _plan_links(rendered, entries)
    if not plans:
        return rendered
    linked = _apply_links(rendered, plans, targets)
    payload = {}
    if charts:
        try:
            payload = collect_charts(targets, data_date)
        except Exception:
            pass
    return _inject_data(linked, payload)
