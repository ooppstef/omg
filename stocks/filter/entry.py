"""筛选入口：数据检查 → 更新 → 加载 → 算指标 → 跑策略 → 输出。"""

import stocks.filter.db as filter_db
import stocks.filter.indicator as indicator
from stocks.db import base_names as _get_name_map
from stocks.filter.algo import STRATEGIES


def _build_current_pool(all_data, universe, name_map):
    """按当期名单过滤日线，并返回实际筛选池、展示名称和排除统计。"""
    pool = {}
    display_names = {}
    stats = {"not_current": 0, "st_or_delisted": 0, "unknown": 0}
    for code, df in all_data.items():
        if code not in universe:
            stats["not_current"] += 1
            continue

        # 当期名单名称优先；基础表只用于当期名称为空时的身份补缺。
        name = universe[code] or name_map.get(code)
        if not name:
            stats["unknown"] += 1
            continue
        if filter_db.is_excluded_name(name):
            stats["st_or_delisted"] += 1
            continue

        pool[code] = df
        display_names[code] = name
    return pool, display_names, stats


def run_strategy(key):
    """执行指定策略。"""
    if key not in STRATEGIES:
        print("未知策略")
        return False

    name, func = STRATEGIES[key]
    print(f"\n=== 执行筛选: {name} ===\n")

    try:
        universe = filter_db.get_current_universe()
    except Exception as exc:
        print(f"获取当期股票池失败，筛选中止: {exc}")
        return False
    if not universe:
        print("获取当期股票池失败，筛选中止")
        return False
    codes = [
        code
        for code, stock_name in universe.items()
        if not filter_db.is_excluded_name(stock_name)
    ]
    if not codes:
        print("当期股票池无可筛选股票")
        return False

    print("检查数据...")
    try:
        target_date = filter_db.ensure_data(progress=True, codes=codes)
    except RuntimeError as e:
        print(f"\n数据更新失败，筛选中止: {e}")
        return False
    print("加载日线数据...")
    all_data = filter_db.load_all(min_rows=filter_db.HISTORY_MIN_ROWS, target_date=target_date)
    name_map = _get_name_map() if not all(universe.values()) else {}
    pool, display_names, stats = _build_current_pool(all_data, universe, name_map)

    print(
        f"当期有效名单 {len(codes)} 只，日线可用 {len(all_data)} 只，"
        f"实际筛选池 {len(pool)} 只（排除非当期 {stats['not_current']}，"
        f"ST/退市 {stats['st_or_delisted']}，身份未知 {stats['unknown']}）"
    )
    if not pool:
        print("当期股票池无可用日线")
        return False

    print("筛选中...")
    hits = []
    for code, df in pool.items():
        df = indicator.compute_all(df)
        result = func(code, df)
        if result is not None:
            result.setdefault("code", code)
            if not result.get("name"):
                result["name"] = display_names[code]
            hits.append(result)

    hits.sort(key=lambda x: float(x.get("总分", 0)), reverse=True)

    if not hits:
        print("未筛选到符合条件的股票")
        return True

    print(f"\n命中 {len(hits)} 只，展示 Top 50:\n")
    for line in _glossary_lines():
        print(line)
    print()
    _print_results(hits[:50])
    return True


def _print_results(hits):
    """格式化打印筛选结果。"""
    for i, h in enumerate(hits, 1):
        for line in _result_lines(i, h):
            print(line)


def _glossary_lines():
    """构建结果阅读提示。"""
    return [
        "读法提示:",
        "  - 总分 = 趋势背景 + 回调质量 + 触发确认，表示规则匹配度，不能推断胜率或收益。",
        "  - 命中后趋势分均为 50，排名取决于回调分和触发分。",
        "  - 完整触发/修复入选表示准入路径，标准企稳/高风险修复按原风险条件独立分级。",
        "  - Trend / Pullback / Trigger: 分别对应 趋势 / 回调 / 触发 三段状态机。",
        "  - DIF / DEA / MACD: MACD 三件套，反映短线动量与修复节奏。",
        "  - PPO: 百分比版 MACD，适合横向比较不同价位股票。",
        "  - close_loc: 收盘在当日振幅中的位置，越高表示越接近日内强势收盘。",
        "  - 缩量比: 回调段下跌日均量 / 上升段上涨日均量，越低通常表示抛压越轻。",
        "  - 窄幅企稳: 涨跌幅 -0.5%~+1.5% 且振幅收窄，允许收阴。",
        "  - 小实体横住: 连续3日小实体且未创新低，不判断成交量。",
        "  - 跌势放缓: 当日跌幅较前一日明显收窄或转涨。",
    ]


def _result_lines(index, hit):
    """把候选结果转成更容易阅读的多行文本。"""
    code = hit.get("code", "")
    name = hit.get("name", "")
    pattern = hit.get("形态", "")
    score = hit.get("总分", 0)
    cand_type = hit.get("候选类型", "")
    lead = f"[{pattern}]"
    if cand_type:
        lead = f"[{cand_type}/{pattern}]"

    lines = [f"  {index:>2}. {code} {name:<8s} {lead} 总分:{score}"]

    if all(k in hit for k in ("趋势分", "回调分", "触发分")):
        lines.append(
            "      评分: 趋势/回调/触发 = "
            f"{hit['趋势分']} / {hit['回调分']} / {hit['触发分']}"
        )

    price_parts = []
    for label, col in (
        ("收盘", "close"),
        ("MA10", "MA10"),
        ("MA20", "MA20"),
        ("回撤", "回撤"),
        ("缩量比", "缩量比"),
    ):
        if col in hit:
            price_parts.append(f"{label}:{hit[col]}")
    if price_parts:
        lines.append(f"      价格位置: {' | '.join(price_parts)}")

    momentum_parts = []
    for label, col in (
        ("DIF", "DIF"),
        ("DEA", "DEA"),
        ("MACD柱", "MACD"),
        ("ATR波动", "ATR"),
    ):
        if col in hit:
            momentum_parts.append(f"{label}:{hit[col]}")
    if momentum_parts:
        lines.append(f"      动量确认: {' | '.join(momentum_parts)}")

    notes = []
    if hit.get("触发类型"):
        notes.append(f"触发类型:{hit['触发类型']}")
    if hit.get("未满足关键条件"):
        notes.append(f"未满足关键条件:{hit['未满足关键条件']}")
    if hit.get("风险说明"):
        notes.append(f"风险:{hit['风险说明']}")
    if hit.get("触发说明"):
        notes.append(f"触发:{hit['触发说明']}")
    if notes:
        lines.append(f"      {' | '.join(notes)}")

    return lines
