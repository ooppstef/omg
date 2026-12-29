"""用当日冻结的成员与状态，分别验证题材涨跌和高位股风险。"""

from __future__ import annotations

import json
from collections import defaultdict
from itertools import groupby

from stocks.insight import config, labels, store

PRIOR_WEIGHT = 5.0
HIGH_LOSS = "high_loss"


def _observations(conn, prices, *, since=None):
    """只用信号日实际入选的成员，按同一条前复权序列的两个端点计算。"""
    for day in prices.index:
        if since and day < since:
            continue
        members = defaultdict(list)
        for member in store.load_theme_members(conn, day):
            members[member["theme_id"]].append(member["code"])
        if not members:
            continue
        high = defaultdict(set)
        for stock in store.load_high_stocks(conn, day):
            high[stock["theme_id"]].add(stock["code"])
        for theme_id, codes in members.items():
            for h in config.HORIZONS:
                end, values = labels.changes(prices, day, codes, h)
                if end is None:
                    continue
                ret = round(float(values.mean()), 4) if labels.covered(len(values), len(codes)) else None
                losses = []
                if h == 1:
                    losses = [
                        int(round(float(values[code]), 4) <= config.LOSS_PCT)
                        for code in sorted(high[theme_id]) if code in values
                    ]
                if ret is not None or losses:
                    yield day, theme_id, h, end, ret, losses


def settle(conn, prices, trade_date: str, since: str) -> None:
    """以到期日为准固化结果，落榜、换成员和行情窗口滚动均不改变既有样本。"""
    conn.execute("DELETE FROM outcome WHERE trade_date = ?", (trade_date,))
    conn.executemany(
        "INSERT OR IGNORE INTO outcome(trade_date, theme_id, horizon, end_date, ret, high_loss) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        [(day, tid, h, end, ret, json.dumps(losses))
         for day, tid, h, end, ret, losses in _observations(conn, prices, since=since)],
    )


def build_panel(conn, quotes=None, end_date: str | None = None) -> list[dict]:
    """截止日同时约束信号和结果。未到期、成员缺失或行情不足都不算失败。"""
    results = {
        (r["trade_date"], r["theme_id"], r["horizon"]):
            (r["end_date"], r["ret"], json.loads(r["high_loss"]))
        for r in conn.execute(
            "SELECT * FROM outcome WHERE end_date <= ?", (end_date or "9999-12-31",)
        )
    }
    if quotes is not None:
        for day, tid, h, end, ret, losses in _observations(conn, labels.close_matrix(quotes, end_date)):
            results.setdefault((day, tid, h), (end, ret, losses))
    panel = []
    for row in conn.execute(
        "SELECT d.trade_date, d.theme_id, s.state, s.score FROM theme_daily d "
        "JOIN theme_state s USING(trade_date, theme_id) WHERE d.trade_date <= ? AND s.rule_version = ? "
        "ORDER BY d.trade_date, d.theme_id", (end_date or "9999-12-31", config.RULE_VERSION)
    ):
        item = dict(row)
        for h in config.HORIZONS:
            end, ret, losses = results.get((row["trade_date"], row["theme_id"], h), (None, None, []))
            item[f"end_{h}"] = end
            item[f"fwd_{h}"] = ret
            item[f"up_{h}"] = labels.up_label(ret)
            if h == 1:
                item["high_loss"] = losses
        panel.append(item)
    return panel


def evaluate_states(panel: list[dict]) -> dict:
    """按状态展示已到期的实际分母。重叠题材的观察数与不同交易日数分列。"""
    groups = defaultdict(list)
    for row in panel:
        groups[row["state"]].append(row)
    result = {}
    for state, rows in groups.items():
        losses = [loss for row in rows for loss in row.get("high_loss", [])]
        item = {
            "n": len(rows),
            "high_n": len(losses),
            "high_loss_rate": round(sum(losses) / len(losses), 4) if losses else None,
            "high_days": len({r["trade_date"] for r in rows if r.get("high_loss")}),
        }
        for h in config.HORIZONS:
            valid = [r for r in rows if r.get(f"fwd_{h}") is not None]
            values = [r[f"fwd_{h}"] for r in valid]
            n = len(values)
            item[f"n_{h}"] = n
            item[f"days_{h}"] = len({r["trade_date"] for r in valid if r.get("trade_date")})
            item[f"up_rate_{h}"] = round(sum(v > 0 for v in values) / n, 4) if n else None
            item[f"mean_ret_{h}"] = round(sum(values) / n, 4) if n else None
        result[state] = item
    return result


def events(panel, target):
    """每条记录依次为信号日、兑现日、状态和结果。高位股一股一日一票。"""
    high = target == HIGH_LOSS
    horizon = 1 if high else target
    for row in panel:
        outcomes = row["high_loss"] if high else [row[f"up_{horizon}"]]
        for outcome in outcomes:
            if outcome is not None:
                yield row["trade_date"], row[f"end_{horizon}"], row["state"], outcome


def evaluate_alerts(panel) -> dict:
    """只核对次日有收盘价的高位股，统计预警和确认覆盖了多少次大面。"""
    warned, other = [], []
    for _, _, state, loss in events(panel, HIGH_LOSS):
        group = warned if state in (config.STATE_WARN, config.STATE_CONFIRM) else other
        group.append(loss)
    hits, missed = sum(warned), sum(other)
    return {
        "observed": len(warned) + len(other),
        "alerted": len(warned),
        "caught_losses": hits,
        "missed_losses": missed,
        "recall": round(hits / (hits + missed), 4) if hits + missed else None,
        "alerted_loss_rate": round(hits / len(warned), 4) if warned else None,
        "other_loss_rate": round(missed / len(other), 4) if other else None,
    }


def fit_rates(samples) -> dict:
    """用全部同一目标样本的基准频率收缩各状态频率。"""
    counts = dict.fromkeys(config.RISK_ORDER, 0)
    hits = counts.copy()
    dates = defaultdict(set)
    for day, _, state, outcome in samples:
        counts[state] += 1
        hits[state] += outcome
        dates[state].add(day)
    total = sum(counts.values())
    base = (sum(hits.values()) + 0.5 * PRIOR_WEIGHT) / (total + PRIOR_WEIGHT) if total else None
    rates = {}
    for state, n in counts.items():
        if n:
            # 只有一种状态时，两种预测拥有完全相同的信息，不能因二次收缩虚报增益。
            rate = base if n == total else (hits[state] + base * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
            rates[state] = round(rate, 4)
    return {
        "sample": total,
        "base_rate": round(base, 4) if base is not None else None,
        "counts": counts,
        "days": {state: len(dates[state]) for state in counts},
        "hits": hits,
        "states": rates,
    }


def walk_forward(panel, target) -> dict:
    """收盘后只按已兑现记录拟合，同一批样本对比状态预测与无条件基准的 Brier 分数。"""
    samples = sorted(events(panel, target))
    errors, baseline = [], []
    days = 0
    for day, group in groupby(samples, key=lambda s: s[0]):
        rates = fit_rates(s for s in samples if s[1] <= day)
        before = len(errors)
        for _, _, state, outcome in group:
            if rates["days"][state] < config.MIN_STATE_DAYS:
                continue
            errors.append((rates["states"][state] - outcome) ** 2)
            baseline.append((rates["base_rate"] - outcome) ** 2)
        days += int(len(errors) > before)
    n = len(errors)
    return {
        "matured": len(samples),
        "n": n,
        "days": days,
        "brier": round(sum(errors) / n, 6) if n else None,
        "baseline_brier": round(sum(baseline) / n, 6) if n else None,
        "brier_improvement": round((sum(baseline) - sum(errors)) / n, 6) if n else None,
    }


def evaluate(conn, quotes, end_date: str | None = None) -> dict:
    panel = build_panel(conn, quotes, end_date)
    return {
        "rule_version": config.RULE_VERSION,
        "panel_size": len(panel),
        "high_alerts": evaluate_alerts(panel),
        "states": evaluate_states(panel),
        "walk_forward": {
            str(target): walk_forward(panel, target)
            for target in (HIGH_LOSS, *config.HORIZONS)
        },
    }
