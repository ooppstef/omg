import re
from enum import Enum
import stocks.db as db
import stocks.list_parser as list_parser
import stocks.market as market


class ListType(Enum):
    WATCH = "自选"
    NOTICE = "查看"


def get_stock_list(list_type: ListType):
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
    stocks = get_stock_list(list_type)
    stock_codes = [stock.code for stock in stocks]
    data_list = market.get_market_current_price(stock_codes)
    if print_result:
        for item in data_list:
            print(item)
    return data_list


def get_watch_list_current_price(print_result=True):
    return get_stock_list_current_price(ListType.WATCH, print_result)
