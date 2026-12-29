"""题材退潮规则与预测参数。

阈值集中在这里，回测校准后只需改这一处并同步 RULE_VERSION。
"""

from __future__ import annotations

RULE_VERSION = "theme_ebb_v2"

# 当日与远期收益都要求足够的有效成员。
MIN_MEMBERS = 3
MIN_COVERAGE = 0.80
HIGH_BOARDS = 3
LOSS_PCT = -5.0

# 上线前的展示下限，按不同信号日计数，不代表统计显著。
MIN_STATE_DAYS = 20

# 退潮判定阈值。
BREADTH_WEAK = 0.40
ZHABAN_HIGH = 0.40
BIG_LOSS_HIGH = 0.30
EXCESS_NEGATIVE = 0.0
AMOUNT_SHARE_FALL = -0.10
WARN_MIN_SUPPORT = 2
CONFIRM_EXTREME_PREMIUM = LOSS_PCT
CONFIRM_EXTREME_BIG_LOSS = 0.50
RECOVER_BREADTH = 0.50
RECOVER_ZHABAN = 0.35

# 绝对涨跌概率预测周期（交易日）。
HORIZONS = (1, 3, 5)

# 退潮状态。
STATE_NORMAL = "normal"
STATE_WARN = "warn"
STATE_CONFIRM = "confirm"
STATE_RECOVER = "recover"
RISK_ORDER = (STATE_CONFIRM, STATE_WARN, STATE_RECOVER, STATE_NORMAL)

STATE_LABELS = {
    STATE_NORMAL: "未触发预警",
    STATE_WARN: "退潮预警",
    STATE_CONFIRM: "退潮确认",
    STATE_RECOVER: "修复观察",
}

ACTION_HINTS = {
    STATE_NORMAL: "正常跟踪",
    STATE_WARN: "不追高，观察承接",
    STATE_CONFIRM: "回避高位连板，等修复",
    STATE_RECOVER: "修复观察，等确认",
}
