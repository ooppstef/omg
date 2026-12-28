"""行情 tools 包装与 OpenAI function schema。"""

from __future__ import annotations

import contextlib
import copy
import datetime
import io
import json
import math
import threading
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from stocks import review_data
from stocks.review_data import shared
from stocks.ai import search as ai_search
from stocks.util import env_int, finite_float

_STDOUT_LOCK = threading.Lock()
_TZ = ZoneInfo("Asia/Shanghai")


def _jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(x) for x in obj]
    try:
        import numpy as np

        if isinstance(obj, np.generic):
            return _jsonable(obj.item())
    except Exception:
        pass
    try:
        import pandas as pd

        if obj is pd.NA or obj is pd.NaT:
            return None
    except Exception:
        pass
    if hasattr(obj, "isoformat"):
        try:
            return obj.isoformat()
        except Exception:
            pass
    # StockCurrentPrice 等简单对象
    if all(hasattr(obj, a) for a in ("code", "name", "price", "change_percent")):
        return {
            "code": obj.code,
            "name": obj.name,
            "price": _jsonable(obj.price),
            "change_percent": _jsonable(obj.change_percent),
            "amount": _jsonable(getattr(obj, "amount", None)),
            "as_of": _jsonable(getattr(obj, "as_of", None)),
            **({"market": obj.market} if getattr(obj, "market", None) else {}),
        }
    try:
        import pandas as pd

        if isinstance(obj, (pd.DataFrame, pd.Series)):
            return None
    except Exception:
        pass
    return str(obj)


def _ok(data: Any) -> dict:
    return {"ok": True, "data": _jsonable(data), "error": None}


def _err(msg: str) -> dict:
    return {"ok": False, "data": None, "error": str(msg)}


def _int_arg(args: dict, name: str, default: int, maximum: int) -> int:
    raw = args.get(name)
    if raw is None:
        value = default
    elif isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{name} 必须是整数")
    else:
        value = raw
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} 必须在 1..{maximum} 之间")
    return value


def _bool_arg(args: dict, name: str, default: bool = False) -> bool:
    raw = args.get(name)
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ValueError(f"{name} 必须是布尔值")
    return raw


# 并行 tool 批次外层已重定向 stdout 时，内层 _quiet 跳过，避免锁串行化
_BATCH_QUIET = 0


@contextlib.contextmanager
def quiet_batch():
    """整批并行 tool 共用一次 stdout/stderr 重定向，使内层 _quiet 不再抢锁。"""
    global _BATCH_QUIET
    buf = io.StringIO()
    with (
        _STDOUT_LOCK,
        contextlib.redirect_stdout(buf),
        contextlib.redirect_stderr(buf),
    ):
        _BATCH_QUIET += 1
        try:
            yield
        finally:
            _BATCH_QUIET -= 1


@contextlib.contextmanager
def _quiet():
    """工具执行时吞掉模块输出，避免刷屏 REPL。"""
    if _BATCH_QUIET > 0:
        yield
        return
    buf = io.StringIO()
    with (
        _STDOUT_LOCK,
        contextlib.redirect_stdout(buf),
        contextlib.redirect_stderr(buf),
    ):
        yield


def _market_args(name: str, args: dict) -> dict:
    """先校验并补齐行情参数，执行与缓存共用同一份默认值。"""
    if name == "mood":
        from stocks import mood

        return {"days": _int_arg(args, "days", env_int("OMG_MOOD_DAYS", mood.DEFAULT_DAYS), 30)}
    if name == "style":
        from stocks import style

        return {"days": _int_arg(args, "days", env_int("OMG_STYLE_DAYS", style.DEFAULT_DAYS), 30)}
    if name == "rot":
        return {
            "days": _int_arg(args, "days", 5, 30),
            "top_concepts": _int_arg(args, "top_concepts", 10, 30),
            "top_stocks": _int_arg(args, "top_stocks", 5, 10),
        }
    if name == "hot":
        return {"days": _int_arg(args, "days", 10, 30), "top": _int_arg(args, "top", 10, 30)}
    if name == "crowd":
        return {"top": _int_arg(args, "top", 15, 50)}
    if name == "strength":
        from stocks import strength

        return dict(
            top_concepts=_int_arg(
                args, "top_concepts", strength.DEFAULT_TOP_CONCEPTS, strength.MAX_TOP_BOARDS
            ),
            top_industries=_int_arg(
                args,
                "top_industries",
                strength.DEFAULT_TOP_INDUSTRIES,
                strength.MAX_TOP_BOARDS,
            ),
            max_stocks=_int_arg(
                args, "max_stocks", strength.DEFAULT_MAX_STOCKS, strength.MAX_STOCKS_LIMIT
            ),
            max_candidates=_int_arg(
                args,
                "max_candidates",
                strength.DEFAULT_MAX_CANDIDATES,
                strength.MAX_CANDIDATES_LIMIT,
            ),
        )
    return args


def _tool_mood(args: dict) -> dict:
    import stocks.mood as mood
    from stocks import review_limit_up
    from stocks.quote import is_valid_trade_row

    with _quiet():
        data = mood.analyze(**args)
    if not data:
        return _err("无可用情绪数据")
    payload = []
    for row in data:
        item = dict(row)
        pools = item.pop("pools", None)
        if pools and row is data[-1]:
            # 只传最近一期的封单和代表股，不把多日四池交给模型。
            limit_ups = [s for s in pools.get("zt", []) if is_valid_trade_row(s) and s.get("代码")]
            item["seal_amounts"] = {
                str(stock["代码"]): amount
                for stock in limit_ups
                if (amount := finite_float(stock.get("封板资金"))) is not None and amount >= 0
            }
            item["limit_up_review"] = review_limit_up.select(limit_ups)
        if pools and pools.get("errors"):
            item["errors"] = item.get("errors", []) + pools["errors"]
        payload.append(item)
    return _ok(payload)


def _tool_style(args: dict) -> dict:
    import stocks.style as style

    with _quiet():
        result = style.analyze(**args)
    feat = dict(result.get("features") or {})
    feat.pop("frame", None)
    payload = {
        "as_of": result.get("as_of"),
        "state": result.get("state"),
        "reasons": result.get("reasons"),
        "trend": result.get("trend"),
        "features": feat,
    }
    if not feat.get("ok"):
        return _err("风格数据不足或拉取失败")
    return _ok(payload)


def _tool_rot(args: dict) -> dict:
    import stocks.rot as rot

    with _quiet():
        data = rot.analyze(**args)
    if not data or not any(data.values()):
        return _err("轮动分析失败或无数据")
    return _ok(data)


def _tool_crowd(args: dict) -> dict:
    import stocks.crowd as crowd

    with _quiet():
        data = crowd.scan_concept_crowding(**args)
    if not data:
        return _err("无可用拥挤度数据")
    return _ok(data)


def _tool_etf(args: dict) -> dict:
    import stocks.etf as etf

    with _quiet():
        data = etf.scan_etf_states()
    if not data:
        return _err("无可用 ETF 状态数据")
    return _ok(data)


def _tool_hot(args: dict) -> dict:
    import stocks.ana as ana

    days, top = args["days"], args["top"]
    with _quiet():
        limit = max(15, top) if review_data.active() else top
        data = shared(ana.concept_strength_top10, days=days, top=limit, print_result=False)
        if data and limit > top:
            data = {day: rows[:top] for day, rows in data.items()}
    if not data:
        return _err("热点强度计算失败或无数据")
    return _ok(data)


def _tool_strength(args: dict) -> dict:
    import stocks.strength as strength

    with _quiet():
        data = strength.analyze(**args)
    if not data:
        return _err("近期强势取证失败：板块与个股均无数据")
    return _ok(data)


def _tool_leaders(args: dict) -> dict:
    import stocks.leaders as leaders

    theme = str(args.get("theme") or leaders.DEFAULT_THEME).strip()
    top = _int_arg(args, "top", leaders.DEFAULT_TOP, leaders.MAX_TOP)
    with _quiet():
        data = leaders.analyze(theme=theme, top=top)
    # 问财名单已取得而日线全部缺失时，仍需保留原始名次和逐条缺口。
    return _ok(data)


def _watch_inputs():
    """本轮固定名单，补查时沿用已成功的报价。"""
    from stocks import ths_sync, watch_list
    from stocks.universe import market_prefix

    symbols = ths_sync.fetch_self_stocks()
    source = "同花顺 · 我的自选"
    errors = []
    if symbols is None:
        source = "my_list.txt · # 自选"
        symbols = []
        for stock in watch_list.get_stock_list(watch_list.ListType.WATCH):
            try:
                market = stock.exchange or market_prefix(stock.code).upper()
            except ValueError as exc:
                errors.append(str(exc))
                continue
            symbols.append(f"{stock.code}.{market}")
    return {"source": source, "symbols": symbols, "quotes": {}, "errors": errors}


def _review_watchlist() -> dict:
    """指数摘要和逐票分析共用同一份自选快照。"""
    from stocks import ths_quotes

    watch = shared(_watch_inputs)
    symbols, quotes = watch["symbols"], watch["quotes"]
    missing = [symbol for symbol in symbols if symbol not in quotes]
    if missing:
        quotes.update(ths_quotes.quotes(missing))
    stocks, others, errors = [], {}, list(watch["errors"])
    for symbol in symbols:
        market = symbol.rpartition(".")[2]
        row = quotes.get(symbol, {})
        if row.get("price") is None:
            errors.append(f"{symbol} 行情缺失")
            quotes.pop(symbol, None)
        if market in ths_quotes.STOCK_PREFIXES:
            stocks.append(ths_quotes.stock_price(symbol, row))
        else:
            others[symbol] = row or None
    return {
        "watch_source": watch["source"],
        "quote_source": "腾讯行情",
        "watchlist": stocks,
        "other_instruments": others,
        "errors": errors,
    }


def _index_snapshot() -> dict:
    """日复盘的指数和成交额共用快照，缺少的指数逐个走原行情接口。"""
    from concurrent.futures import ThreadPoolExecutor

    import stocks.market as market

    indexes = [
        ("000001", "上证指数"),
        ("399001", "深证成指"),
        ("399006", "创业板指"),
    ]
    quotes, close = {}, None
    if review_data.active():
        try:
            quotes, close = market.review_index_quotes()
        except (OSError, ValueError, TypeError, KeyError):
            # 行情请求或解析失败时，仍可逐个查询指数和保留自选。
            pass
        if not close:
            review_data.mark_stale(_index_snapshot)

    def fetch_index(item):
        try:
            row = quotes.get(item[0]) or shared(market.get_index_current_price, *item)
            return (row, None) if row is not None else (None, f"{item[1]}: 无数据")
        except Exception as e:
            return None, f"{item[1]}: {e}"

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(fetch_index, indexes))
    return {
        "indexes": [row for row, _ in results if row is not None],
        "errors": [error for _, error in results if error],
        "sh_sz_close": close,
    }


def _tool_list(_args: dict) -> dict:
    import stocks.watch_list as watch_list

    with _quiet():
        snapshot = shared(_index_snapshot)
        index_rows = snapshot["indexes"]
        errors = list(snapshot["errors"])
        try:
            if review_data.active():
                watch = shared(_review_watchlist)
                errors.extend(watch.get("errors", []))
            else:
                watch = {"watchlist": watch_list.get_watch_list_current_price(print_result=False) or []}
        except Exception as e:
            errors.append(f"自选行情: {e}")
            watch = {"watchlist": []}
    if not index_rows and not watch["watchlist"] and not watch.get("watch_source"):
        detail = "；".join(errors)
        return _err(f"主要指数与自选行情均获取失败{f'：{detail}' if detail else ''}")
    source_dates = sorted(
        {
            str(value)[:10]
            for row in [*index_rows, *watch["watchlist"]]
            if (value := getattr(row, "as_of", None)) is not None
        }
    )
    return _ok(
        {
            "as_of": source_dates[0] if len(source_dates) == 1 else None,
            "as_of_dates": source_dates,
            "observed_at": datetime.datetime.now(_TZ).isoformat(timespec="seconds"),
            "indexes": index_rows,
            **({"sh_sz_close": snapshot["sh_sz_close"]} if review_data.active() else {}),
            **watch,
            "errors": errors,
        }
    )


def _tool_web_search(args: dict) -> dict:
    query = args.get("query") or ""
    max_results = args.get("max_results")
    try:
        data = ai_search.web_search(query, max_results=max_results)
    except Exception as e:
        return _err(str(e))
    return _ok(data)


def _tool_rank(args: dict) -> dict:
    import stocks.rank as rank

    gainers = _int_arg(args, "gainers", rank.DEFAULT_GAINERS, rank.MAX_GAINERS)
    losers = _int_arg(args, "losers", rank.DEFAULT_LOSERS, rank.MAX_LOSERS)
    with _quiet():
        data = rank.analyze(gainers=gainers, losers=losers)
    if not data or (not data.get("gainers") and not data.get("losers")):
        return _err("无可用涨跌幅榜数据")
    return _ok(data)


def _tool_watch_advice(args: dict) -> dict:
    import stocks.watch_advice as watch_advice

    # 默认跳过板面重拉：日复盘应已调 mood/style/rot/hot/crowd/etf，避免双重全量扫描
    skip_board = _bool_arg(args, "skip_board", default=True)
    kwargs = {"skip_board": skip_board}
    watch = None
    if review_data.active():
        watch = shared(_review_watchlist)
        kwargs["watch_rows"] = watch["watchlist"]
        # 与 hot 共享同一榜单，也让同进程内再次复盘命中 15 名的短缓存。
        kwargs["hot_data"] = call("hot", {"top": 15})["data"]
    with _quiet():
        if watch is not None:
            snapshot = shared(_index_snapshot)
            kwargs["index_rows"] = snapshot["indexes"]
        data = watch_advice.analyze(**kwargs)
    if data is None:
        return _err("自选取证失败")
    if watch is not None:
        data["watch_source"] = watch["watch_source"]
        data["quote_source"] = watch["quote_source"]
        data.setdefault("errors", []).extend(snapshot["errors"])
    # 空自选也返回 ok，由模型在「自选操作建议」写明缺口
    return _ok(data)


def _tool_theme(args: dict) -> dict:
    import stocks.theme as theme

    mode = str(args.get("mode") or "all").strip().lower()
    if mode not in {"all", "today", "recent", "themes", "stocks", "style"}:
        raise ValueError("mode 仅支持 all/today/recent/themes/stocks/style")
    top = None
    if mode in {"themes", "stocks"}:
        default = (
            theme.DEFAULT_THEME_COUNT if mode == "themes" else theme.DEFAULT_STOCK_COUNT
        )
        maximum = theme.MAX_THEME_COUNT if mode == "themes" else theme.MAX_STOCK_COUNT
        top = _int_arg(args, "top", default, maximum)
    with _quiet():
        if mode == "today":
            data: Any = {"today": theme.today_opportunity()}
        elif mode == "recent":
            data = {"recent": theme.recent_hot()}
        elif mode == "themes":
            data = theme.hot_themes(page_size=top)
        elif mode == "stocks":
            data = theme.hot_stocks(page_size=top)
        elif mode == "style":
            data = theme.market_style()
        else:
            data = {}
            errors: list[str] = []

            def load(key: str, fetch) -> None:
                try:
                    data[key] = fetch()
                except Exception as exc:  # 单节失败不拖垮其余来源
                    errors.append(f"{key}: {exc}")

            load("today", theme.today_opportunity)
            load("recent", theme.recent_hot)
            load(
                "themes",
                lambda: theme.hot_themes(page_size=theme.DEFAULT_THEME_COUNT)[
                    "rows"
                ],
            )
            load(
                "stocks",
                lambda: theme.hot_stocks(page_size=theme.DEFAULT_STOCK_COUNT)[
                    "rows"
                ],
            )
            if not data:
                return _err("题材库全部来源失败：" + "；".join(errors))
            if errors:
                data["errors"] = errors
    return _ok(data)


def _tool_wencai(args: dict) -> dict:
    import stocks.wencai as wencai

    question = str(args.get("question") or "").strip()
    if not question:
        return _err("question 不能为空")
    page = _int_arg(args, "page", 1, 50)
    perpage = _int_arg(args, "perpage", wencai.MAX_PERPAGE, wencai.MAX_PERPAGE)
    with _quiet():
        data = wencai.query(question, page=page, perpage=perpage)
    if not data.get("rows") and not data.get("text_answer"):
        return _err("问财未返回可用结果")
    return _ok(data)


_HANDLERS: dict[str, Callable[[dict], dict]] = {
    "mood": _tool_mood,
    "style": _tool_style,
    "rot": _tool_rot,
    "crowd": _tool_crowd,
    "etf": _tool_etf,
    "hot": _tool_hot,
    "strength": _tool_strength,
    "leaders": _tool_leaders,
    "list": _tool_list,
    "rank": _tool_rank,
    "theme": _tool_theme,
    "wencai": _tool_wencai,
    "watch_advice": _tool_watch_advice,
    "web_search": _tool_web_search,
}

# 短时缓存只读行情 tools，避免同一轮复盘重复拉数；不能按整日缓存，
# 否则早盘快照会一直冒充收盘数据。
_CACHEABLE_TOOLS = frozenset(
    {"mood", "style", "rot", "crowd", "etf", "hot", "strength", "theme", "wencai"}
)
_DEFAULT_CACHE_TTL_SECONDS = 300
_TOOL_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_TOOL_CACHE_DAY: str | None = None
_TOOL_CACHE_LOCK = threading.Lock()


def _refresh_cache_day(day: str) -> None:
    """仅在持有工具缓存锁时调用，读写两端都按交易时区换日。"""
    global _TOOL_CACHE_DAY
    if _TOOL_CACHE_DAY != day:
        _TOOL_CACHE.clear()
        _TOOL_CACHE_DAY = day


def clear_tool_cache() -> None:
    """测试或跨日强制刷新。"""
    global _TOOL_CACHE_DAY
    with _TOOL_CACHE_LOCK:
        _TOOL_CACHE.clear()
        _TOOL_CACHE_DAY = None


def complete(result: dict) -> bool:
    """只缓存完整成功结果；带 errors 的降级快照不冻住，便于下轮重试。"""
    return bool(result.get("ok")) and not review_data.has_errors(result.get("data"))


def call(name: str, args: dict | None = None) -> dict:
    """执行 tool，统一返回 {ok, data, error}。"""
    handler = _HANDLERS.get(name)
    if handler is None:
        return _err(f"未知 tool: {name}")

    try:
        args = _market_args(name, args or {})
    except Exception as exc:
        return _err(str(exc))

    use_cache = name in _CACHEABLE_TOOLS
    if use_cache:
        from stocks.util import recent_date

        today = recent_date(0)
        key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True, default=str))
        lookup_time = time.monotonic()
        ttl_seconds = env_int(
            "OMG_TOOL_CACHE_TTL_SECONDS",
            _DEFAULT_CACHE_TTL_SECONDS,
        )
        with _TOOL_CACHE_LOCK:
            _refresh_cache_day(today)
            cached = _TOOL_CACHE.get(key)
            if cached is not None:
                stored_at, payload = cached
                if lookup_time - stored_at <= ttl_seconds:
                    review_data.count("工具缓存命中")
                    return copy.deepcopy(payload)
                _TOOL_CACHE.pop(key)

    try:
        result = handler(args)
    except Exception as e:
        return _err(str(e))

    if use_cache and complete(result):
        with _TOOL_CACHE_LOCK:
            now = recent_date(0)
            _refresh_cache_day(now)
            # 慢 handler 跨日：丢弃写入，避免把旧日结果冻进新日桶
            if now == today:
                _TOOL_CACHE[key] = (time.monotonic(), copy.deepcopy(result))
    return result


def schemas() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": "mood",
                "description": "涨停四池的情绪指标、最新一日涨停梯队和代表股封板明细（非预测概率）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "近 N 日趋势，可选",
                            "minimum": 1,
                            "maximum": 30,
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "style",
                "description": "大小盘/科技/红利相对收益的启发式风格标签（非预测）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "近 N 日表格，可选",
                            "minimum": 1,
                            "maximum": 30,
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "rot",
                "description": "基于超额、量能与成分宽度的启发式轮动分组（非预测）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "默认 5",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "top_concepts": {
                            "type": "integer",
                            "description": "默认 10",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "top_stocks": {
                            "type": "integer",
                            "description": "默认 5",
                            "minimum": 1,
                            "maximum": 10,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "crowd",
                "description": "行业交易份额在实际历史区间的分位，附起止日与样本数，仅作拥挤风险参考",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "top": {
                            "type": "integer",
                            "description": "返回前 N，默认 15",
                            "minimum": 1,
                            "maximum": 50,
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "etf",
                "description": "主题 ETF 短/中线状态 + 量比 + 当日 session_path（高开低走/冲高回落等；非收益预测）",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "hot",
                "description": "概念板块启发式强度 Top（超额收益×成交额权重）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "默认 10",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "top": {
                            "type": "integer",
                            "description": "默认 10",
                            "minimum": 1,
                            "maximum": 30,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "strength",
                "description": (
                    "近期强势体检（日复盘主用）：market regime + 主题线强度榜（概念∪行业，按成分股重叠合并，可跨行业抱团）"
                    "+ 个股强度榜（3/5/10/60日涨幅、东财量比 vol_ratio、日线 rel_vol、相对沪深300 超额、日线技术面、剩余空间估算 space、回落性质 pullback、观察倾向 stance）"
                    "+ 底部启动榜 bottom（位置还低 + 当日/3日转强 + 放量 + 启动标志 launch + 东财大单净额代理，字段同个股榜）"
                    "+ 主题线退潮迹象 s_risk / fade_signals。score / turn_score 是同一截面内的分位（0~100），描述性标签非预测概率；"
                    "space.dev3/dev10 按板块参考指数估算偏离（非监管口径），excess3/excess10 始终相对沪深300。"
                    "stance（观察/谨慎/回避/待核实）是规则映射，非建议、不给点位。"
                    "交易日见 quote_trade_date，启动榜日线覆盖见 meta，缺数据不等同条件未达"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "top_concepts": {
                            "type": "integer",
                            "description": "概念强度榜取前 N，默认 8",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "top_industries": {
                            "type": "integer",
                            "description": "行业强度榜取前 N（并入主题线），默认 6",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "max_stocks": {
                            "type": "integer",
                            "description": "个股强度榜条数，默认 12",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "max_candidates": {
                            "type": "integer",
                            "description": "逐只精算日线的候选上限，默认 24；调大更慢",
                            "minimum": 1,
                            "maximum": 60,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "leaders",
                "description": (
                    "主线龙头的日线近似走弱体检（非分时）：问财取近 10 日涨幅前 N 的题材股，"
                    "用新浪日线计算最大涨幅、收盘涨幅和回落 pp，触板开板为近似推断。"
                    "保留问财原始名次和缺失名单，按计划人数计算扩散比例。"
                    "summary.stage 为未触发、龙头走弱预警（日线近似）、龙头走弱确认（日线近似）或数据缺口。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "theme": {
                            "type": "string",
                            "description": "题材名，如 机器人 / 物理AI；默认 机器人",
                        },
                        "top": {
                            "type": "integer",
                            "description": "取近 10 日涨幅前 N 只龙头，默认 10，最大 20",
                            "minimum": 3,
                            "maximum": 20,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list",
                "description": "主要指数与自选股快照；区分各行情数据日期与请求观察时间",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "rank",
                "description": "个股涨跌两端观察截面（按逐股 trade_date 核对，成交额为元，不能据此判断放量/缩量或全市场宽度）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "gainers": {
                            "type": "integer",
                            "description": "涨幅榜条数，默认 50",
                            "minimum": 1,
                            "maximum": 100,
                        },
                        "losers": {
                            "type": "integer",
                            "description": "跌幅榜条数，默认 20",
                            "minimum": 1,
                            "maximum": 50,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "theme",
                "description": (
                    "东财题材库（主题投资）：今日机会（题材+入选理由+关联标的）/ 近期热点 / 热门主题榜（按当日涨幅，含领涨股）/ "
                    "个股风向标（入选原因）/ 市场风格。编辑与热度口径，补充主题研究上下文，非预测；"
                    "all 模式个别来源失败时以 errors 列出，其余照常返回"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "description": "all/today/recent/themes/stocks/style，默认 all",
                            "enum": ["all", "today", "recent", "themes", "stocks", "style"],
                        },
                        "top": {
                            "type": "integer",
                            "description": "themes/stocks 模式的返回条数（themes 默认 20、stocks 默认 10）；all 模式固定 20/10",
                            "minimum": 1,
                            "maximum": 50,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "wencai",
                "description": (
                    "问财（同花顺）自然语言查询：如「今日涨停的股票」「XX概念成分股」「昨日炸板的股票」；"
                    "列名为动态中文列（含涨停原因/几天几板等字段）；count=本页行数、total=命中总数（可能为 null）。"
                    "查证题材成分、连板梯队时优先于 web_search；非投资建议"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "自然语言查询语句"},
                        "page": {
                            "type": "integer",
                            "description": "页码，默认 1",
                            "minimum": 1,
                            "maximum": 50,
                        },
                        "perpage": {
                            "type": "integer",
                            "description": "每页条数，默认 100",
                            "minimum": 1,
                            "maximum": 100,
                        },
                    },
                    "required": ["question"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "watch_advice",
                "description": "自选股逐票取证：默认仅技术全套快照+行业/概念标签（含 rel_vol/vol_stance 量能）；板走势/大盘请用本轮 mood/style/rot/hot/crowd/etf 对齐",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "skip_board": {
                            "type": "boolean",
                            "description": "默认 true。为 false 时额外拉 rot/hot/crowd/etf/情绪风格做板面对齐（很慢，日复盘勿开）",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "网页搜索（新闻/公告等外部信息）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜索关键词"},
                        "max_results": {
                            "type": "integer",
                            "description": "条数上限，可选",
                            "minimum": 1,
                            "maximum": 20,
                        },
                    },
                    "required": ["query"],
                },
            },
        },
    ]


def dumps(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))
