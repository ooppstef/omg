"""命令行：python -m stocks.insight snapshot|analyze|predict|train|backtest|report。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from stocks.insight import backtest, config, factors, labels, predict, report, snapshot, store


def _dump(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _quotes_for(trade_date: str, *, codes: list[str] | None = None):
    start = (date.fromisoformat(trade_date) - timedelta(days=420)).isoformat()
    quotes = factors.load_quotes(start, trade_date)
    dates = set(quotes["trade_date"].astype(str).str[:10]) if not quotes.empty else set()
    if trade_date not in dates and codes:
        quotes = factors.fetch_member_quotes(codes, start, trade_date)
    return quotes


def _themes_for(conn, trade_date: str) -> list[dict]:
    return [
        {
            "theme_id": int(theme["theme_id"]),
            "members": store.load_theme_members(conn, trade_date, int(theme["theme_id"])),
        }
        for theme in store.load_themes(conn, trade_date)
    ]


def _quotes_for_store(conn, trade_date: str | None):
    latest = conn.execute("SELECT MAX(trade_date) FROM theme_daily").fetchone()[0]
    # 已有快照的窗口直接读取其到期记录，历史验证不依赖当前行情接口。
    if not latest or not trade_date or trade_date <= latest:
        return None
    start = store.recent_start(conn, trade_date, max(config.HORIZONS))
    return _quotes_for(trade_date, codes=store.member_codes(conn, start, trade_date))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="题材洞察与涨跌概率")
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser("snapshot", help="生成每日题材快照、退潮状态与预测")
    snap.add_argument("--date", default=None)
    snap.add_argument("--evidence", type=Path, help="复用本轮日复盘的 strength 数据")
    snap.add_argument("--no-pools", action="store_true")

    analyze = sub.add_parser("analyze", help="查看某日题材退潮状态")
    analyze.add_argument("--date", required=True)

    pred = sub.add_parser("predict", help="生成某日绝对涨跌概率")
    pred.add_argument("--date", required=True)

    train = sub.add_parser("train", help="用历史快照训练状态概率模型")
    train.add_argument("--date", default=None)

    back = sub.add_parser("backtest", help="统计退潮状态对应的未来涨跌表现")
    back.add_argument("--date", default=None)

    rep = sub.add_parser("report", help="输出洞察 HTML section 片段")
    rep.add_argument("--date", required=True)
    rep.add_argument("--output", default=None)

    args = parser.parse_args(argv)
    if args.command == "snapshot":
        strength_data = None
        if args.evidence:
            evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
            strength_data = (evidence.get("strength") or {}).get("data") or {}
        _dump(
            snapshot.run(
                args.date,
                strength_data=strength_data,
                use_pools=not args.no_pools,
            )
        )
        return 0
    if args.command == "analyze":
        with store.connection() as conn:
            states = store.load_theme_state(conn, args.date)
            daily = {int(row["theme_id"]): row for row in store.load_theme_daily(conn, args.date)}
            themes = {int(row["theme_id"]): row for row in store.load_themes(conn, args.date)}
            _dump(
                [
                    {
                        "theme_id": row["theme_id"],
                        "name": (themes.get(int(row["theme_id"])) or {}).get("name"),
                        "state": row["state"],
                        "score": row["score"],
                        "signals": row["signals"],
                        "action_hint": row["action_hint"],
                        "limit_up_count": (daily.get(int(row["theme_id"])) or {}).get("limit_up_count"),
                        "premium_median": (daily.get(int(row["theme_id"])) or {}).get("premium_median"),
                    }
                    for row in states
                ]
            )
        return 0
    if args.command == "predict":
        with store.connection() as conn:
            themes = _themes_for(conn, args.date)
            codes = sorted(
                {str(m["code"]) for theme in themes for m in theme["members"]}
            )
            rows = predict.predict(
                conn,
                args.date,
                prices=labels.close_matrix(_quotes_for(args.date, codes=codes), args.date),
                themes=themes,
            )
            _dump({
                "predictions": sum(r["model_version"] == predict.MODEL_VERSION for r in rows),
                "history": sum(r["model_version"] == predict.HISTORY_VERSION for r in rows),
            })
        return 0
    if args.command == "train":
        with store.connection() as conn:
            quotes = _quotes_for_store(conn, args.date)
            model = predict.train(conn, quotes, args.date)
            if not model["trained_until"]:
                print("历史样本不足：先积累多日 snapshot 后再训练", file=sys.stderr)
                return 1
            _dump(model)
        return 0
    if args.command == "backtest":
        with store.connection() as conn:
            quotes = _quotes_for_store(conn, args.date)
            _dump(backtest.evaluate(conn, quotes, args.date))
        return 0
    if args.command == "report":
        with store.connection() as conn:
            section = report.render_section(conn, args.date)
        if args.output:
            Path(args.output).expanduser().write_text(section, encoding="utf-8")
            print(args.output)
        else:
            print(section)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
