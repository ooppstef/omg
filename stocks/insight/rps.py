"""RPS 相对强度：N 日涨幅横截面百分位（0~100）。"""

from __future__ import annotations

import pandas as pd

from stocks.insight import labels, store

STOCK_WINDOWS = (20, 60, 120, 250)


def _percentile(returns: pd.Series) -> pd.Series:
    return returns.rank(pct=True, method="average") * 100.0


def stock_rps(
    quotes: pd.DataFrame,
    trade_date: str,
    *,
    windows: tuple[int, ...] = STOCK_WINDOWS,
    skip: int = 0,
) -> dict[str, dict]:
    """按 N 日涨幅计算全市场横截面 RPS；返回 code -> 指标。"""
    pivot = labels.close_matrix(quotes, trade_date)
    if trade_date not in pivot.index:
        return {}
    return ranks_from_prices(pivot, windows=windows, skip=skip)


def ranks_from_prices(pivot, *, windows=STOCK_WINDOWS, skip=0):
    idx = len(pivot) - 1 - skip
    if idx < 0:
        return {}
    result: dict[str, dict] = {}
    for window in windows:
        if idx < window:
            continue
        returns = (pivot.iloc[idx] / pivot.iloc[idx - window] - 1.0) * 100.0
        valid = returns.dropna()
        if valid.empty:
            continue
        ranks = _percentile(valid)
        for code, value in ranks.items():
            item = result.setdefault(str(code), {})
            item[f"rps{window}"] = round(float(value), 2)
            item[f"ret{window}"] = round(float(valid.loc[code]), 4)
    return result


def apply_theme_rps(conn, trade_date: str, windows: tuple[int, ...] = (20, 60, 120)) -> None:
    """对同日题材按 ret20/60/120 做横截面 RPS，写回 theme_daily。"""
    rows = store.load_theme_daily(conn, trade_date)
    if not rows:
        return
    frame = pd.DataFrame(rows)
    updates = []
    for window in windows:
        column = f"ret{window}"
        if column not in frame.columns:
            continue
        values = pd.to_numeric(frame[column], errors="coerce")
        ranks = _percentile(values)
        for theme_id, rank in zip(frame["theme_id"], ranks):
            if pd.notna(rank):
                updates.append((round(float(rank), 2), trade_date, int(theme_id), window))
    if not updates:
        return
    for rank, day, theme_id, window in updates:
        conn.execute(
            f"UPDATE theme_daily SET rps{window} = ? WHERE trade_date = ? AND theme_id = ?",
            (rank, day, theme_id),
        )
