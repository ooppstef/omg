"""按市场交易日对齐收盘价。题材等权涨跌和高位股次日大面分别记账。"""

from __future__ import annotations

import pandas as pd

from stocks.insight import config


def close_matrix(quotes, end_date: str | None = None) -> pd.DataFrame:
    if quotes is None or quotes.empty:
        return pd.DataFrame()
    frame = quotes[["trade_date", "code", "close"]].copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str[:10]
    if end_date:
        frame = frame.loc[frame["trade_date"] <= end_date]
    frame = frame.drop_duplicates(["trade_date", "code"], keep="last")
    prices = frame.pivot(index="trade_date", columns="code", values="close").sort_index()
    return prices.where(prices > 0)


def changes(prices, trade_date, codes, horizon):
    if not codes or trade_date not in prices.index:
        return None, pd.Series(dtype=float)
    end = prices.index.get_loc(trade_date) + horizon
    if end >= len(prices):
        return None, pd.Series(dtype=float)
    columns = prices.columns.intersection(codes)
    start_prices = prices.loc[trade_date, columns]
    end_day = prices.index[end]
    returns = (prices.loc[end_day, columns] / start_prices - 1) * 100
    return end_day, returns.dropna()


def forward_return(
    quotes: pd.DataFrame,
    trade_date: str,
    codes: list[str],
    horizon: int,
) -> float | None:
    _, values = changes(close_matrix(quotes), trade_date, codes, horizon)
    return round(float(values.mean()), 4) if len(values) else None


def up_label(ret: float | None) -> int | None:
    if ret is None:
        return None
    return int(ret > 0)


def covered(count: int, total: int) -> bool:
    return count >= config.MIN_MEMBERS and count >= total * config.MIN_COVERAGE
