import re
import sys
from enum import Enum

from stocks import list_parser, ths_quotes, ths_sync
from stocks.review_data import shared
from stocks.review_values import format_money
from stocks.universe import market_prefix
from stocks.util import fmt_chg


class ListType(Enum):
    WATCH = "自选"
    NOTICE = "查看"


def get_stock_list(list_type: ListType):
    from stocks import db

    list_data = list_parser.get_section_by_name(list_type.value)
    stocks = []
    pattern_alpha = re.compile(r"^[A-Za-z]+$")
    pattern_numeric = re.compile(r"^(\d+)(?:\.(?:SH|SZ|BJ))?$", re.I)

    for item in list_data:
        if pattern_alpha.match(item):
            stocks.extend(db.search_base_by_short_prefix(item))
        elif match := pattern_numeric.match(item):
            code = match[1]
            stock = db.search_base_by_code(code)
            stocks.append(stock if stock is not None else db.StockBase.init_with_code(code))
        else:
            stocks.extend(db.search_base_by_names_like(item))
    return stocks


def get_stock_list_current_price(list_type: ListType, print_result=True):
    from stocks import market

    stocks = get_stock_list(list_type)
    stock_codes = [stock.code for stock in stocks]
    data_list = market.get_market_current_price(stock_codes)
    if print_result:
        for item in data_list:
            print(item)
    return data_list


def get_watch_list_current_price(print_result=True):
    return get_stock_list_current_price(ListType.WATCH, print_result)


def _watch_inputs():
    symbols = ths_sync.fetch_self_stocks()
    source = "同花顺 · 我的自选"
    errors = []
    if symbols is None:
        source = "my_list.txt · # 自选"
        symbols = []
        for stock in get_stock_list(ListType.WATCH):
            try:
                market = stock.exchange or market_prefix(stock.code).upper()
            except ValueError as exc:
                errors.append(str(exc))
                continue
            symbols.append(f"{stock.code}.{market}")
    return {"source": source, "symbols": symbols, "quotes": {}, "errors": errors}


def snapshot() -> dict:
    """复盘补查时沿用本轮自选名单和已成功的报价。"""
    watch = shared(_watch_inputs)
    quotes = watch["quotes"]
    missing = [symbol for symbol in watch["symbols"] if symbol not in quotes]
    if missing:
        quotes.update(ths_quotes.quotes(missing))
    return watch


def print_watchlist() -> bool:
    try:
        watch = _watch_inputs()
    except ths_sync.THSSyncError as exc:
        print(f"读取同花顺自选失败：{exc}", file=sys.stderr)
        return False

    for error in watch["errors"]:
        print(error, file=sys.stderr)
    symbols = watch["symbols"]
    if not symbols and watch["errors"]:
        return False

    quotes = ths_quotes.quotes([*ths_quotes.INDEXES, *symbols])
    print("   ".join(
        f"{label}:{fmt_chg(quotes.get(symbol, {}).get('pct'))}"
        for symbol, label in ths_quotes.INDEX_LABELS.items()
    ))
    if not symbols:
        print(f'{watch["source"]} · 自选为空')
        return True

    print()
    print("代码           现价       涨跌幅     名称")
    for symbol in symbols:
        row = quotes.get(symbol, {})
        price = row.get("price")
        digits = 3 if symbol.endswith("ETF") else 2
        price_text = f"{price:.{digits}f}" if price is not None else "-"
        line = f"{symbol:<14} {price_text:<10} {fmt_chg(row.get('pct')):<9}  {row.get('name') or '-'}"
        if seal := row.get("seal_amount"):
            line += f"  封单约 {format_money(seal)}"
        print(line)
    return True
