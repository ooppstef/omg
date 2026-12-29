"""题材级退潮状态机：只用题材内部与相对基准指标。"""

from __future__ import annotations

from stocks.insight import config
from stocks.util import finite_float


def _fmt(value, suffix="%") -> str:
    number = finite_float(value)
    return "—" if number is None else f"{number:+.2f}{suffix}"


def _support_signals(metrics: dict) -> list[str]:
    signals: list[str] = []
    up_ratio = finite_float(metrics.get("up_ratio"))
    if up_ratio is not None and up_ratio < config.BREADTH_WEAK:
        signals.append(f"成员上涨占比 {up_ratio * 100:.0f}%")
    zhaban = finite_float(metrics.get("zhaban_rate"))
    if zhaban is not None and zhaban > config.ZHABAN_HIGH:
        signals.append(f"炸板率 {zhaban * 100:.0f}%")
    big_loss = finite_float(metrics.get("big_loss_rate"))
    if big_loss is not None and big_loss > config.BIG_LOSS_HIGH:
        signals.append(f"大面率 {big_loss * 100:.0f}%")
    leader_status = metrics.get("leader_status")
    if leader_status in {"断板", "大面"}:
        signals.append(f"昨最高板{leader_status}")
    elif metrics.get("leader_fade"):
        signals.append("昨最高板冲高回落")
    excess5 = finite_float(metrics.get("excess5"))
    if excess5 is not None and excess5 < config.EXCESS_NEGATIVE:
        signals.append(f"5日超额 {excess5:+.2f}pp")
    share_chg = finite_float(metrics.get("amount_share_chg"))
    if share_chg is not None and share_chg < config.AMOUNT_SHARE_FALL:
        signals.append(f"成交占比回落 {share_chg * 100:.0f}%")
    return signals


def evaluate(
    metrics: dict,
    *,
    prev_state: str | None = None,
) -> dict:
    """按题材内部指标判定正常 / 预警 / 确认 / 修复观察。"""
    premium = finite_float(metrics.get("premium_median"))
    lianban = finite_float(metrics.get("lianban_premium_median"))
    core_negative = (
        (premium is not None and premium < 0)
        or (lianban is not None and lianban < 0)
    )
    supports = _support_signals(metrics)
    support_count = len(supports)
    score = round((support_count + (1 if core_negative else 0)) / 7.0, 4)

    big_loss = finite_float(metrics.get("big_loss_rate"))
    up_ratio = finite_float(metrics.get("up_ratio"))
    zhaban = finite_float(metrics.get("zhaban_rate"))
    weak_breadth = up_ratio is not None and up_ratio < config.BREADTH_WEAK
    # 单股的断板、负溢价和大面可能指向同一事件，不能单独确认整条题材退潮。
    enough = metrics.get("premium_count") != 1 or weak_breadth
    extreme = enough and (
        (premium is not None and premium <= config.CONFIRM_EXTREME_PREMIUM)
        or (big_loss is not None and big_loss >= config.CONFIRM_EXTREME_BIG_LOSS)
    )
    recovered = (
        (premium is not None and premium > 0)
        and (lianban is None or lianban >= 0)
        and (up_ratio is not None and up_ratio >= config.RECOVER_BREADTH)
        and (zhaban is None or zhaban <= config.RECOVER_ZHABAN)
    )

    prior_risk = prev_state in {config.STATE_WARN, config.STATE_CONFIRM, config.STATE_RECOVER}
    warning = enough and core_negative and support_count >= config.WARN_MIN_SUPPORT
    if extreme or (prior_risk and warning):
        state = config.STATE_CONFIRM
    elif prior_risk and recovered:
        state = config.STATE_NORMAL if prev_state == config.STATE_RECOVER else config.STATE_RECOVER
    elif prev_state == config.STATE_CONFIRM:
        state = config.STATE_CONFIRM
    elif warning or prior_risk:
        state = config.STATE_WARN
    else:
        state = config.STATE_NORMAL

    signals = []
    if core_negative or prior_risk or extreme:
        if premium is None:
            signals.append("昨涨停股无有效溢价样本")
        else:
            signals.append(f"昨涨停溢价中位数 {_fmt(premium)}")
        if lianban is not None:
            signals.append(f"连板溢价中位数 {_fmt(lianban)}")
    if prior_risk and not (recovered or warning or extreme):
        signals.append("未满足修复条件，延续风险观察")
    signals.extend(supports)

    invalidation = "昨涨停溢价转正、有连板样本时溢价非负、上涨占比至少 50%、有触板时炸板率不超过 35%"
    return {
        "state": state,
        "score": score,
        "signals": signals,
        "action_hint": config.ACTION_HINTS[state],
        "invalidation": invalidation,
        "rule_version": config.RULE_VERSION,
    }
