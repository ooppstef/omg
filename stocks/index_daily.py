"""指数日线（新浪 / 腾讯直连，失败回退 adata）。"""

from __future__ import annotations

import math

import pandas as pd

from stocks import daily_kline
from stocks.util import force_direct_http


def change_map(series: pd.Series, days: int | None = None) -> dict[str, float]:
    """收盘序列转为日期 -> 当日涨跌幅（%），可选只保留末尾 N 天。"""
    if series is None or series.empty:
        return {}
    changes = (series.pct_change() * 100).dropna()
    if days:
        changes = changes.tail(days)
    return {ts.strftime("%Y-%m-%d"): float(value) for ts, value in changes.items()}


def _close_series(values, dates) -> pd.Series:
    series = pd.Series(values, index=pd.to_datetime(dates, errors="coerce"))
    series = series[~series.index.isna()]
    return series[~series.index.duplicated(keep="last")].sort_index()


def fetch_index_close(index_code: str, start_date: str) -> pd.Series:
    frame = daily_kline.fetch_daily(daily_kline.market_key(index_code), start_date)
    if not frame.empty:
        return _close_series(frame["close"].to_numpy(dtype=float), frame["trade_date"])
    try:
        import adata

        with force_direct_http(fail_on_limit=True):
            df = adata.stock.market.get_market_index(
                index_code=index_code, k_type=1, start_date=start_date
            )
    except Exception:
        return pd.Series(dtype=float)
    if not isinstance(df, pd.DataFrame) or df.empty:
        return pd.Series(dtype=float)
    date_col = "trade_date" if "trade_date" in df.columns else "trade_time"
    dates = df[date_col].astype(str).str[:10]
    close = pd.to_numeric(df["close"], errors="coerce")
    close = close.where(close.map(lambda value: math.isfinite(value) and value > 0))
    return _close_series(close.values, dates).dropna()
