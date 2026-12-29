"""行情数据清洗基础原语。

etf / crowd / watch_advice 对 adata / akshare / 东财原始输出的日期规范化、
数值清洗存在重复实现；此处收敛纯基础原语，各模块保留自己特有的字段约束
与口径（如 change_pct 恢复、code 过滤、amount/turnover 缺省语义）。
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation

import pandas as pd

from stocks.util import finite_float


def normalize_em_diff(diff) -> list:
    """东财 clist 的 diff 可能是列表，也可能是按序号索引的字典。"""
    if not diff:
        return []
    if isinstance(diff, dict):
        return list(diff.values())
    if isinstance(diff, list):
        return diff
    return []


def parse_date_series(series) -> pd.Series:
    """解析日期序列（errors=coerce），无效日期保留为 NaT 位置。"""
    return pd.to_datetime(series, errors="coerce", format="mixed")


def clean_numeric(series) -> pd.Series:
    """数值化并清除 inf/NaN；不可转数值的变 NaN。"""
    out = pd.to_numeric(series, errors="coerce")
    return out.replace([math.inf, -math.inf], pd.NA)


def close_location(high, low, close) -> float | None:
    """按十进制价格计算收盘位置，避免 0.70 边界被二进制浮点误差漏选。"""
    try:
        h, l, c = (Decimal(str(value)) for value in (high, low, close))
    except (InvalidOperation, ValueError):
        return None
    if not all(value.is_finite() for value in (h, l, c)) or h <= 0 or l <= 0 or h <= l:
        return None
    return float((c - l) / (h - l))


def is_valid_trade_row(row: dict) -> bool:
    """排除停牌占位记录：零成交额、非正价格或近 -100% 的伪行情。"""
    if not isinstance(row, dict):
        return False
    for key in ("成交额", "amount", "最新价", "price", "收盘价", "close"):
        value = finite_float(row.get(key))
        if value is not None and value <= 0:
            return False
    return all(
        value is None or value > -99.9
        for value in (finite_float(row.get("涨跌幅")), finite_float(row.get("change_pct")))
    )
