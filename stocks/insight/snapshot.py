"""每日快照：题材成员、因子、退潮状态、RPS 与预测。"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from stocks.insight import backtest, config, ebb, factors, labels, predict, rps, store, themes as themes_mod
from stocks.util import recent_date


def _load_pools(trade_date: str):
    from stocks import mood

    pools = mood.fetch_pools_for_date(trade_date.replace("-", ""))

    def boards(key, column):
        return {
            str(row["代码"]).strip(): mood._board_count(row, column)
            for row in pools.get(key) or [] if row.get("代码")
        }

    today = boards("zt", "连板数")
    previous = boards("prev", "昨日连板数")
    broken = {str(row["代码"]).strip() for row in pools.get("zb") or [] if row.get("代码")}
    return today, previous, broken, pools.get("errors") or []


def _benchmark(trade_date: str, start: str):
    from stocks import index_daily

    series = index_daily.fetch_index_close("000300", start)
    benchmark = factors.benchmark_returns(series, trade_date)
    return {h: pd.Series({trade_date: value}) for h, value in benchmark.items()}


def _high_stocks(today, saved, states):
    # 同一只高位股只记一次，以当日风险最高的关联题材归组。
    names = {t["theme_id"]: t["members"] for t in saved}
    boards = today.set_index("code")["boards"]
    high = boards[boards >= config.HIGH_BOARDS].to_dict()
    result = {}
    for state in sorted(states, key=lambda r: config.RISK_ORDER.index(r["state"])):
        theme_id = state["theme_id"]
        for member in names[theme_id]:
            code = member["code"]
            if code in high and code not in result:
                result[code] = {
                    "code": code, "name": member.get("name") or "", "boards": high[code], "theme_id": theme_id,
                }
    return list(result.values())


def _default_date() -> str:
    from stocks import ths_quotes

    summary = ths_quotes.market_summary()
    if summary and summary.get("as_of"):
        return str(summary["as_of"])[:10]
    return recent_date(0)


def run(
    trade_date: str | None = None,
    *,
    conn=None,
    quotes=None,
    themes: list[dict] | None = None,
    strength_data: dict | None = None,
    limit_up_codes: set[str] | None = None,
    zhaban_codes: set[str] | None = None,
    use_pools: bool = True,
) -> dict:
    own_conn = conn is None
    conn = conn or store.connect()
    errors: list[str] = []
    try:
        trade_date = trade_date or _default_date()
        start = (date.fromisoformat(trade_date) - timedelta(days=420)).isoformat()
        if themes is None:
            themes = themes_mod.collect_themes(trade_date=trade_date, strength_data=strength_data)
            if not themes:
                raise RuntimeError("没有同日完整题材成员，跳过洞察")
        # 落榜后仍跟踪到最长预测期。连续跟踪日不重新起算。
        boards = {c for t in themes for c in t["board_codes"]}
        tracked = []
        recent = store.recent_start(conn, trade_date, max(config.HORIZONS))
        for t in store.recent_themes(conn, recent, trade_date):
            if not boards.intersection(t["board_codes"]):
                tracked.append(t)
                boards.update(t["board_codes"])

        injected = quotes is not None
        live = False
        if quotes is None:
            quotes = factors.load_quotes(start, trade_date)
            if trade_date not in quotes["trade_date"].values:
                live = True
                codes = {m["code"] for t in themes for m in t["members"]}
                codes.update(store.member_codes(conn, recent, trade_date))
                quotes = factors.fetch_member_quotes(sorted(codes), start, trade_date)
        if quotes.empty:
            raise RuntimeError("题材成员日线不可用")

        exact, previous = {}, {}
        if use_pools and limit_up_codes is None and zhaban_codes is None:
            try:
                exact, previous, broken, pool_errors = _load_pools(trade_date)
                errors.extend(pool_errors)
                limit_up_codes = set(exact) or None
                zhaban_codes = broken or None
                if not exact:
                    errors.append("涨停池为空，使用日线近似")
            except Exception as exc:
                errors.append(f"涨停池: {type(exc).__name__}")
        prepared = factors.prepare_quotes(
            quotes, trade_date, limit_up_codes=limit_up_codes, zhaban_codes=zhaban_codes,
            board_counts=exact, previous_boards=previous or None,
        )
        if prepared.empty or trade_date not in prepared["trade_date"].values:
            raise RuntimeError(f"日线未覆盖 {trade_date}")
        dates = sorted(d for d in prepared["trade_date"].unique() if d < trade_date)
        themes = themes + [t for t in tracked if t["trade_date"] in dates[-max(config.HORIZONS):]]
        benchmark = None if injected else _benchmark(trade_date, start)
        if live:
            from stocks import ths_quotes

            market_context = factors.market_context_from_summary(ths_quotes.market_summary(), trade_date)
            # 直连个股前复权日线的成交额可能来自估算，不计算成交占比。
            market = {"total_amount": pd.Series(dtype=float), "ret": benchmark}
        else:
            market = factors.market_stats(prepared, benchmark=benchmark)
            market_context = factors.compute_market_context(quotes, trade_date, prepared=prepared, market=market)

        valid = []
        daily_rows = []
        for theme in themes:
            metrics = factors.compute_theme_metrics(
                trade_date, theme["members"], quotes, prepared=prepared, market=market,
            )
            if metrics is None:
                errors.append(f"{theme['name']} 成员行情覆盖不足")
                continue
            metrics["pool_source"] = "涨停池" if exact and all(exact.values()) else "日线近似"
            valid.append(theme)
            daily_rows.append(metrics)
        if not daily_rows:
            raise RuntimeError("无行情覆盖达标的题材，跳过洞察")

        prior = store.load_theme_state(conn, dates[-1]) if dates else []
        last = {row["theme_id"]: row["state"] for row in prior if row["rule_version"] == config.RULE_VERSION}
        prices = labels.close_matrix(prepared, trade_date)
        with conn:
            for table in ("market_context", "theme_daily", "theme_state", "stock_daily", "prediction"):
                conn.execute(f"DELETE FROM {table} WHERE trade_date = ?", (trade_date,))
            if market_context:
                store.save_market_context(conn, trade_date, market_context)
            saved = store.save_theme_snapshot(conn, trade_date, valid)
            states = []
            for theme, row in zip(saved, daily_rows):
                theme_id = theme["theme_id"]
                row["theme_id"] = theme_id
                state = ebb.evaluate(row, prev_state=last.get(theme_id))
                states.append({"theme_id": theme_id, **state})
            store.save_theme_daily(conn, trade_date, daily_rows)
            rps.apply_theme_rps(conn, trade_date)
            store.save_theme_state(conn, trade_date, states)
            today = prepared.loc[prepared["trade_date"] == trade_date]
            high = _high_stocks(today, saved, states)
            store.save_high_stocks(conn, trade_date, high)
            backtest.settle(conn, prices, trade_date, recent)
            predict.train(conn, None, trade_date)
            predictions = predict.predict(conn, trade_date, states, prices=prices, themes=saved)
            if not live:
                stock_rows = [
                    {"code": code, **values}
                    for code, values in rps.ranks_from_prices(prices).items()
                ]
                store.save_stock_daily(conn, trade_date, stock_rows)

        return {
            "trade_date": trade_date,
            "themes": len(saved),
            "daily": len(daily_rows),
            "states": {row["theme_id"]: row["state"] for row in states},
            "high_stocks": len(high),
            "predictions": sum(p["model_version"] == predict.MODEL_VERSION for p in predictions),
            "history": sum(p["model_version"] == predict.HISTORY_VERSION for p in predictions),
            "errors": errors,
        }
    finally:
        if own_conn:
            conn.close()
