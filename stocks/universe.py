"""Shared stock-universe definitions."""

GROWTH_BOARD_CODE_PREFIXES = ("300", "301", "302", "688", "689")

A_SHARE_CODE_PREFIXES = (
    "600",
    "601",
    "603",
    "605",
    "000",
    "001",
    "002",
    "003",
    *GROWTH_BOARD_CODE_PREFIXES,
)


def market_prefix(code: str) -> str:
    """沪、深、北证券的行情市场前缀。"""
    c = str(code).strip()
    if len(c) != 6 or not c.isdigit():
        raise ValueError(f"不支持的股票代码: {code}（应为6位数字代码）")
    if c.startswith(("920", "4", "8")):
        return "bj"
    if c.startswith(("5", "6", "900")):
        return "sh"
    if c.startswith(("0", "2", "3")):
        return "sz"
    raise ValueError(f"不支持的股票代码: {code}（无法确定市场）")
