"""同花顺工作台的本地证券目录、腾讯批量报价与新浪分时。交易所和品种一起识别。"""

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


INDEXES = ("000001.ZS", "399001.ZS", "399006.ZS")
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
        result[key.removeprefix("v_")] = {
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
    return result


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


@lru_cache(maxsize=256)
def _minute_bars(key, slot):
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            params={"symbol": key, "scale": 1, "ma": "no", "datalen": 240}, timeout=5,
        )
        response.raise_for_status()
        return _parse_intraday(response.json())


def intraday(symbol):
    key = _secid(symbol)
    if not key:
        return None
    # 同台设备重新打开工作台时共享行情。盘中每分钟更新，收盘后按小时复用。
    now = datetime.now(_TZ)
    slot = now.strftime("%Y%m%d%H%M" if 9 <= now.hour < 16 else "%Y%m%d%H")
    try:
        return _minute_bars(key, slot)
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None
