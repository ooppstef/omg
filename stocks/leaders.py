"""前期强势龙头的日线近似走弱体检：日线回落信号（非分时）。

收盘宽度（板块 breadth、涨停数）是滞后指标；龙头“当涨不涨、冲高回落、
触板开板”往往更早出现。本模块用问财取近 10 日涨幅前 N 的题材龙头，
再用新浪日线补当日开/高/低/收，逐只算：

- 最大涨幅（high / prev_close - 1）
- 收盘涨幅（close / prev_close - 1）
- 回落幅度（最大涨幅 - 收盘涨幅）
- 是否触及涨停后开板

输出是描述性规则标签，不是收益预测或交易指令。日线只能近似推断是否触板后
开板，因此 `opened_limit_approx` 恒为 True；问财池名、查询、计划/有效人数与
按原始名次记录的缺失名单一并输出，避免有效样本缩水后误认头名或放大信号。

日复盘 skill 的展示与引用规则由 AI 模块统一维护；本模块只保证池、名次与
数据缺口可追溯，不在此更新 skill。
"""

from __future__ import annotations

import datetime
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from stocks import review_data
from stocks.quote import close_location
from stocks.universe import market_prefix
from stocks.util import finite_float, recent_date

DEFAULT_THEME = "机器人"
DEFAULT_TOP = 10
MAX_TOP = 20

FADE_PP = 4.0
LEADER_RET10_MIN = 30.0

STAGE_CONFIRM = "龙头走弱确认（日线近似）"
STAGE_WARN = "龙头走弱预警（日线近似）"
STAGE_NONE = "未触发"
STAGE_GAP = "数据缺口"

_TZ = ZoneInfo("Asia/Shanghai")


def _limit_pct(code: str) -> float:
    """按板块返回涨停幅度近似阈值（不含 ST）。"""
    c = str(code).strip()
    if c.startswith(("30", "68")):
        return 20.0
    if c.startswith(("4", "8", "92")):
        return 30.0
    return 10.0


def _supported_code(code: str) -> bool:
    """新浪日线只覆盖沪深 A 股；北交所（8/4/920）跳过并记缺口。"""
    c = str(code).strip()
    return len(c) == 6 and c.isdigit() and not c.startswith(("4", "8", "9"))


def _ret10_of(row: dict) -> Optional[float]:
    for key, value in row.items():
        if "区间涨跌幅:前复权[" in str(key):
            return finite_float(value)
    return None


def _fetch_frame(code: str, *, days: int = 40) -> pd.DataFrame:
    from stocks.watch_advice import _KLINE_LOOKBACK_DAYS, _fetch_kline_akshare

    start = recent_date(days)
    if not review_data.active():
        return _fetch_kline_akshare(code, start=start)
    # 与自选、强势共用前复权日线，仍只认可龙头窗口内的交易日。
    frame = review_data.shared(_fetch_kline_akshare, code, start=recent_date(_KLINE_LOOKBACK_DAYS))
    return frame if frame.empty else frame.loc[frame["trade_date"] >= start]


def build_item(
    code: str,
    name: str,
    ret10: Optional[float],
    frame: pd.DataFrame,
    *,
    expected_date: Optional[str] = None,
) -> dict[str, Any]:
    """把一只龙头的最新两根日线转成日线近似体检项；数据不足返回空 dict。"""
    if frame is None or len(frame) < 2:
        return {}
    last = frame.iloc[-1]
    prev = frame.iloc[-2]
    # 先按报价精度求价差，避免两个涨幅相减让恰好 4pp 的回落漏判。
    try:
        prev_close = Decimal(str(prev["close"]))
        open_, high, low, close = (Decimal(str(last[key])) for key in ("open", "high", "low", "close"))
        if prev_close <= 0 or high <= 0 or close <= 0:
            return {}
    except (KeyError, InvalidOperation):
        return {}
    trade_date = str(last.get("trade_date") or "")
    if expected_date and trade_date != expected_date:
        return {}

    open_gain = float((open_ - prev_close) * 100 / prev_close)
    max_gain = float((high - prev_close) * 100 / prev_close)
    close_gain = float((close - prev_close) * 100 / prev_close)
    fade_pp = float((high - close) * 100 / prev_close)
    close_loc = close_location(high, low, close)

    limit_pct = _limit_pct(code)
    hit_limit = max_gain >= limit_pct * 0.97
    opened_limit = hit_limit and close_gain < limit_pct * 0.97
    leader_break = (
        (ret10 or 0.0) >= LEADER_RET10_MIN
        and close_gain < 0.0
        and fade_pp >= FADE_PP
    )
    fade = max_gain >= 3.0 and fade_pp >= FADE_PP

    flags: list[str] = []
    if leader_break:
        flags.append("当涨不涨")
    if fade:
        flags.append("冲高回落")
    if opened_limit:
        flags.append("触板开板（日线近似）")
    if close_gain < 0:
        flags.append("收跌")

    return {
        "code": code,
        "name": name,
        "market": market_prefix(code).upper(),
        "source": "问财名单 / 新浪日线",
        "trade_date": trade_date,
        "ret10": None if ret10 is None else round(ret10, 2),
        "open_gain": round(open_gain, 2),
        "max_gain": round(max_gain, 2),
        "close_gain": round(close_gain, 2),
        "fade_pp": round(fade_pp, 2),
        "close_loc": round(close_loc, 3) if close_loc is not None else None,
        "limit_pct": limit_pct,
        "hit_limit": hit_limit,
        "opened_limit": opened_limit,
        "opened_limit_approx": True,
        "leader_break": leader_break,
        "fade": fade,
        "flags": flags,
    }


def summarize(
    items: list[dict[str, Any]],
    *,
    theme: str,
    session: str,
    planned: Optional[int] = None,
    missing: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """汇总日线近似龙头走弱信号；items 保留问财原始名次，缺失不缩小判定分母。"""
    items = list(items or [])
    missing = list(missing or [])
    n = len(items)
    planned = max(int(planned or n), n)
    if n == 0:
        return {
            "theme": theme,
            "n": 0,
            "planned": planned,
            "valid": 0,
            "coverage": 0.0,
            "missing": missing,
            "score": None,
            "stage": STAGE_GAP,
            "top_leader": None,
            "top_leader_available": False,
            "top_leader_fail": False,
            "reasons": ["无可用龙头日线数据"],
        }

    n_down = sum(1 for item in items if (finite_float(item.get("close_gain")) or 0.0) < 0)
    n_fade = sum(1 for item in items if item.get("fade"))
    n_limit_open = sum(1 for item in items if item.get("opened_limit"))
    avg_fade = sum(finite_float(item.get("fade_pp")) or 0.0 for item in items) / n

    # 显式名次优先。未提供名次的整组数据按输入顺序排列。
    top_missing = next((row for row in missing if row.get("rank") == 1), None)
    top = next((item for item in items if item.get("rank") == 1), None)
    if not top_missing and "rank" not in items[0]:
        top = items[0]
    top_available = top is not None and top.get("ret10") is not None
    top_break = top_available and top["leader_break"]
    broad_fade = (n_fade / planned) >= 0.5

    score = 100.0 * (
        0.4 * (n_down / planned)
        + 0.3 * (n_fade / planned)
        + 0.2 * (n_limit_open / planned)
        + 0.1 * (1.0 if top_break else 0.0)
    )

    if top_break and broad_fade:
        stage = STAGE_CONFIRM
    elif top_break or broad_fade or score >= 40:
        stage = STAGE_WARN
    else:
        stage = STAGE_NONE

    reasons: list[str] = []
    if top is not None:
        reasons.append(
            f"10日龙头 {top.get('name')}（{top.get('code')}）"
            f"{_fmt_pct(top.get('ret10'))}，今日 {_fmt_pct(top.get('close_gain'))}，"
            f"最高 {_fmt_pct(top.get('max_gain'))}，回落 {top.get('fade_pp', 0.0):.1f}pp"
        )
    else:
        if top_missing:
            reasons.append(
                f"原第1名 {top_missing.get('name') or top_missing.get('code')} 缺失，"
                "头名信号不参与判定"
            )
        else:
            reasons.append("原第1名龙头缺失，头名信号不参与判定")
    top_status = ("是" if top_break else "否") if top_available else "缺测"
    reasons.extend(
        [
            f"计划 {planned} 只，有效 {n} 只：{n_down} 只收跌、"
            f"{n_fade} 只冲高回落≥{FADE_PP:.0f}pp、{n_limit_open} 只触板开板（日线近似）",
            f"平均回落 {avg_fade:.1f}pp；龙头失败={top_status}，"
            f"扩散失败={'是' if broad_fade else '否'}（分母为计划人数）",
            f"时点：{session}；规则标签，非收益预测",
        ]
    )
    return {
        "theme": theme,
        "n": n,
        "planned": planned,
        "valid": n,
        "coverage": round(n / planned, 3),
        "missing": missing,
        "n_down": n_down,
        "n_fade": n_fade,
        "n_limit_open": n_limit_open,
        "avg_fade": round(avg_fade, 2),
        "top_leader": top,
        "top_leader_available": top_available,
        "top_leader_fail": top_break,
        "broad_fade": broad_fade,
        "score": round(score, 1),
        "stage": stage,
        "reasons": reasons,
    }


def _fmt_pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:+.1f}%"


def analyze(theme: str = DEFAULT_THEME, top: int = DEFAULT_TOP) -> dict[str, Any]:
    """取题材近 10 日龙头，逐只体检当日日线；返回描述性日线近似走弱标签。"""
    import stocks.wencai as wencai

    theme = (theme or DEFAULT_THEME).strip()[:20] or DEFAULT_THEME
    top = max(3, min(int(top), MAX_TOP))
    today = recent_date(0)
    now = datetime.datetime.now(_TZ)

    query = f"近10日涨幅前{top}的{theme}概念股"
    payload = wencai.query(query, perpage=top)
    rows = payload.get("rows") or []
    if not rows:
        raise RuntimeError(f"问财未返回 {theme} 龙头列表")

    # 问财区间的结束日才是这组排名的交易日，周末复盘不拿运行日筛日线。
    period = next((key for key in rows[0] if "区间涨跌幅:前复权[" in key), "")
    match = re.search(r"-(\d{4})(\d{2})(\d{2})\]", period)
    as_of = "-".join(match.groups()) if match else today

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    missing: list[dict[str, Any]] = []
    candidates = [
        (rank, str(row.get("股票代码") or "").split(".")[0].strip(), row)
        for rank, row in enumerate(rows[:top], start=1)
    ]
    codes = dict.fromkeys(code for _rank, code, _row in candidates if _supported_code(code))
    with ThreadPoolExecutor(max_workers=4) as pool:
        frames = {code: pool.submit(_fetch_frame, code) for code in codes}

    def record_missing(rank: int, code: str, name: str, reason: str) -> None:
        missing.append(
            {"rank": rank, "code": code, "name": name or None, "reason": reason}
        )
        errors.append(f"第{rank}名 {name or code}:{reason}")

    for rank, code, row in candidates:
        name = str(row.get("股票简称") or "").strip()
        if code not in frames:
            record_missing(rank, code, name, "代码不支持（北交所/非沪深 A 股）")
            continue
        ret10 = _ret10_of(row)
        try:
            frame = frames[code].result()
        except Exception as exc:  # 单只失败不拖垮整组
            record_missing(rank, code, name, f"日线失败 {type(exc).__name__}")
            continue
        item = build_item(code, name, ret10, frame, expected_date=as_of)
        if not item:
            record_missing(rank, code, name, "当日日线缺失")
            continue
        item["rank"] = rank
        items.append(item)

    for rank in range(len(candidates) + 1, top + 1):
        record_missing(rank, "", "", "问财未返回")
    if as_of != today:
        session = f"非当日（数据日 {as_of}）"
    elif now.hour < 15:
        session = "盘中"
    else:
        session = "收盘"

    summary = summarize(
        items,
        theme=theme,
        session=session,
        planned=top,
        missing=missing,
    )
    return {
        "theme": theme,
        "query": query,
        "as_of": as_of,
        "observed_at": now.isoformat(timespec="seconds"),
        "session": session,
        "top": top,
        "planned": top,
        "returned": len(candidates),
        "valid": len(items),
        "missing": missing,
        "leaders": items,
        "summary": summary,
        "data_granularity": "daily_ohlc",
        "errors": errors,
        "notes": [
            "龙头 = 近 10 日涨幅前 N 的题材股，由问财现取；日线来自新浪，非逐笔分时。",
            "走弱信号只看“龙头当涨不涨/冲高回落/触板开板”，为日线近似，不是分时确认；与收盘 breadth 是两套口径，收盘宽度高不能否定日线负反馈。",
            "score / stage 为规则标签，不是概率或交易建议；触板与开板由日线推算，opened_limit_approx=True，阈值按 10/20/30cm 近似。",
            "缺失按问财原始名次记录；原第一名缺失时不提升第二名，扩散失败率仍按计划人数计算。",
        ],
    }
