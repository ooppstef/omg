"""题材日频因子：成员宽度、涨停溢价、连板高度、绝对收益与成交占比。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from stocks import db
from stocks.insight import config, labels
from stocks.insight.themes import is_member_code
from stocks.leaders import FADE_PP, _limit_pct as limit_pct
from stocks.util import finite_float

QUOTE_COLUMNS = (
    "code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
    "turnover",
)
RETURN_WINDOWS = (1, 3, 5, 10, 20, 60, 120)


def load_quotes(
    start: str | None = None,
    end: str | None = None,
    *,
    db_file: str | Path | None = None,
) -> pd.DataFrame:
    """读取 DailyQuote；本地库不存在时返回空表。"""
    path = Path(db_file) if db_file is not None else Path(db.dir_path())
    if not path.is_file():
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    clauses = []
    params: list = []
    if start:
        clauses.append("trade_date >= ?")
        params.append(str(start)[:10])
    if end:
        clauses.append("trade_date <= ?")
        params.append(str(end)[:10])
    sql = f"SELECT {', '.join(QUOTE_COLUMNS)} FROM DailyQuote"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY code, trade_date"
    try:
        with sqlite3.connect(str(path)) as conn:
            frame = pd.read_sql(sql, conn, params=params)
    except (sqlite3.Error, pd.errors.DatabaseError):
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    return _clean_quotes(frame)


def fetch_member_quotes(codes: list[str], start: str, end: str) -> pd.DataFrame:
    """本地日线未覆盖目标日时，复用自选股的前复权日线。"""
    from concurrent.futures import ThreadPoolExecutor

    from stocks.watch_advice import _fetch_kline_akshare

    def one(code: str):
        try:
            frame = _fetch_kline_akshare(code, start=start)
        except Exception:
            return None
        if not frame.empty:
            return frame.loc[frame["trade_date"] <= end]

    frames = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for frame in pool.map(one, codes):
            if frame is not None and not frame.empty:
                frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    return _clean_quotes(pd.concat(frames, ignore_index=True))


def benchmark_returns(series, trade_date: str, windows: tuple[int, ...] = RETURN_WINDOWS) -> dict[int, float]:
    if series is None or len(series) == 0:
        return {}
    indexed = series.copy()
    indexed.index = indexed.index.astype(str).str[:10]
    indexed = indexed.loc[indexed.index <= trade_date].sort_index()
    dates = list(indexed.index)
    if trade_date not in dates:
        return {}
    idx = dates.index(trade_date)
    out = {}
    for h in windows:
        if idx >= h:
            prev = float(indexed.iloc[idx - h])
            if prev > 0:
                out[h] = (float(indexed.iloc[idx]) / prev - 1.0) * 100.0
    return out


def market_context_from_summary(summary: dict | None, trade_date: str) -> dict:
    if not summary or str(summary.get("as_of") or "")[:10] != trade_date:
        return {}
    total = int(summary.get("up") or 0) + int(summary.get("flat") or 0) + int(summary.get("down") or 0)
    return {
        "trade_date": trade_date,
        "up_ratio": round(int(summary.get("up") or 0) / total, 4) if total else None,
        "median_change": None,
        "amount": finite_float(summary.get("amount")),
        "amount_chg": None,
        "limit_up_count": None,
        "limit_down_count": None,
    }


def _clean_quotes(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    out = frame.copy()
    for column in QUOTE_COLUMNS:
        if column not in out.columns:
            out[column] = None
    out["code"] = out["code"].astype(str).str.strip()
    out["trade_date"] = out["trade_date"].astype(str).str[:10]
    for column in QUOTE_COLUMNS[2:]:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    out = out.loc[out["close"] > 0].drop_duplicates(
        subset=["code", "trade_date"], keep="last"
    )
    return out.sort_values(["code", "trade_date"]).reset_index(drop=True)


def _prepare(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    out = frame.copy()
    out = out.sort_values(["code", "trade_date"]).reset_index(drop=True)
    out["threshold"] = out["code"].map(limit_pct)
    out["prev_close"] = out.groupby("code", sort=False)["close"].shift(1)
    computed = out.groupby("code", sort=False)["close"].pct_change(fill_method=None) * 100
    out["change_pct"] = out["change_pct"].fillna(computed)
    out["hit"] = (out["close"] >= out["high"] * 0.999) & (
        out["change_pct"] >= out["threshold"] * 0.97
    )
    out["zhaban"] = (
        out["high"] >= out["prev_close"] * (1 + out["threshold"] / 100.0) * 0.995
    ) & (~out["hit"])
    out["fade_pp"] = (out["high"] - out["close"]) * 100.0 / out["prev_close"]
    sessions = out["trade_date"].rank(method="dense")
    gap = sessions.groupby(out["code"]).diff().gt(1)
    out["streak_group"] = (~out["hit"] | gap).groupby(out["code"]).cumsum()
    out["boards"] = out.groupby(["code", "streak_group"])["hit"].cumsum().astype(int)
    return out


def prepare_quotes(
    quotes: pd.DataFrame,
    trade_date: str,
    *,
    limit_up_codes: set[str] | None = None,
    zhaban_codes: set[str] | None = None,
    board_counts: dict[str, int] | None = None,
    previous_boards: dict[str, int | None] | None = None,
) -> pd.DataFrame:
    out = _prepare(_clean_quotes(quotes))
    if out.empty:
        return out
    previous_day = out.loc[out["trade_date"] < trade_date, "trade_date"].max()
    prev = out["trade_date"] == previous_day
    if previous_boards is not None:
        out.loc[prev, "hit"] = out.loc[prev, "code"].isin(previous_boards)
        counts = out.loc[prev, "code"].map(previous_boards).fillna(out.loc[prev, "boards"].clip(lower=1))
        out.loc[prev, "boards"] = counts.where(out.loc[prev, "hit"], 0).astype(int)
    mask = out["trade_date"] == trade_date
    codes = out.loc[mask, "code"]
    if limit_up_codes is not None:
        out.loc[mask, "hit"] = codes.isin(limit_up_codes)
    if zhaban_codes is not None:
        out.loc[mask, "zhaban"] = codes.isin(zhaban_codes)
    out.loc[mask, "zhaban"] &= ~out.loc[mask, "hit"]
    yesterday = out.loc[prev].set_index("code")["boards"]
    counts = codes.map(yesterday).fillna(0) + 1
    if board_counts:
        counts = codes.map(board_counts).fillna(counts)
    out.loc[mask, "boards"] = counts.where(out.loc[mask, "hit"], 0).astype(int)
    return out


def market_stats(prepared: pd.DataFrame, *, benchmark=None) -> dict:
    if prepared.empty:
        return {"median_change": pd.Series(dtype=float), "total_amount": pd.Series(dtype=float), "ret": {}}
    median_change = prepared.groupby("trade_date")["change_pct"].median()
    total_amount = prepared.groupby("trade_date")["amount"].sum(min_count=1)
    if benchmark is not None:
        return {"median_change": median_change, "total_amount": total_amount, "ret": benchmark}
    pivot = labels.close_matrix(prepared)
    ret = {}
    for h in RETURN_WINDOWS:
        if len(pivot) <= h:
            ret[h] = pd.Series(dtype=float)
            continue
        change = (pivot / pivot.shift(h) - 1.0) * 100.0
        ret[h] = change.median(axis=1)
    return {"median_change": median_change, "total_amount": total_amount, "ret": ret}


def compute_market_context(
    quotes: pd.DataFrame,
    trade_date: str,
    *,
    limit_up_codes: set[str] | None = None,
    prepared: pd.DataFrame | None = None,
    market: dict | None = None,
) -> dict:
    """计算全市场背景。"""
    if prepared is None:
        prepared = prepare_quotes(quotes, trade_date, limit_up_codes=limit_up_codes)
    if prepared.empty:
        return {}
    dates = sorted(prepared["trade_date"].unique())
    if trade_date not in dates:
        return {}
    today = prepared.loc[prepared["trade_date"] == trade_date]
    stats = market if market is not None else market_stats(prepared)
    total = stats["total_amount"]
    amount = finite_float(today["amount"].sum(min_count=1))
    prev_amounts = total.loc[total.index < trade_date].tail(5)
    amount_chg = None
    if amount is not None and len(prev_amounts) and prev_amounts.mean() > 0:
        amount_chg = amount / float(prev_amounts.mean()) - 1.0
    up_ratio = finite_float(today["change_pct"].dropna().gt(0).mean())
    limit_down = int(
        (
            (today["change_pct"] <= -today["threshold"] * 0.97)
            & (today["close"] <= today["low"] * 1.001)
        ).sum()
    )
    return {
        "trade_date": trade_date,
        "up_ratio": round(up_ratio, 4) if up_ratio is not None else None,
        "median_change": _round(today["change_pct"].median()),
        "amount": round(amount, 2) if amount is not None else None,
        "amount_chg": round(amount_chg, 4) if amount_chg is not None else None,
        "limit_up_count": int(today["hit"].sum()),
        "limit_down_count": limit_down,
    }


def _round(value, digits: int = 4):
    number = finite_float(value)
    return round(number, digits) if number is not None else None


def compute_theme_metrics(
    trade_date: str,
    members: list[dict],
    quotes: pd.DataFrame,
    *,
    limit_up_codes: set[str] | None = None,
    zhaban_codes: set[str] | None = None,
    prepared: pd.DataFrame | None = None,
    market: dict | None = None,
) -> dict | None:
    """计算单个题材在 trade_date 的因子；members 为 [{code, name}]。"""
    names = {str(m["code"]): str(m.get("name") or "") for m in members if is_member_code(m.get("code"))}
    codes = list(names)
    if len(codes) < config.MIN_MEMBERS:
        return None
    frame = prepared
    if frame is None:
        frame = prepare_quotes(quotes, trade_date, limit_up_codes=limit_up_codes, zhaban_codes=zhaban_codes)
    if frame.empty:
        return None
    dates = sorted(frame["trade_date"].unique())
    if trade_date not in dates:
        return None
    idx = dates.index(trade_date)
    if market is None:
        market = market_stats(frame)
    member_df = frame.loc[frame["code"].isin(codes)]
    today = member_df.loc[member_df["trade_date"] == trade_date]
    observed = today["change_pct"].count()
    coverage = observed / len(codes)
    if not labels.covered(observed, len(codes)):
        return None
    prev_date = dates[idx - 1] if idx > 0 else None
    prev = (
        member_df.loc[member_df["trade_date"] == prev_date]
        if prev_date is not None
        else member_df.iloc[0:0]
    )
    prev_limit = prev.loc[prev["hit"]]
    changes = today.set_index("code")["change_pct"]
    premium_values = changes.reindex(prev_limit["code"]).dropna()
    lianban_values = changes.reindex(prev_limit.loc[prev_limit["boards"] >= 2, "code"]).dropna()
    premium_median = _round(premium_values.median())
    lianban_premium = _round(lianban_values.median())
    today_hit = set(today.loc[today["hit"], "code"])
    promotion = premium_values.index.isin(today_hit).mean() if len(premium_values) else None
    big_loss = premium_values.le(config.LOSS_PCT).mean() if len(premium_values) else None
    limit_up_count = int(today["hit"].sum())
    zhaban_count = int(today["zhaban"].sum())
    denom = limit_up_count + zhaban_count
    zhaban_rate = zhaban_count / denom if denom else None
    boards = today["boards"]
    max_board = int(boards.max())
    lianban_count = int((boards >= 2).sum())
    new_first_boards = int((boards == 1).sum())
    up_ratio = finite_float(today["change_pct"].dropna().gt(0).mean())

    pivot = member_df.pivot_table(index="trade_date", columns="code", values="close", aggfunc="last")
    pivot = pivot.reindex(dates)
    returns = {}
    excess = {}
    for h in RETURN_WINDOWS:
        value = None
        if idx >= h:
            window = pivot.iloc[idx] / pivot.iloc[idx - h] - 1.0
            if labels.covered(window.count(), len(codes)):
                value = float(window.mean(skipna=True) * 100.0)
        returns[h] = _round(value)
        if h in (1, 3, 5, 10):
            market_ret = finite_float(market["ret"].get(h, {}).get(trade_date))
            excess[h] = _round(value - market_ret) if value is not None and market_ret is not None else None

    total_amount = market["total_amount"]
    market_amount = finite_float(total_amount.get(trade_date))
    amount = finite_float(today["amount"].sum(min_count=1))
    amount_share = amount / market_amount if amount is not None and market_amount else None
    amount_share_chg = None
    if amount_share is not None:
        by_date = member_df.groupby("trade_date")["amount"].sum(min_count=1)
        shares = by_date / total_amount.reindex(by_date.index)
        shares = shares.loc[shares.index <= trade_date].dropna()
        prior = shares.iloc[:-1].tail(5)
        if len(prior) == 5 and prior.mean() > 0:
            amount_share_chg = float(amount_share / prior.mean() - 1.0)

    # 以昨日收盘时已知的最高板为锚，断板后也不改用今天的新赢家。
    leader_code = None
    leader_status = None
    leader_fade = 0
    if not prev_limit.empty:
        leader_code = prev_limit.sort_values(
            ["boards", "change_pct", "code"], ascending=[False, False, True]
        ).iloc[0]["code"]
        change = finite_float(changes.get(leader_code))
        if change is not None:
            if leader_code in today_hit:
                leader_status = "涨停"
            else:
                leader_status = "大面" if change <= config.LOSS_PCT else "断板"
            leader_fade = int(today.loc[today["code"] == leader_code, "fade_pp"].iloc[0] >= FADE_PP)

    return {
        "member_count": len(codes),
        "coverage": _round(coverage),
        "up_ratio": _round(up_ratio),
        "limit_up_count": limit_up_count,
        "zhaban_count": zhaban_count,
        "zhaban_rate": _round(zhaban_rate),
        "max_board": max_board,
        "lianban_count": lianban_count,
        "new_first_boards": new_first_boards,
        "premium_count": len(premium_values),
        "premium_median": premium_median,
        "lianban_premium_median": lianban_premium,
        "promotion_rate": _round(promotion),
        "big_loss_rate": _round(big_loss),
        "ret1": returns.get(1),
        "ret3": returns.get(3),
        "ret5": returns.get(5),
        "ret10": returns.get(10),
        "ret20": returns.get(20),
        "ret60": returns.get(60),
        "ret120": returns.get(120),
        "excess1": excess.get(1),
        "excess3": excess.get(3),
        "excess5": excess.get(5),
        "excess10": excess.get(10),
        "rps20": None,
        "rps60": None,
        "rps120": None,
        "amount": _round(amount, 2),
        "amount_share": _round(amount_share, 6),
        "amount_share_chg": _round(amount_share_chg),
        "leader_code": leader_code,
        "leader_name": names.get(leader_code) if leader_code else None,
        "leader_status": leader_status,
        "leader_fade": leader_fade,
    }
