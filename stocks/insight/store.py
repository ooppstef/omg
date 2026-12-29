"""洞察模块 SQLite 持久化（用户数据目录 insight.db）。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from stocks import paths

THEME_DAILY_COLUMNS = (
    "theme_id",
    "member_count",
    "coverage",
    "up_ratio",
    "limit_up_count",
    "zhaban_count",
    "zhaban_rate",
    "max_board",
    "lianban_count",
    "new_first_boards",
    "premium_count",
    "premium_median",
    "lianban_premium_median",
    "promotion_rate",
    "big_loss_rate",
    "ret1",
    "ret3",
    "ret5",
    "ret10",
    "ret20",
    "ret60",
    "ret120",
    "excess1",
    "excess3",
    "excess5",
    "excess10",
    "rps20",
    "rps60",
    "rps120",
    "amount",
    "amount_share",
    "amount_share_chg",
    "leader_code",
    "leader_name",
    "leader_status",
    "leader_fade",
    "pool_source",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS theme (
    theme_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    board_codes TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'active',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS theme_day (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    aliases TEXT NOT NULL,
    board_codes TEXT NOT NULL,
    PRIMARY KEY (trade_date, theme_id)
);
CREATE TABLE IF NOT EXISTS high_stock (
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    boards INTEGER NOT NULL,
    theme_id INTEGER NOT NULL,
    loss_rate REAL,
    sample INTEGER,
    days INTEGER,
    PRIMARY KEY (trade_date, code)
);
CREATE TABLE IF NOT EXISTS outcome (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    horizon INTEGER NOT NULL,
    end_date TEXT NOT NULL,
    ret REAL,
    high_loss TEXT NOT NULL,
    PRIMARY KEY (trade_date, theme_id, horizon)
);
CREATE TABLE IF NOT EXISTS theme_board (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    board_code TEXT NOT NULL,
    board_name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, theme_id, board_code)
);
CREATE TABLE IF NOT EXISTS theme_member (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, theme_id, code)
);
CREATE TABLE IF NOT EXISTS theme_daily (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    member_count INTEGER,
    coverage REAL,
    up_ratio REAL,
    limit_up_count INTEGER,
    zhaban_count INTEGER,
    zhaban_rate REAL,
    max_board INTEGER,
    lianban_count INTEGER,
    new_first_boards INTEGER,
    premium_median REAL,
    lianban_premium_median REAL,
    promotion_rate REAL,
    big_loss_rate REAL,
    ret1 REAL,
    ret3 REAL,
    ret5 REAL,
    ret10 REAL,
    ret20 REAL,
    ret60 REAL,
    ret120 REAL,
    excess1 REAL,
    excess3 REAL,
    excess5 REAL,
    excess10 REAL,
    rps20 REAL,
    rps60 REAL,
    rps120 REAL,
    amount REAL,
    amount_share REAL,
    amount_share_chg REAL,
    leader_code TEXT,
    leader_name TEXT,
    leader_status TEXT,
    leader_fade INTEGER,
    PRIMARY KEY (trade_date, theme_id)
);
CREATE TABLE IF NOT EXISTS theme_state (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    state TEXT NOT NULL,
    score REAL,
    signals TEXT NOT NULL DEFAULT '[]',
    action_hint TEXT NOT NULL DEFAULT '',
    invalidation TEXT NOT NULL DEFAULT '',
    rule_version TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, theme_id)
);
CREATE TABLE IF NOT EXISTS prediction (
    trade_date TEXT NOT NULL,
    theme_id INTEGER NOT NULL,
    horizon INTEGER NOT NULL,
    prob_up REAL,
    model_version TEXT NOT NULL,
    drivers TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, theme_id, horizon, model_version)
);
CREATE TABLE IF NOT EXISTS stock_daily (
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    rps20 REAL,
    rps60 REAL,
    rps120 REAL,
    rps250 REAL,
    ret20 REAL,
    PRIMARY KEY (trade_date, code)
);
CREATE TABLE IF NOT EXISTS market_context (
    trade_date TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
"""


def db_path() -> Path:
    return paths.data_file("insight.db")


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    target = Path(path).expanduser() if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(theme_daily)")}
    for name, type_ in (("premium_count", "INTEGER"), ("pool_source", "TEXT")):
        if name not in columns:
            conn.execute(f"ALTER TABLE theme_daily ADD COLUMN {name} {type_}")
    return conn


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def get_meta(conn, key: str):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]


def set_meta(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, _json(value)),
    )


def _jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def load_themes(conn, trade_date: str | None = None) -> list[dict]:
    if trade_date is None:
        rows = conn.execute("SELECT * FROM theme ORDER BY theme_id")
    else:
        rows = conn.execute("SELECT * FROM theme_day WHERE trade_date = ? ORDER BY theme_id", (trade_date,))
    out = []
    for row in rows:
        item = dict(row)
        item["aliases"] = json.loads(item["aliases"] or "[]")
        item["board_codes"] = json.loads(item["board_codes"] or "[]")
        out.append(item)
    return out


def recent_themes(conn, start: str, end: str) -> list[dict]:
    """窗口内最后一次实际入选的题材，跟踪日不能延长自己的期限。"""
    rows = conn.execute(
        "SELECT theme_id, MAX(trade_date) AS day FROM theme_day "
        "WHERE trade_date >= ? AND trade_date < ? AND source != 'tracking' GROUP BY theme_id",
        (start, end),
    )
    dates = {row["theme_id"]: row["day"] for row in rows}
    result = []
    for day in sorted(set(dates.values()), reverse=True):
        for theme in load_themes(conn, day):
            if dates.get(theme["theme_id"]) == day:
                members = load_theme_members(conn, day, theme["theme_id"])
                result.append({**theme, "members": members, "source": "tracking"})
    return result


def recent_start(conn, end: str, window: int) -> str:
    row = conn.execute(
        "SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM theme_day "
        "WHERE trade_date < ? ORDER BY trade_date DESC LIMIT ?)", (end, window),
    ).fetchone()
    return row[0] or end


def member_codes(conn, start: str, end: str) -> list[str]:
    return [row[0] for row in conn.execute(
        "SELECT DISTINCT code FROM theme_member WHERE trade_date BETWEEN ? AND ? ORDER BY code",
        (start, end),
    )]


def save_theme_snapshot(conn, trade_date: str, themes: list[dict]) -> list[dict]:
    """同一天每个 ID 最多分配一次。先匹配板块，再按上一日成员相似度匹配。"""
    row = conn.execute("SELECT MAX(trade_date) FROM theme_day WHERE trade_date < ?", (trade_date,)).fetchone()
    prior = load_themes(conn, row[0]) if row[0] else []
    member_sets = {}
    for theme in prior:
        members = load_theme_members(conn, row[0], theme["theme_id"])
        member_sets[theme["theme_id"]] = {m["code"] for m in members}
    candidates = {t["theme_id"]: set(t["board_codes"]) for t in prior + load_themes(conn, trade_date)}
    board_lists = [list(dict.fromkeys(c.upper() for c in t.get("board_codes", []))) for t in themes]
    matches = []
    for index, incoming in enumerate(themes):
        codes = {m["code"] for m in incoming["members"]}
        for theme_id, boards in candidates.items():
            overlap = len(boards.intersection(board_lists[index]))
            similarity = _jaccard(codes, member_sets.get(theme_id, set()))
            if overlap or similarity >= 0.5:
                matches.append((-overlap, -similarity, index, theme_id))
    assigned = {}
    for _, _, index, theme_id in sorted(matches):
        if index not in assigned and theme_id not in assigned.values():
            assigned[index] = theme_id

    for table in ("theme_day", "theme_board", "theme_member"):
        conn.execute(f"DELETE FROM {table} WHERE trade_date = ?", (trade_date,))
    saved = []
    for index, incoming in enumerate(themes):
        boards = board_lists[index]
        source = incoming.get("source") or "active"
        values = (incoming["name"], _json(incoming.get("aliases") or []), _json(boards), source)
        theme_id = assigned.get(index)
        if theme_id is None:
            theme_id = conn.execute(
                "INSERT INTO theme(name, aliases, board_codes, source, first_seen, last_seen) "
                "VALUES(?, ?, ?, ?, ?, ?)", (*values, trade_date, trade_date),
            ).lastrowid
        else:
            conn.execute(
                "UPDATE theme SET name = ?, aliases = ?, board_codes = ?, source = ?, last_seen = ? "
                "WHERE theme_id = ? AND last_seen <= ?", (*values, trade_date, theme_id, trade_date),
            )
        conn.execute(
            "INSERT INTO theme_day(trade_date, theme_id, name, aliases, board_codes, source) "
            "VALUES(?, ?, ?, ?, ?, ?)", (trade_date, theme_id, *values),
        )
        board_names = incoming.get("board_names") or {}
        conn.executemany(
            "INSERT INTO theme_board(trade_date, theme_id, board_code, board_name) VALUES(?, ?, ?, ?)",
            [(trade_date, theme_id, code, board_names.get(code) or "") for code in boards],
        )
        conn.executemany(
            "INSERT INTO theme_member(trade_date, theme_id, code, name) VALUES(?, ?, ?, ?)",
            [(trade_date, theme_id, m["code"], m.get("name") or "") for m in incoming["members"]],
        )
        saved.append({**incoming, "theme_id": theme_id})
    return saved


def load_theme_members(conn, trade_date: str, theme_id: int | None = None) -> list[dict]:
    sql = "SELECT theme_id, code, name FROM theme_member WHERE trade_date = ?"
    params: list = [trade_date]
    if theme_id is not None:
        sql += " AND theme_id = ?"
        params.append(theme_id)
    sql += " ORDER BY code"
    return [dict(row) for row in conn.execute(sql, params)]


def save_theme_daily(conn, trade_date: str, rows: list[dict]) -> None:
    cols = ("trade_date", *THEME_DAILY_COLUMNS)
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO theme_daily({', '.join(cols)}) VALUES({placeholders})"
    payload = []
    for row in rows:
        payload.append(tuple(trade_date if col == "trade_date" else row.get(col) for col in cols))
    conn.executemany(sql, payload)


def load_theme_daily(conn, trade_date: str | None = None, *, end_date: str | None = None) -> list[dict]:
    sql = "SELECT * FROM theme_daily"
    clauses = []
    params: list = []
    if trade_date is not None:
        clauses.append("trade_date = ?")
        params.append(trade_date)
    if end_date is not None:
        clauses.append("trade_date <= ?")
        params.append(end_date)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY trade_date, theme_id"
    return [dict(row) for row in conn.execute(sql, params)]


def save_theme_state(conn, trade_date: str, rows: list[dict]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO theme_state"
        "(trade_date, theme_id, state, score, signals, action_hint, invalidation, rule_version) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                trade_date,
                row["theme_id"],
                row["state"],
                row.get("score"),
                _json(row.get("signals") or []),
                row.get("action_hint") or "",
                row.get("invalidation") or "",
                row.get("rule_version") or "",
            )
            for row in rows
        ],
    )


def load_theme_state(conn, trade_date: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM theme_state WHERE trade_date = ? ORDER BY theme_id",
        (trade_date,),
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["signals"] = json.loads(item["signals"] or "[]")
        out.append(item)
    return out


def save_high_stocks(conn, trade_date: str, stocks: list[dict]) -> None:
    conn.execute("DELETE FROM high_stock WHERE trade_date = ?", (trade_date,))
    conn.executemany(
        "INSERT INTO high_stock(trade_date, code, name, boards, theme_id) VALUES(?, ?, ?, ?, ?)",
        [(trade_date, s["code"], s["name"], s["boards"], s["theme_id"]) for s in stocks],
    )


def load_high_stocks(conn, trade_date: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM high_stock WHERE trade_date = ? ORDER BY boards DESC, code", (trade_date,)
    )]


def save_predictions(conn, trade_date: str, rows: list[dict]) -> None:
    # 单独重算时保留这次取数失败的周期。完整快照在同一事务内清理整日旧行。
    conn.executemany(
        "DELETE FROM prediction WHERE trade_date = ? AND theme_id = ? AND horizon = ?",
        [(trade_date, row["theme_id"], row["horizon"]) for row in rows],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO prediction"
        "(trade_date, theme_id, horizon, prob_up, model_version, drivers, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        [
            (
                trade_date,
                int(row["theme_id"]),
                int(row["horizon"]),
                row.get("prob_up"),
                str(row.get("model_version") or ""),
                _json(row.get("drivers") or []),
                str(row.get("created_at") or ""),
            )
            for row in rows
        ],
    )


def load_predictions(conn, trade_date: str) -> list[dict]:
    out = []
    for row in conn.execute(
        "SELECT * FROM prediction WHERE trade_date = ? ORDER BY theme_id, horizon",
        (trade_date,),
    ):
        item = dict(row)
        item["drivers"] = json.loads(item["drivers"] or "[]")
        out.append(item)
    return out


def save_stock_daily(conn, trade_date: str, rows: list[dict]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO stock_daily"
        "(trade_date, code, rps20, rps60, rps120, rps250, ret20) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        [
            (
                trade_date,
                str(row["code"]),
                row.get("rps20"),
                row.get("rps60"),
                row.get("rps120"),
                row.get("rps250"),
                row.get("ret20"),
            )
            for row in rows
        ],
    )


def save_market_context(conn, trade_date: str, data: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO market_context(trade_date, data) VALUES(?, ?)",
        (trade_date, _json(data)),
    )


def load_market_context(conn, trade_date: str) -> dict | None:
    row = conn.execute(
        "SELECT data FROM market_context WHERE trade_date = ?",
        (trade_date,),
    ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["data"])
    except (TypeError, ValueError):
        return None


@contextmanager
def connection(path: str | Path | None = None):
    with closing(connect(path)) as conn, conn:
        yield conn
