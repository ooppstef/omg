"""直连新浪 / 腾讯日线，供指数、ETF 与个股技术面共用。"""

from __future__ import annotations

import threading

import pandas as pd
import requests

from stocks.util import finite_float

_SINA_KLINE_URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
_TENCENT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
_SESSION_LOCAL = threading.local()
_DAILY_LENGTH = 200
_COLUMNS = ["trade_date", "open", "high", "low", "close", "volume", "amount", "change_pct"]


def _session() -> requests.Session:
    session = getattr(_SESSION_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = False
        session.headers.update(
            {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
        )
        _SESSION_LOCAL.session = session
    return session


def market_key(code: str) -> str:
    """指数和 ETF 的市场前缀，个股同码可能属于另一市场。"""
    code = str(code).strip()
    if code.startswith(("399", "1")):
        return f"sz{code}"
    return f"sh{code}"


def _records(rows, *, lot_size: int) -> list[dict]:
    """成交量统一为股或份，成交额按开高低收均价估算。"""
    records = []
    for day, opening, close, high, low, volume in rows:
        prices = [finite_float(value) for value in (opening, high, low, close)]
        volume = finite_float(volume)
        if any(price is None or price <= 0 for price in prices) or volume is None or volume <= 0:
            continue
        opening, high, low, close = prices
        volume *= lot_size
        records.append(
            {
                "trade_date": str(day or "")[:10],
                "open": opening,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "amount": volume * (opening + high + low + close) / 4.0,
            }
        )
    return records


def _records_from_sina(rows: list) -> list[dict]:
    fields = ("day", "open", "close", "high", "low", "volume")
    bars = (tuple(row.get(field) for field in fields) for row in rows if isinstance(row, dict))
    return _records(bars, lot_size=1)


def _records_from_tencent(rows: list) -> list[dict]:
    bars = (row[:6] for row in rows if isinstance(row, (list, tuple)) and len(row) >= 6)
    return _records(bars, lot_size=100)


def _sina_records(key: str, length: int) -> list[dict]:
    response = _session().get(
        _SINA_KLINE_URL,
        params={"symbol": key, "scale": "240", "ma": "no", "datalen": str(length)},
        timeout=5,
    )
    response.raise_for_status()
    rows = response.json()
    return _records_from_sina(rows) if isinstance(rows, list) else []


def _tencent_records(key: str, length: int, *, qfq_only: bool = False) -> list[dict]:
    response = _session().get(
        _TENCENT_KLINE_URL,
        params={"param": f"{key},day,,,{length},qfq"},
        timeout=5,
    )
    response.raise_for_status()
    payload = response.json() or {}
    data = (payload.get("data") or {}).get(key) or {}
    rows = data.get("qfqday")
    if not rows and not qfq_only:
        rows = data.get("day")
    return _records_from_tencent(rows or [])


def _daily_frame(records: list[dict], start_date: str, source: str) -> pd.DataFrame:
    if not records:
        return pd.DataFrame(columns=_COLUMNS)
    frame = pd.DataFrame(records)
    frame = frame.loc[frame["trade_date"] != ""]
    frame = frame.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
    # 先算涨幅，保留窗口首日对前收的引用。
    frame["change_pct"] = frame["close"].pct_change(fill_method=None) * 100
    frame = frame.loc[frame["trade_date"] >= str(start_date)[:10]]
    frame = frame[_COLUMNS].reset_index(drop=True)
    frame.attrs["source"] = source
    return frame


def fetch_daily(key: str, start_date: str, *, length: int = _DAILY_LENGTH) -> pd.DataFrame:
    """指数和 ETF 日线优先新浪，失败时使用腾讯。"""
    for source, fetch in (("sina", _sina_records), ("tencent", _tencent_records)):
        try:
            records = fetch(key, length)
        except Exception:
            continue
        if records:
            return _daily_frame(records, start_date, source)
    return pd.DataFrame(columns=_COLUMNS)


def fetch_qfq(key: str, start_date: str) -> pd.DataFrame:
    """个股指标只使用明确标为前复权的日线。"""
    records = _tencent_records(key, _DAILY_LENGTH, qfq_only=True)
    return _daily_frame(records, start_date, "tencent")
