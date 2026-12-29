"""按退潮状态分别估计高位股次日大面和题材上涨。冷启动只显示回看频率。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from stocks.insight import backtest, config, store

MODEL_VERSION = "state_rate_v2"
HISTORY_VERSION = "theme_base_rate_v2"
_TZ = ZoneInfo("Asia/Shanghai")


def _fit(conn, quotes, end_date: str | None) -> dict:
    panel = backtest.build_panel(conn, quotes, end_date)
    targets = {
        str(target): backtest.fit_rates(backtest.events(panel, target))
        for target in (backtest.HIGH_LOSS, *config.HORIZONS)
    }
    return {
        "version": MODEL_VERSION,
        "rule_version": config.RULE_VERSION,
        "trained_until": max(
            (row[f"end_{h}"] for row in panel for h in config.HORIZONS if row[f"end_{h}"]),
            default=None,
        ),
        "high_loss": targets.pop(backtest.HIGH_LOSS),
        "horizons": targets,
    }


def train(conn, quotes, end_date: str | None = None) -> dict:
    model = _fit(conn, quotes, end_date)
    if model["trained_until"]:
        store.set_meta(conn, "model", model)
    return model


def load_model(conn, trade_date: str) -> dict | None:
    model = store.get_meta(conn, "model")
    if not isinstance(model, dict) or model.get("version") != MODEL_VERSION or model.get("rule_version") != config.RULE_VERSION:
        return None
    if not model.get("trained_until") or model["trained_until"] > trade_date:
        return None
    return model


def predict_rows(conn, trade_date: str, states: list[dict], model: dict | None = None) -> list[dict]:
    if model is None:
        model = load_model(conn, trade_date)
    if not model or not model.get("trained_until") or model["trained_until"] > trade_date:
        return []
    created_at = datetime.now(_TZ).isoformat(timespec="seconds")
    rows = []
    for state in states:
        name = state["state"]
        for horizon in config.HORIZONS:
            info = model["horizons"].get(str(horizon))
            if not info or info["days"][name] < config.MIN_STATE_DAYS:
                continue
            rows.append({
                "trade_date": trade_date,
                "theme_id": state["theme_id"],
                "horizon": horizon,
                "prob_up": info["states"][name],
                "model_version": MODEL_VERSION,
                "drivers": [
                    f"同状态 {info['counts'][name]} 条 / {info['days'][name]} 日",
                    f"训练至 {model['trained_until']}",
                ],
                "created_at": created_at,
            })
    return rows


def base_rates(prices, members: list[dict], horizons) -> list[dict]:
    """固定当前成员回看，保留市场交易日索引，不能视为历史入选题材的预测。"""
    codes = [m["code"] for m in members]
    pivot = prices.loc[:, prices.columns.intersection(codes)]
    created_at = datetime.now(_TZ).isoformat(timespec="seconds")
    rows = []
    for horizon in horizons:
        forward = (pivot.shift(-horizon) / pivot - 1.0) * 100.0
        counts = forward.count(axis=1)
        valid = (counts >= config.MIN_MEMBERS) & (counts >= len(codes) * config.MIN_COVERAGE)
        series = forward.loc[valid].mean(axis=1).round(4)
        if not series.empty:
            rows.append({
                "horizon": horizon,
                "prob_up": round(float(series.gt(0).mean()), 4),
                "model_version": HISTORY_VERSION,
                "drivers": [f"当前成员回看 {len(series)} 期"],
                "created_at": created_at,
            })
    return rows


def predict(conn, trade_date: str, states: list[dict] | None = None, *,
            prices=None, themes: list[dict] | None = None) -> list[dict]:
    states = states if states is not None else store.load_theme_state(conn, trade_date)
    model = load_model(conn, trade_date) or _fit(conn, None, trade_date)
    rows = predict_rows(conn, trade_date, states, model)
    high = model["high_loss"]
    by_id = {t["theme_id"]: t["members"] for t in themes or []}
    forecast = {(r["theme_id"], r["horizon"]) for r in rows}
    for state in states:
        name, theme_id = state["state"], state["theme_id"]
        count = high["counts"][name]
        days = high["days"][name]
        rate = None
        if count:
            rate = high["states"][name] if days >= config.MIN_STATE_DAYS else high["hits"][name] / count
        conn.execute(
            "UPDATE high_stock SET loss_rate = ?, sample = ?, days = ? WHERE trade_date = ? AND theme_id = ?",
            (rate, count, days, trade_date, theme_id),
        )
        missing = [h for h in config.HORIZONS if (theme_id, h) not in forecast]
        if missing and theme_id in by_id and prices is not None and trade_date in prices.index:
            for row in base_rates(prices, by_id[theme_id], missing):
                rows.append({"trade_date": trade_date, "theme_id": theme_id, **row})
    store.save_predictions(conn, trade_date, rows)
    return rows
