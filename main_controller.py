import argparse
import re
import sys


COMMAND_META = {
    "list": (None, "查看三大指数和自选行情（优先使用同花顺「我的自选」）"),
    "web": (None, "同花顺自选工作台"),
    "chat": (None, "AI 复盘与对话"),
    "init": ("init_data", "初始化本地数据"),
    "hot": ("hot", "热点强度"),
    "rot": ("rot", "板块轮动"),
    "filter": ("filter_menu", "筛选菜单"),
    "crowd": ("crowd", "交易拥挤度"),
    "etf": ("etf", "主题ETF点评"),
    "mood": ("mood", "市场情绪"),
    "style": ("style", "风格结构"),
    "theme": ("theme", "题材库（东财主题投资）"),
}
COMMANDS = tuple(COMMAND_META)


def run_command(command):
    if command == "list":
        from stocks.watch_list import print_watchlist

        return print_watchlist()

    if command == "web":
        try:
            from stocks.ths_web import main as web_main
        except ModuleNotFoundError as exc:
            if exc.name in {"flask", "werkzeug"}:
                raise SystemExit("请先安装可选依赖：pip install -e '.[ths]'") from exc
            raise
        return web_main()

    import stocks.main as stocks

    handler_name = COMMAND_META[command][0]
    return getattr(stocks, handler_name)()


def _run_chat(argv):
    parser = argparse.ArgumentParser(
        prog="omg chat",
        description="AI 多轮对话（可加载内置或项目目录下的 SKILL.md）",
    )
    parser.add_argument(
        "--research",
        action="store_true",
        help="research 模式（多步取证）",
    )
    parser.add_argument(
        "--skill",
        metavar="NAME",
        help="启用 skill（如 omg-daily-review）；也可用 --list-skills 查看",
    )
    parser.add_argument(
        "--list-skills",
        action="store_true",
        help="列出可用 skill 后退出",
    )
    parser.add_argument("prompt", nargs="*", help="首问（可选）")

    research = False
    skill = None
    list_skills = False
    prompt = []
    parse_options = True
    tokens = list(argv)
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if parse_options and token == "--":
            parse_options = False
        elif parse_options and token == "--research":
            research = True
        elif parse_options and token == "--list-skills":
            list_skills = True
        elif parse_options and token == "--skill":
            if i + 1 >= len(tokens) or tokens[i + 1].startswith("-"):
                parser.error("--skill 需要名称，例如 --skill omg-daily-review")
            skill = tokens[i + 1]
            i += 1
        elif parse_options and token.startswith("--skill="):
            skill = token.split("=", 1)[1].strip() or None
            if not skill:
                parser.error("--skill 需要名称")
        elif parse_options and token in ("-h", "--help"):
            parser.parse_args(["--help"])
        elif parse_options and token.startswith("-"):
            parser.error(f"unrecognized arguments: {token}")
        else:
            prompt.append(token)
        i += 1

    if list_skills:
        from stocks.ai import skills as ai_skills

        rows = ai_skills.list_skills()
        if not rows:
            print("未找到内置 skill（可检查 stocks/ai/bundled_skills/）")
            return 1
        for row in rows:
            desc = row["description"]
            if len(desc) > 80:
                desc = desc[:77] + "..."
            print(f"{row['name']}\t{desc}")
        return 0

    from stocks.ai.chat import run as chat_run

    first = " ".join(prompt).strip() or None
    return chat_run(prompt=first, research=research, skill=skill)


def _run_wencai(argv):
    parser = argparse.ArgumentParser(
        prog="omg wencai",
        description="问财（同花顺）自然语言查询，如：omg wencai 今日涨停",
    )
    parser.add_argument("--page", type=int, default=1, help="页码，默认 1")
    parser.add_argument(
        "--perpage", type=int, default=100, help="每页条数 1..100，默认 100"
    )
    parser.add_argument("question", nargs="*", help="查询语句")
    args = parser.parse_args(argv)

    question = " ".join(args.question).strip()
    if not question:
        parser.print_usage()
        print('示例: omg wencai "今日涨停"')
        return 2

    from stocks import wencai as wencai_mod

    try:
        result = wencai_mod.query(question, page=args.page, perpage=args.perpage)
    except Exception as exc:
        print(f"问财查询失败: {exc}")
        return 1
    wencai_mod.print_query_result(result)
    return 0


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "chat":
        return _run_chat(sys.argv[2:])

    if len(sys.argv) > 1 and sys.argv[1] == "wencai":
        return _run_wencai(sys.argv[2:])

    parser = argparse.ArgumentParser(
        prog="omg",
        description="同花顺自选与 A 股日复盘",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="对话和问财的参数见 omg chat --help 和 omg wencai --help。",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=COMMANDS,
        metavar="命令",
        help="\n".join(f"{command:<10}{meta[1]}" for command, meta in COMMAND_META.items())
        + "\nwencai    同花顺问财查询",
    )
    parser.add_argument(
        "-k",
        type=str,
        nargs="+",
        metavar="概念",
        help="绘制概念板块强度曲线，支持多个板块对比",
    )
    args = parser.parse_args()

    if not args.k and not args.command:
        print('查看自选    omg list\n管理自选    omg web\n收盘后复盘  omg chat "今日复盘"\n全部命令    omg --help')
        return 2

    if args.command == "chat":
        return _run_chat([])

    if args.k:
        import stocks.main as stocks

        combined = " ".join(args.k)
        concepts = [c.strip() for c in re.split(r"[,，\s]+", combined) if c.strip()]
        return 0 if stocks.k(concepts) is not False else 1

    return 0 if run_command(args.command) is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
