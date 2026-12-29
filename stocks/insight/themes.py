"""题材池：活跃题材 + 自选股涉及的题材，按日保存成员快照。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial

from stocks import strength, tags
from stocks.insight import config


def is_member_code(code: str) -> bool:
    code = str(code).strip()
    return len(code) == 6 and code.isdigit() and strength._is_a_share(code)


def _normalize_members(rows) -> list[dict]:
    out = []
    seen = set()
    for row in rows or []:
        if isinstance(row, dict):
            code = str(row.get("code") or row.get("stock_code") or row.get("f12") or "").strip()
            name = str(row.get("name") or row.get("short_name") or row.get("f14") or "").strip()
        elif isinstance(row, (tuple, list)) and row:
            code = str(row[0] or "").strip()
            name = str(row[1] if len(row) > 1 else "").strip()
        else:
            code = str(row or "").strip()
            name = ""
        if not is_member_code(code) or code in seen or strength._is_st(name) or strength._is_new_listing(name):
            continue
        seen.add(code)
        out.append({"code": code, "name": name})
    return out


def _board_map(board_rows: dict | None) -> dict[str, tuple[str, str]]:
    """名称 -> (板块代码, 板块名)。"""
    mapping: dict[str, tuple[str, str]] = {}
    for rows in (board_rows or {}).values():
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            code = str(row.get("f12") or "").strip().upper()
            name = str(row.get("f14") or "").strip()
            if code and name and name not in mapping:
                mapping[name] = (code, name)
    return mapping


def watch_codes() -> list[str]:
    from stocks import ths_sync, watch_list

    symbols = ths_sync.fetch_self_stocks()
    if symbols is not None:
        return [str(symbol).split(".")[0] for symbol in symbols if str(symbol).strip()]
    return [
        str(stock.code)
        for stock in watch_list.get_stock_list(watch_list.ListType.WATCH)
        if getattr(stock, "code", None)
    ]


def _board_members(board_code: str, *, trade_date: str | None) -> list[dict]:
    """东财板块全量成员（按代码分页，走 strength 的多主机回退）。"""
    try:
        rows = strength._paged_rows(
            f"b:{str(board_code).strip().upper()}",
            fields="f12,f14,f124",
            max_pages=60,
            require_complete=True,
        )
    except (ValueError, RuntimeError):
        return []
    if trade_date:
        day, _ = strength.derive_quote_date([{"quote_ts": row.get("f124")} for row in rows])
        if day != trade_date:
            return []
    return _normalize_members(rows)


def _fetch_members(boards, members_by_board, trade_date) -> dict[str, list[dict]]:
    if members_by_board is not None:
        return {code: _normalize_members(members_by_board.get(code)) for code in boards}
    with ThreadPoolExecutor(max_workers=6) as pool:
        fetch = partial(_board_members, trade_date=trade_date)
        return dict(zip(boards, pool.map(fetch, boards)))


def _watch_names(codes: list[str]) -> dict[str, list[str]]:
    if not codes:
        return {}
    result: dict[str, list[str]] = {code: [] for code in codes}
    try:
        from stocks import rank

        spot = rank.filter_universe(rank._fetch_spot())
        industry = spot.set_index("code")["industry"].dropna().to_dict()
        for code in codes:
            name = industry.get(code)
            if name and name not in rank._MISSING_INDUSTRY:
                result[code].append(name)
    except Exception:
        pass
    try:
        hot = tags.hot_concept_names()
        concepts = tags.concepts_by_code(set(codes), hot) or {}
        for code in codes:
            result[code].extend(concepts.get(code) or [])
    except Exception:
        pass
    return result


def collect_themes(
    *,
    trade_date: str | None = None,
    strength_data: dict | None = None,
    active_themes: list[dict] | None = None,
    board_rows: dict | None = None,
    members_by_board: dict | None = None,
    watch_codes_list: list[str] | None = None,
    watch_names_by_code: dict[str, list[str]] | None = None,
) -> list[dict]:
    """构建当日题材列表：活跃题材 + 自选股相关题材。"""
    if active_themes is None:
        active = strength_data if strength_data is not None else strength.analyze()
        quote_date = (active or {}).get("quote_trade_date")
        if trade_date and quote_date != trade_date:
            raise ValueError(f"题材报价日 {quote_date} 与快照日 {trade_date} 不符，不能用当前成员回填历史")
        active_themes = list((active or {}).get("themes") or [])

    themes: list[dict] = []
    boards_needed: list[str] = []
    for theme in active_themes:
        boards = [str(code).upper() for code in theme.get("board_codes") or []]
        if not boards:
            continue
        boards_needed.extend(code for code in boards if code not in boards_needed)
        themes.append(
            {
                "name": theme.get("name") or boards[0],
                "aliases": list(theme.get("aliases") or []),
                "board_codes": boards,
                "board_names": {},
                "source": "active",
                "members": [],
            }
        )

    codes = list(watch_codes_list) if watch_codes_list is not None else watch_codes()
    watch_boards: dict[str, str] = {}
    if codes:
        if board_rows is None:
            board_rows = {
                "concept": strength.fetch_board_rows("concept"),
                "industry": strength.fetch_board_rows("industry"),
            }
        names_by_code = (
            watch_names_by_code if watch_names_by_code is not None else _watch_names(codes)
        )
        by_name = _board_map(board_rows)
        for names in names_by_code.values():
            for name in names or []:
                hit = by_name.get(str(name).strip())
                if hit:
                    watch_boards[hit[0]] = hit[1]
        existing_boards = {code for theme in themes for code in theme["board_codes"]}
        for board_code, board_name in watch_boards.items():
            if board_code in existing_boards:
                continue
            boards_needed.append(board_code)
            themes.append(
                {
                    "name": board_name,
                    "aliases": [],
                    "board_codes": [board_code],
                    "board_names": {board_code: board_name},
                    "source": "watch",
                    "members": [],
                }
            )
            existing_boards.add(board_code)

    members = _fetch_members(boards_needed, members_by_board, trade_date)
    for theme in themes:
        union: dict[str, dict] = {}
        for board_code in theme["board_codes"]:
            for member in members.get(board_code) or []:
                union.setdefault(member["code"], member)
        theme["members"] = list(union.values())
        theme["board_names"] = {
            code: (theme["board_names"].get(code) or "")
            for code in theme["board_codes"]
        }
    themes = [
        theme for theme in themes
        if len(theme["members"]) >= config.MIN_MEMBERS
        and all(members.get(code) for code in theme["board_codes"])
    ]

    watch_set = set(codes)
    watch_board_set = set(watch_boards)
    for theme in themes:
        member_codes = {member["code"] for member in theme["members"]}
        related = bool(member_codes & watch_set) or bool(set(theme["board_codes"]) & watch_board_set)
        if related:
            theme["source"] = "both" if theme["source"] == "active" else "watch"
    return themes
