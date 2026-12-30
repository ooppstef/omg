"""同花顺工作台的证券目录、东方财富市场概况、腾讯报价、日 K 与新浪分时。"""

import csv
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from stocks import paths
from stocks.util import finite_float


INDEX_LABELS = {"000001.ZS": "上证", "399001.ZS": "深证", "399006.ZS": "创业板"}
INDEXES = tuple(INDEX_LABELS)
# 上证 A 股、深证 A 股、北证 50 行情中的市场统计。北证行的涨跌家数覆盖北交所全市场。
_MARKET_IDS = ("1.000002", "0.399107", "0.899050")
STOCK_PREFIXES = {"SH": "sh", "KC": "sh", "KCB": "sh", "SZ": "sz", "CYB": "sz", "BJ": "bj"}
_TZ = ZoneInfo("Asia/Shanghai")


def _secid(symbol):
    code, _, market = symbol.partition(".")
    if len(code) != 6 or not code.isdigit():
        return None
    if market in STOCK_PREFIXES:
        return STOCK_PREFIXES[market] + code
    if market in {"SHETF", "SZETF"}:
        return market[:2].lower() + code
    if market == "ZS":
        if code.startswith("000"):
            return f"sh{code}"
        if code.startswith("399"):
            return f"sz{code}"
    return None


def catalog():
    """读现有基础库。即使尚未初始化，也能使用内置 ETF 和自选报价。"""
    from stocks.db import chinese_to_acronym

    items = {}
    path = paths.data_file("stocks.db")
    if path.is_file():
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='Base'").fetchone():
                for code, name, short, market in conn.execute(
                    "SELECT code, name, short, exchange FROM Base WHERE name != ''"
                ):
                    items[f"{code}.{market}"] = [name, short]
    with Path(__file__).with_name("etf_universe.csv").open(encoding="utf-8") as file:
        for row in csv.DictReader(file):
            code, name = row["code"], row["name"]
            items[_etf_symbol(code)] = [name, chinese_to_acronym(name)]
    return items


def _etf_symbol(code):
    return f"{code}.SZETF" if code.startswith("1") else f"{code}.SHETF"


@lru_cache(maxsize=1)
def etf_catalog():
    """添加时按需补全场内 ETF，搜索词仅在浏览器本地匹配。"""
    with requests.Session() as session:
        session.trust_env = False
        response = session.get("https://fund.eastmoney.com/js/fundcode_search.js", timeout=6)
        response.raise_for_status()
        rows = json.loads(response.content.decode("utf-8-sig").partition("=")[2].strip().rstrip(";"))
    return {
        _etf_symbol(code): [name, abbr]
        for code, abbr, name, *_ in rows
        if code.startswith(("15", "5")) and "ETF" in name and "联接" not in name
    }


def _seal_amount(fields, price):
    """现价和买一价都在当日涨停价，且卖一无挂单时，按买一手数估算封单金额（元）。"""
    if price is None or len(fields) <= 47 or price != finite_float(fields[47]):
        return None
    bid_price = finite_float(fields[9])
    bid_lots = finite_float(fields[10])
    ask_lots = finite_float(fields[20])
    if bid_price != price or bid_lots is None or bid_lots <= 0 or ask_lots != 0:
        return None
    return round(price * bid_lots * 100, 2)


def _parse_quotes(text):
    """腾讯完整行情以 ~ 分隔，成交额字段 37 的单位为万元。"""
    result = {}
    for line in text.splitlines():
        key, _, payload = line.partition("=")
        fields = payload.strip('";').split("~")
        if len(fields) < 39:
            continue
        amount = finite_float(fields[37])
        price = finite_float(fields[3])
        try:
            stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=_TZ)
        except ValueError:
            stamp = None
        row = {
            "name": fields[1],
            "price": price if price and price > 0 else None,
            "previous_close": finite_float(fields[4]),
            "change": finite_float(fields[31]),
            "pct": finite_float(fields[32]),
            "open": finite_float(fields[5]),
            "high": finite_float(fields[33]),
            "low": finite_float(fields[34]),
            "amount": amount * 10000 if amount is not None else None,
            "turnover": finite_float(fields[38]),
            "as_of": stamp.isoformat() if stamp else None,
        }
        if (seal := _seal_amount(fields, row["price"])) is not None:
            row["seal_amount"] = seal
        result[key.removeprefix("v_")] = row
    return result


def stock_price(symbol, row):
    """将腾讯报价和同花顺证券标识一起转换成项目的个股行情。"""
    from stocks.stock_models import StockCurrentPrice

    code, _, market = symbol.partition(".")
    return StockCurrentPrice(
        code, row.get("name") or code, row.get("price"), row.get("pct"),
        row.get("amount"), row.get("as_of"), market=STOCK_PREFIXES[market].upper(),
    )


def quotes(symbols):
    """每批只查询公开证券标识。缺失的指数等保留原始符号，不猜名称和行情。"""
    mapping = {symbol: _secid(symbol) for symbol in symbols}
    ids = list(dict.fromkeys(key for key in mapping.values() if key))
    result = {}
    with requests.Session() as session:
        session.trust_env = False
        for offset in range(0, len(ids), 80):
            try:
                url = "https://qt.gtimg.cn/q=" + ",".join(ids[offset:offset + 80])
                response = session.get(url, timeout=5)
                response.raise_for_status()
            except requests.RequestException:
                continue
            result.update(_parse_quotes(response.content.decode("gbk", errors="replace")))
    return {symbol: result[key] for symbol, key in mapping.items() if key in result}


def market_summary():
    """合计同一交易日的沪深京 A 股涨平跌家数和成交额（元）。"""
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(
                "https://push2delay2.eastmoney.com/api/qt/ulist.np/get",
                params={
                    "secids": ",".join(_MARKET_IDS), "fltt": 2, "np": 1, "invt": 2,
                    "fields": "f6,f104,f105,f106,f124",
                },
                timeout=4,
            )
            response.raise_for_status()
            rows = response.json()["data"]["diff"]
        if len(rows) != len(_MARKET_IDS):
            return None
        times = [datetime.fromtimestamp(row["f124"], _TZ) for row in rows]
        earliest = min(times)
        if earliest.date() != max(times).date():
            return None
        return {
            "as_of": earliest.isoformat(),
            "up": sum(row["f104"] for row in rows),
            "flat": sum(row["f106"] for row in rows),
            "down": sum(row["f105"] for row in rows),
            "amount": sum(row["f6"] for row in rows),
        }
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None


def _parse_intraday(rows):
    """新浪最近 240 根分钟线可能跨日，只取最新交易日，横轴扣除午休。"""
    if not rows:
        return None
    date = rows[-1]["day"][:10]
    points = []
    for row in rows:
        stamp = row["day"]
        if stamp[:10] != date:
            continue
        t = int(stamp[11:13]) * 60 + int(stamp[14:16])
        if 570 <= t <= 690:  # 09:30 – 11:30
            minute = t - 570
        elif 780 <= t <= 900:  # 13:00 – 15:00
            minute = 120 + t - 780
        else:
            continue
        if minute == 1 and not points:
            opening = finite_float(row.get("open"))
            if opening and opening > 0:
                points.append((0, opening))
        price = finite_float(row.get("close"))
        if price and price > 0:
            points.append((minute, price))
    return {"date": date, "points": points} if points else None


def _sina_bars(key, scale, length):
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            params={"symbol": key, "scale": scale, "ma": "no", "datalen": length}, timeout=5,
        )
        response.raise_for_status()
        return response.json()


def _bar_slot():
    # 盘中每分钟更新，收盘后按小时复用。
    now = datetime.now(_TZ)
    return now.strftime("%Y%m%d%H%M" if 9 <= now.hour < 16 else "%Y%m%d%H")


@lru_cache(maxsize=256)
def _minute_bars(key, slot):
    return _parse_intraday(_sina_bars(key, 1, 240))


def intraday(symbol):
    key = _secid(symbol)
    if not key:
        return None
    try:
        return _minute_bars(key, _bar_slot())
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None


def _parse_daily(rows):
    """先用完整历史算收盘均线，再截取最近 60 个交易日。"""
    bars = []
    closes = []
    for day, opening, close, high, low, *_ in rows:
        prices = [finite_float(p) for p in (opening, close, high, low)]
        if any(p is None or p <= 0 for p in prices):
            return None
        opening, close, high, low = prices
        closes.append(close)
        bar = {"date": day, "open": opening, "close": close, "high": high, "low": low}
        for n in (5, 10, 20):
            bar[f"ma{n}"] = sum(closes[-n:]) / n if len(closes) >= n else None
        bars.append(bar)
    return bars[-60:]


@lru_cache(maxsize=64)
def _daily_bars(key, slot):
    length = 60 + 19  # 第一根可见 K 线的 MA20 还需要之前 19 个收盘价。
    if key.startswith("bj"):
        # 腾讯北交所日线可能只有当日一条。
        rows = [(r["day"], r["open"], r["close"], r["high"], r["low"])
                for r in _sina_bars(key, 240, length)]
        source = "新浪 · 不复权"
    else:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": f"{key},day,,,{length},qfq"}, timeout=5,
            )
            response.raise_for_status()
            data = response.json()["data"][key]
        adjusted = data.get("qfqday")
        rows = adjusted or data["day"]
        source = "腾讯 · 前复权" if adjusted else "腾讯 · 不复权"
    bars = _parse_daily(rows)
    return {"bars": bars, "source": source} if bars else None


def daily(symbol):
    key = _secid(symbol)
    if not key:
        return None
    try:
        return _daily_bars(key, _bar_slot())
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None
