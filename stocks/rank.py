"""个股涨跌幅榜：涨幅/跌幅 Top，供 omg chat tool `rank` 取证。"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from stocks.quote import normalize_em_diff as _normalize_em_diff
from stocks.universe import A_SHARE_CODE_PREFIXES
from stocks.util import finite_float

DEFAULT_GAINERS = 50
DEFAULT_LOSERS = 20
MAX_GAINERS = 100
MAX_LOSERS = 50
HOT_CONCEPT_TOP = 20
MAX_CONCEPTS = 3
UNIVERSE = "hs_main_cyb_kcb_ex_st"
CODE_PREFIXES = A_SHARE_CODE_PREFIXES
_TZ = ZoneInfo("Asia/Shanghai")

# 与强势榜使用同一个东财 clist 首选主机。
_EM_SPOT_URL = "https://push2delay2.eastmoney.com/api/qt/clist/get"
_EM_SPOT_FIELDS = "f12,f14,f2,f3,f6,f8,f100,f124"
_PAGE_SIZE = 100
_MAX_PAGES = 99
_FS_SH = "m:1+t:2,m:1+t:23"
_FS_SZ = "m:0+t:6,m:0+t:80"
_FS_HS = f"{_FS_SZ},{_FS_SH}"


def _validate_n(name: str, value: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数")
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} 必须在 1..{maximum} 之间")
    return value


def _is_st(name: str) -> bool:
    return "ST" in (name or "").upper()


def _in_universe(code: str) -> bool:
    c = (code or "").strip()
    return c.startswith(CODE_PREFIXES)


def _first_col(frame: pd.DataFrame, names: tuple[str, ...]) -> Optional[str]:
    for name in names:
        if name in frame.columns:
            return name
    return None


def filter_universe(df: pd.DataFrame) -> pd.DataFrame:
    """过滤到默认宇宙；保留数值列已解析的行。"""
    if df is None or df.empty:
        return pd.DataFrame()
    frame = df.copy()
    col = {
        "code": _first_col(frame, ("代码", "code", "stock_code")),
        "name": _first_col(frame, ("名称", "name", "short_name")),
        "change_pct": _first_col(frame, ("涨跌幅", "change_pct", "change_percent")),
        "price": _first_col(frame, ("最新价", "price")),
        "amount": _first_col(frame, ("成交额", "amount")),
        "turnover": _first_col(frame, ("换手率", "turnover")),
        "industry": _first_col(frame, ("所属行业", "industry", "f100")),
    }
    if not col["code"] or not col["change_pct"]:
        return pd.DataFrame()

    out = pd.DataFrame(
        {
            "code": frame[col["code"]].astype(str).str.strip(),
            "name": (
                frame[col["name"]].astype(str).str.strip() if col["name"] else ""
            ),
            "change_pct": pd.to_numeric(frame[col["change_pct"]], errors="coerce"),
            "price": (
                pd.to_numeric(frame[col["price"]], errors="coerce")
                if col["price"]
                else float("nan")
            ),
            "amount": (
                pd.to_numeric(frame[col["amount"]], errors="coerce")
                if col["amount"]
                else float("nan")
            ),
            "turnover": (
                pd.to_numeric(frame[col["turnover"]], errors="coerce")
                if col["turnover"]
                else float("nan")
            ),
            "industry": (
                frame[col["industry"]].astype("string").str.strip()
                if col["industry"]
                else None
            ),
        }
    )
    if "quote_ts" in frame:
        stamps = pd.to_numeric(frame["quote_ts"], errors="coerce")
        moments = pd.to_datetime(stamps.where(stamps >= 1_000_000_000), unit="s", utc=True, errors="coerce")
        out["trade_date"] = moments.dt.tz_convert(_TZ).dt.strftime("%Y-%m-%d")
    mask = out["code"].map(_in_universe)
    mask &= ~out["name"].map(_is_st)
    chg_ok = out["change_pct"].map(lambda x: finite_float(x) is not None)
    price_ok = out["price"].map(
        lambda x: (finite_float(x) is not None) and float(x) > 0
    )
    mask &= chg_ok & price_ok
    return out.loc[mask].reset_index(drop=True)


def _em_spot_session():
    import requests

    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://quote.eastmoney.com/",
        }
    )
    return session


def _fetch_em_spot_board(fs: str, *, session=None) -> pd.DataFrame:
    """分页拉取东财 clist 现货，返回统一列名 DataFrame。"""
    sess = session or _em_spot_session()

    def fetch_page(pn: int):
        resp = sess.get(
            _EM_SPOT_URL,
            params={
                "pn": pn,
                "pz": _PAGE_SIZE,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f12",
                "fs": fs,
                "fields": _EM_SPOT_FIELDS,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = (resp.json() or {}).get("data") or {}
        try:
            total = int(data.get("total"))
        except (TypeError, ValueError):
            total = None
        return _normalize_em_diff(data.get("diff")), total

    try:
        first, expected_total = fetch_page(1)
        if not first:
            return pd.DataFrame()
        pages = [first]
        if len(first) >= _PAGE_SIZE:
            if expected_total is None:
                for pn in range(2, _MAX_PAGES + 1):
                    diff, _ = fetch_page(pn)
                    pages.append(diff)
                    if len(diff) < _PAGE_SIZE:
                        break
            elif expected_total > len(first):
                total_pages = min(_MAX_PAGES, math.ceil(expected_total / _PAGE_SIZE))
                with ThreadPoolExecutor(max_workers=min(4, total_pages - 1)) as pool:
                    pages.extend(diff for diff, _ in pool.map(fetch_page, range(2, total_pages + 1)))
        rows = [
            {
                "代码": str(item.get("f12") or "").strip(),
                "名称": str(item.get("f14") or "").strip(),
                "最新价": item.get("f2"),
                "涨跌幅": item.get("f3"),
                "成交额": item.get("f6"),
                "换手率": item.get("f8"),
                "所属行业": item.get("f100"),
                "quote_ts": item.get("f124"),
            }
            for page in pages
            for item in page
            if isinstance(item, dict)
        ]
        if expected_total is not None and len(rows) < expected_total:
            raise ValueError(f"东财现货分页不完整: {len(rows)}/{expected_total}")
        return pd.DataFrame(rows)
    finally:
        if session is None:
            sess.close()


def _fetch_spot() -> pd.DataFrame:
    """东财沪深 A 股现货（push2delay；自建 Session 已禁用环境代理）。"""
    errors: list[str] = []
    frames: list[pd.DataFrame] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        sh = pool.submit(_fetch_em_spot_board, _FS_SH)
        sz = pool.submit(_fetch_em_spot_board, _FS_SZ)
        for label, task in (("sh", sh), ("sz", sz)):
            try:
                part = task.result()
                if part is not None and not part.empty:
                    frames.append(part)
                else:
                    errors.append(f"{label}:empty")
            except Exception as exc:
                errors.append(f"{label}:{exc}")
    if len(frames) == 2:
        return pd.concat(frames, ignore_index=True)
    try:
        whole = _fetch_em_spot_board(_FS_HS)
    except Exception as exc:
        errors.append(f"all:{exc}")
        whole = None
    if whole is not None and not whole.empty:
        return whole
    raise ValueError(
        f"拉取现货失败（分市场完整度 {len(frames)}/2）: {errors}"
    )


_MISSING_INDUSTRY = {"", "-", "—", "None", "nan"}


def _row_payload(row: pd.Series) -> dict[str, Any]:
    amount = finite_float(row["amount"])
    turnover = finite_float(row["turnover"])
    industry = row["industry"]
    return {
        "code": str(row["code"]),
        "name": str(row["name"]),
        "trade_date": row.get("trade_date") if pd.notna(row.get("trade_date")) else None,
        "change_pct": float(row["change_pct"]),
        "price": finite_float(row["price"]),
        "amount": amount if amount is not None and amount >= 0 else None,
        "turnover": (
            turnover if turnover is not None and turnover >= 0 else None
        ),
        "industry": None if pd.isna(industry) or industry in _MISSING_INDUSTRY else industry,
        "concepts": [],
    }


def _attach_tags(
    rows: list[dict[str, Any]],
    industry_by_code: Optional[dict[str, Optional[str]]],
    concepts_by_code: Optional[dict[str, list[str]]],
) -> None:
    if industry_by_code is None:
        industry_by_code = {row["code"]: row["industry"] for row in rows}
        missing = {code for code, industry in industry_by_code.items() if industry is None}
        if missing:
            try:
                industry_by_code.update(_live_industry_by_code(missing))
            except Exception:
                pass
    if concepts_by_code is None:
        needed = {row["code"] for row in rows}
        try:
            hot = _live_hot_concept_names()
            concepts_by_code = _live_concepts_by_code(hot, needed)
        except Exception:
            concepts_by_code = {}

    for item in rows:
        code = item["code"]
        item["industry"] = industry_by_code.get(code)
        item["concepts"] = list(concepts_by_code.get(code) or [])[:MAX_CONCEPTS]


def _live_industry_by_code(needed: set[str]) -> dict[str, Optional[str]]:
    """东财行业成分反查；多行业取字典序最小（转发 tags 缓存服务）。"""
    from stocks import tags

    return tags.industry_by_code(needed)


def _live_hot_concept_names(top: int = HOT_CONCEPT_TOP) -> list[str]:
    """当前热点概念名（转发 tags 缓存服务）。"""
    from stocks import tags

    return tags.hot_concept_names(top=top)


def _live_concepts_by_code(
    hot_names: list[str],
    needed: set[str],
    *,
    concept_df: Optional[pd.DataFrame] = None,
    fetch_constituent=None,
) -> dict[str, list[str]]:
    """股票代码 -> 命中热点概念名（转发 tags 缓存服务）。"""
    from stocks import tags

    return tags.concepts_by_code(
        needed,
        hot_names,
        concept_df=concept_df,
        fetch_constituent=fetch_constituent,
    )


def analyze(
    gainers: int = DEFAULT_GAINERS,
    losers: int = DEFAULT_LOSERS,
    *,
    spot_df: Optional[pd.DataFrame] = None,
    industry_by_code: Optional[dict[str, Optional[str]]] = None,
    concepts_by_code: Optional[dict[str, list[str]]] = None,
    skip_tags: bool = False,
) -> dict[str, Any]:
    """
    返回涨跌幅榜结构化结果。
    过滤后没有可排序标的时抛出 ValueError。
    """
    gainers_n = _validate_n("gainers", gainers, MAX_GAINERS)
    losers_n = _validate_n("losers", losers, MAX_LOSERS)

    raw = spot_df if spot_df is not None else _fetch_spot()
    scanned = 0 if raw is None else int(len(raw))
    filtered_df = filter_universe(raw)
    filtered = int(len(filtered_df))
    if filtered == 0:
        raise ValueError("无可排序标的（宇宙过滤后为空）")

    top = filtered_df.sort_values(
        by=["change_pct", "code"], ascending=[False, True], kind="mergesort"
    ).head(gainers_n)
    bottom = filtered_df.sort_values(
        by=["change_pct", "code"], ascending=[True, True], kind="mergesort"
    ).head(losers_n)

    gainer_rows = [_row_payload(row) for _, row in top.iterrows()]
    loser_rows = [_row_payload(row) for _, row in bottom.iterrows()]
    rows = gainer_rows + loser_rows
    if not skip_tags:
        _attach_tags(rows, industry_by_code, concepts_by_code)

    tag_miss = sum(row["industry"] is None and not row["concepts"] for row in rows)
    observed_at = datetime.now(_TZ).isoformat(timespec="seconds")
    dates = sorted({row["trade_date"] for row in rows if row["trade_date"]})
    same_day = len(dates) == 1 and all(row["trade_date"] for row in rows)
    return {
        "as_of": dates[0] if same_day else None,
        "as_of_dates": dates,
        "observed_at": observed_at,
        "data_time_status": "ok" if same_day else ("mixed_or_partial" if dates else "provider_trade_date_unavailable"),
        "universe": UNIVERSE,
        "gainers": gainer_rows,
        "losers": loser_rows,
        "meta": {
            "gainers_n": gainers_n,
            "losers_n": losers_n,
            "scanned": scanned,
            "filtered": filtered,
            "tag_miss": tag_miss,
        },
    }
