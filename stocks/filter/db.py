"""日线数据持久化。"""

import datetime
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from threading import RLock, local
from zoneinfo import ZoneInfo

import adata
import pandas as pd
from stocks.db import dir_path
from stocks.paths import data_file, exclusive_file_lock
from stocks.universe import A_SHARE_CODE_PREFIXES

# ---------- 配置 ----------
INIT_DAYS = 200  # 初始化拉取交易日数（约10个月）
HISTORY_MIN_ROWS = 60  # 筛选指标所需的最少历史行数
WORKERS = 20  # 并发线程数
COVERAGE_GATE = 0.90  # 增量更新覆盖率门槛
INIT_COVERAGE_GATE = 0.80  # 全量初始化覆盖率门槛（宽松）
PREFIXES = A_SHARE_CODE_PREFIXES
_TZ = ZoneInfo("Asia/Shanghai")
_QUOTE_COLUMNS = (
    "code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
    "turnover",
)
_NUMERIC_QUOTE_COLUMNS = _QUOTE_COLUMNS[2:]
_REQUIRED_QUOTE_NUMERIC = ("open", "high", "low", "close", "volume")
_VALID_QUOTE_SQL = (
    "open > 0 AND high > 0 AND low > 0 AND close > 0 "
    "AND volume > 0 AND change_pct IS NOT NULL "
    "AND high >= open AND high >= close AND high >= low "
    "AND low <= open AND low <= close AND low <= high"
)

DDL = """
CREATE TABLE IF NOT EXISTS DailyQuote (
    code        TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    volume      REAL,
    amount      REAL,
    change_pct  REAL,
    turnover    REAL,
    PRIMARY KEY (code, trade_date)
)
"""

_UPDATE_THREAD_LOCK = RLock()
_UPDATE_LOCK_STATE = local()
_EXCHANGE_PATCH_LOCK = RLock()
_QUOTE_TABLES = frozenset({"DailyQuote", "DailyQuote_tmp"})


def _quote_table_name(table):
    if table not in _QUOTE_TABLES:
        raise ValueError(f"不支持的行情表名: {table}")
    return table


def _update_lock_path():
    """换表锁文件路径；锁实现与测试共用同一来源。"""
    return data_file("stocks.update.lock")


@contextmanager
def _update_lock():
    """串行化跨线程/进程的全量与增量换表。"""
    with _UPDATE_THREAD_LOCK:
        depth = getattr(_UPDATE_LOCK_STATE, "depth", 0)
        if depth:
            _UPDATE_LOCK_STATE.depth = depth + 1
            try:
                yield
            finally:
                _UPDATE_LOCK_STATE.depth -= 1
            return

        with exclusive_file_lock(_update_lock_path()):
            _UPDATE_LOCK_STATE.depth = 1
            try:
                yield
            finally:
                _UPDATE_LOCK_STATE.depth = 0


def _serialized_update(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        with _update_lock():
            return func(*args, **kwargs)

    return wrapped


def _replace_table_atomically(conn, source_table, target_table):
    """在显式事务中交换表，失败时保留原表。"""
    source_table = _quote_table_name(source_table)
    target_table = _quote_table_name(target_table)
    if source_table == target_table:
        raise ValueError("源表与目标表不能相同")
    backup_table = f"{target_table}_backup"
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"DROP TABLE IF EXISTS {backup_table}")
        conn.execute(f"ALTER TABLE {target_table} RENAME TO {backup_table}")
        conn.execute(f"ALTER TABLE {source_table} RENAME TO {target_table}")
        conn.execute(f"DROP TABLE {backup_table}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _conn():
    return sqlite3.connect(dir_path())


@contextmanager
def _connect():
    """连接上下文：事务语义同 `with conn:`，并保证退出时 close。

    `with sqlite3.connect(...) as conn:` 只提交/回滚事务、不关闭连接，
    连接对象会进入引用环，只有循环 GC 才回收；Windows 上句柄不释放会导致
    临时库文件删不掉、原子换表 os.replace 失败。
    """
    conn = _conn()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _init_table():
    with _connect() as c:
        c.execute(DDL)


@contextmanager
def _safe_exchange_patch():
    """在 all_code() 调用期间临时兜底 adata 的交易所代码解析。

    adata 对未知代码前缀(如 81 开头港股通)的 get_exchange_by_stock_code 会抛 KeyError。
    原实现直接覆盖模块属性，是进程级永久副作用；改为仅在调用期间生效、退出即恢复。

    专用 RLock 覆盖整个 patch 窗口，使直接调用 _all_codes() 时也不会出现两个
    补丁交错恢复；无需依赖调用方恰好持有更新锁。
    """
    import sys

    import adata.common.utils.code_utils as _cu

    with _EXCHANGE_PATCH_LOCK:
        original_cu = _cu.get_exchange_by_stock_code
        # adata 的 stock_code 模块用 from import 绑定了局部引用，也要 patch；
        # 用 sys.modules 探测，避免该子模块缺失时直接 import 抛错。
        _sc_mod = sys.modules.get("adata.stock.info.stock_code")
        original_sc = (
            getattr(_sc_mod, "get_exchange_by_stock_code", None)
            if _sc_mod
            else None
        )

        def _safe_exchange(code):
            try:
                return original_cu(code)
            except KeyError:
                return ""

        _cu.get_exchange_by_stock_code = _safe_exchange
        if original_sc is not None:
            _sc_mod.get_exchange_by_stock_code = _safe_exchange
        try:
            yield
        finally:
            _cu.get_exchange_by_stock_code = original_cu
            if original_sc is not None:
                _sc_mod.get_exchange_by_stock_code = original_sc


def get_current_universe():
    """获取当期 A 股名单 {code: name}，保留 ST/退市 身份供入口显式排除。"""
    with _safe_exchange_patch():
        df = adata.stock.info.all_code()
    if df is None or df.empty:
        return {}

    universe = {}
    for _, row in df.iterrows():
        code = str(row.get("stock_code", "")).strip()
        raw_name = row.get("short_name", "")
        name = "" if pd.isna(raw_name) else str(raw_name).strip()
        if code.startswith(PREFIXES):
            universe[code] = name
    return universe


def is_excluded_name(name):
    """当期名单中的 ST/退市 身份不参与筛选。"""
    text = "" if name is None else str(name).upper()
    return "ST" in text or "退市" in text


def _all_codes():
    """全市场股票代码（主板/创业板/科创板，排除ST/退市）。"""
    return [
        code
        for code, name in get_current_universe().items()
        if not is_excluded_name(name)
    ]


def _normalize_codes(codes):
    """去重并统一代码字符串，保持调用方给定顺序。"""
    if isinstance(codes, str):
        codes = [codes]
    return list(
        dict.fromkeys(
            str(code).strip()
            for code in codes
            if code is not None and str(code).strip()
        )
    )


def _date_limit(value):
    """将日期/时间统一为 SQLite 与行情接口使用的 YYYY-MM-DD。"""
    return str(value)[:10]


def _cutoff_date(target_date):
    """初始化与增量使用相同的历史区间，约 200 个交易日。"""
    end = datetime.date.fromisoformat(target_date)
    return (end - datetime.timedelta(days=int(INIT_DAYS * 1.8))).isoformat()


# ---------- 拉取 ----------


def _sanitize_quote_frame(frame):
    """剔除无法用于 OHLCV/技术指标计算的行情行。"""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=_QUOTE_COLUMNS)
    if not set(_QUOTE_COLUMNS).issubset(frame.columns):
        return pd.DataFrame(columns=_QUOTE_COLUMNS)

    out = frame.loc[:, _QUOTE_COLUMNS].copy()
    out["code"] = out["code"].astype(str).str.strip()
    out["trade_date"] = out["trade_date"].astype(str).str[:10]
    parsed_dates = pd.to_datetime(out["trade_date"], errors="coerce")
    for column in _NUMERIC_QUOTE_COLUMNS:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    out = out.replace([float("inf"), float("-inf")], pd.NA)
    out = out.dropna(subset=list(_REQUIRED_QUOTE_NUMERIC))
    parsed_dates = parsed_dates.reindex(out.index)

    price_cols = ["open", "high", "low", "close"]
    valid = (out[price_cols] > 0).all(axis=1)
    valid &= out["volume"] > 0
    valid &= out["high"] >= out[["open", "close", "low"]].max(axis=1)
    valid &= out["low"] <= out[["open", "close", "high"]].min(axis=1)
    valid &= parsed_dates.notna()
    valid &= out["code"].str.fullmatch(r"\d{6}", na=False)
    valid &= out["code"].str.startswith(PREFIXES)
    out = out.loc[valid].copy()
    out["trade_date"] = parsed_dates.loc[valid].dt.strftime("%Y-%m-%d")
    out = out.drop_duplicates(subset=["code", "trade_date"], keep="last")
    out = out.sort_values(["code", "trade_date"]).reset_index(drop=True)

    # change_pct 可由同一复权序列的相邻收盘价恢复；首行仍缺失则剔除。
    computed_change = (
        out.groupby("code", sort=False)["close"]
        .pct_change(fill_method=None)
        .mul(100)
    )
    out["change_pct"] = out["change_pct"].fillna(computed_change)
    out = out.dropna(subset=["change_pct"]).copy()

    # amount/turnover 不参与技术指标计算；缺失时保留为空，不能反过来
    # 删除有效 OHLCV，也不能用 0 冒充真实观测。
    out["amount"] = out["amount"].where(out["amount"] > 0)
    out["turnover"] = out["turnover"].where(out["turnover"] >= 0)
    return out.reset_index(drop=True)


def _fetch_one(code, start, target_date=None):
    """拉取单只股票日线，返回 (code, rows, error)，可限制目标交易日上限。"""
    try:
        kwargs = {"stock_code": code, "start_date": start}
        if target_date is not None:
            kwargs["end_date"] = _date_limit(target_date)
        df = adata.stock.market.get_market(**kwargs)
        if df is None or df.empty:
            return code, [], None
        frame = df.copy()
        frame["code"] = code
        if "turnover" not in frame.columns and "turnover_ratio" in frame.columns:
            frame["turnover"] = frame["turnover_ratio"]
        for column in _QUOTE_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        valid = _sanitize_quote_frame(frame)
        if target_date is not None:
            valid = valid.loc[valid["trade_date"] <= _date_limit(target_date)]
        rows = [
            tuple(None if pd.isna(value) else value for value in values)
            for values in valid.loc[:, _QUOTE_COLUMNS].itertuples(
                index=False,
                name=None,
            )
        ]
        return code, rows, None
    except Exception as e:
        return code, [], e


def _batch_fetch(codes, start, conn, table, label, progress, target_date=None):
    """并发拉取写入，返回 (成功数, 失败数, 失败样本)，禁止写入目标日之后的行。"""
    table = _quote_table_name(table)
    target_date = _date_limit(target_date) if target_date is not None else None
    if target_date is not None:
        conn.execute(f"DELETE FROM {table} WHERE trade_date > ?", (target_date,))
        conn.commit()

    total = len(codes)
    done = ok = fail = 0
    fail_samples = []
    batch = []
    sql = f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?,?,?,?,?,?,?)"
    last_dates = dict(conn.execute(f"SELECT code, MAX(trade_date) FROM {table} GROUP BY code"))

    def fetch(code, fetch_start):
        if target_date is None:
            return _fetch_one(code, fetch_start)
        return _fetch_one(code, fetch_start, target_date=target_date)

    def within_target(rows):
        if target_date is None:
            return rows
        return [row for row in rows if _date_limit(row[1]) <= target_date]

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {
            pool.submit(fetch, c, min(start, last_dates.get(c, start))): c
            for c in codes
        }
        for fut in as_completed(futs):
            done += 1
            code, rows, err = fut.result()
            rows = within_target(rows)
            if not err and rows and code in last_dates:
                overlap = next((row for row in rows if row[1] == last_dates[code]), None)
                previous = conn.execute(
                    f"SELECT open, high, low, close FROM {table} WHERE code=? AND trade_date=?",
                    (code, last_dates[code]),
                ).fetchone()
                # 前复权会随分红送转重算历史价格；重叠日变价时，整只刷新才不会拼出假跳空。
                if overlap is not None and previous != overlap[2:6]:
                    first, count = conn.execute(
                        f"SELECT MIN(trade_date), COUNT(*) FROM {table} WHERE code=?", (code,)
                    ).fetchone()
                    expected_end = rows[-1][1]
                    # 补历史已经从区间起点拉取，直接使用完整结果，避免从旧首日重拉丢掉补入段。
                    if rows[0][1] > first:
                        code, rows, err = fetch(code, first)
                        rows = within_target(rows)
                    if not err and (
                        len(rows) < count or rows[0][1] > first or rows[-1][1] < expected_end
                    ):
                        err = RuntimeError("前复权历史未完整刷新")
                    if not err:
                        conn.execute(f"DELETE FROM {table} WHERE code=?", (code,))
            if err:
                fail += 1
                if len(fail_samples) < 5:
                    fail_samples.append(f"{code}: {err}")
            elif rows:
                ok += 1
                batch.extend(rows)
            else:
                fail += 1
                if len(fail_samples) < 5:
                    fail_samples.append(f"{code}: 返回空行情")
            if progress and (done % 200 == 0 or done == total):
                print(f"  {label}: {done}/{total} (成功:{ok} 失败:{fail})")
            if len(batch) >= 5000:
                conn.executemany(sql, batch)
                conn.commit()
                batch.clear()
        if batch:
            conn.executemany(sql, batch)
            conn.commit()

    return ok, fail, fail_samples


def _print_failures(fail, samples, total):
    if fail == 0:
        return
    print(f"  ⚠ 失败 {fail}/{total} ({fail / total * 100:.1f}%)")
    for s in samples:
        print(f"    {s}")
    if fail > len(samples):
        print(f"    ... 及其他 {fail - len(samples)} 只")


# ---------- 覆盖率检查 ----------


def _check_coverage(conn, expected, table="DailyQuote", expected_date=None):
    """返回 (最新日期, 覆盖数, 覆盖率)。"""
    table = _quote_table_name(table)
    if expected_date is None:
        # SQLite cannot bind identifiers; table has passed the allowlist.
        row = conn.execute(
            f"SELECT MAX(trade_date) FROM {table}"  # nosec
        ).fetchone()
        latest = row[0] if row else None
    else:
        latest = expected_date
    if latest is None:
        raise RuntimeError("未拉取到任何日线数据")
    if isinstance(expected, int):
        expected_count = expected
        count = conn.execute(
            f"SELECT COUNT(DISTINCT code) FROM {table} "  # nosec
            f"WHERE trade_date = ? AND {_VALID_QUOTE_SQL}",
            (latest,),
        ).fetchone()[0]
    else:
        expected_codes = {str(code) for code in expected}
        expected_count = len(expected_codes)
        actual_codes = {
            str(row[0])
            for row in conn.execute(
                f"SELECT DISTINCT code FROM {table} "  # nosec
                f"WHERE trade_date = ? AND {_VALID_QUOTE_SQL}",
                (latest,),
            )
        }
        count = len(expected_codes & actual_codes)
    ratio = count / expected_count if expected_count else 0
    return latest, count, ratio


def _require_coverage(
    conn,
    expected,
    table="DailyQuote",
    gate=COVERAGE_GATE,
    expected_date=None,
):
    """覆盖率不达标则抛异常。"""
    latest, count, ratio = _check_coverage(
        conn,
        expected,
        table,
        expected_date=expected_date,
    )
    if ratio < gate:
        prefix = "目标交易日覆盖率不足" if expected_date is not None else "覆盖率不足"
        expected_count = expected if isinstance(expected, int) else len(set(expected))
        raise RuntimeError(
            f"{prefix}: {latest} 仅 {count}/{expected_count} ({ratio:.1%})"
        )
    return latest, count, ratio


def _history_qualified_codes(
    conn,
    table="DailyQuote",
    min_rows=HISTORY_MIN_ROWS,
    target_date=None,
):
    """返回在目标日上限内达到最少历史行数的代码集合。"""
    table = _quote_table_name(table)
    query = (
        f"SELECT code FROM {table} "  # nosec
        f"WHERE {_VALID_QUOTE_SQL} "
    )
    params = []
    if target_date is not None:
        query += "AND trade_date <= ? "
        params.append(_date_limit(target_date))
    query += "GROUP BY code HAVING COUNT(DISTINCT trade_date) >= ?"
    params.append(min_rows)
    return {str(row[0]) for row in conn.execute(query, params)}


def _check_history_coverage(
    conn,
    expected,
    table="DailyQuote",
    min_rows=HISTORY_MIN_ROWS,
    target_date=None,
):
    expected_codes = {str(code) for code in expected}
    qualified_codes = _history_qualified_codes(
        conn,
        table=table,
        min_rows=min_rows,
        target_date=target_date,
    )
    count = len(expected_codes & qualified_codes)
    ratio = count / len(expected_codes) if expected_codes else 0
    return count, ratio


# ---------- 目标交易日 ----------


def _target_date():
    """通过沪深300判断当前应追齐到的交易日。15:00前目标是上一交易日。"""
    now = datetime.datetime.now(_TZ)
    start = (now.date() - datetime.timedelta(days=10)).strftime("%Y-%m-%d")
    try:
        df = adata.stock.market.get_market_index(index_code="000300", start_date=start)
        if df is None or df.empty:
            return None
        dates = df.sort_values("trade_date")["trade_date"].astype(str).str[:10].tolist()
    except Exception:
        return None
    if not dates:
        return None

    today = now.date().strftime("%Y-%m-%d")
    if dates[-1] == today and now.hour < 15:
        return dates[-2] if len(dates) >= 2 else None
    return dates[-1]


def _latest_date(target_date=None):
    """DB 中最新 trade_date，无数据返回 None；可按目标日上限读取。"""
    with _connect() as c:
        if target_date is None:
            row = c.execute("SELECT MAX(trade_date) FROM DailyQuote").fetchone()
        else:
            row = c.execute(
                "SELECT MAX(trade_date) FROM DailyQuote WHERE trade_date <= ?",
                (_date_limit(target_date),),
            ).fetchone()
    return row[0] if row and row[0] else None


# ---------- 全量初始化 ----------


@_serialized_update
def full_init(progress=True, codes=None, target_date=None):
    """全量初始化，写临时表后原子替换，并遵守目标交易日上限。"""
    _init_table()
    if target_date is None:
        target_date = _target_date()
    if target_date is None:
        raise RuntimeError("无法获取目标交易日（网络异常），请检查网络后重试")
    target_date = _date_limit(target_date)
    codes = _normalize_codes(codes if codes is not None else _all_codes())
    if not codes:
        print("获取股票列表失败")
        return False

    start = _cutoff_date(target_date)
    total = len(codes)
    if progress:
        print(f"全量初始化: {total} 只，起始 {start}，目标日 {target_date}")

    conn = _conn()
    conn.execute("DROP TABLE IF EXISTS DailyQuote_tmp")
    conn.execute(DDL.replace("DailyQuote", "DailyQuote_tmp"))
    conn.commit()

    try:
        ok, fail, samples = _batch_fetch(
            codes,
            start,
            conn,
            "DailyQuote_tmp",
            "初始化",
            progress,
            target_date=target_date,
        )
        latest, count, ratio = _require_coverage(
            conn,
            codes,
            "DailyQuote_tmp",
            INIT_COVERAGE_GATE,
            expected_date=target_date,
        )
        history_count, history_ratio = _check_history_coverage(
            conn,
            codes,
            table="DailyQuote_tmp",
            target_date=target_date,
        )
        if history_ratio < INIT_COVERAGE_GATE:
            raise RuntimeError(
                "历史数据覆盖率不足: "
                f"仅 {history_count}/{total} 只达到 {HISTORY_MIN_ROWS} 行 "
                f"({history_ratio:.1%})"
            )
        if progress:
            print(f"  最新交易日 {latest} 覆盖 {count}/{total} ({ratio:.1%})")

        _replace_table_atomically(conn, "DailyQuote_tmp", "DailyQuote")
    except Exception:
        conn.execute("DROP TABLE IF EXISTS DailyQuote_tmp")
        conn.commit()
        raise
    finally:
        conn.close()

    if progress:
        _print_failures(fail, samples, total)
        print(f"全量初始化完成 (成功 {ok}/{total})")
    return True


# ---------- 增量更新 ----------


@_serialized_update
def incremental_update(progress=True, target_date=None, codes=None):
    """增量更新，写临时表后原子替换，并遵守目标交易日上限。"""
    if target_date is None:
        target_date = _target_date()
    if target_date is None:
        raise RuntimeError("无法获取目标交易日（网络异常），请检查网络后重试")
    target_date = _date_limit(target_date)
    codes = _normalize_codes(codes if codes is not None else _all_codes())
    if not codes:
        print("获取股票列表失败")
        return False

    last = _latest_date(target_date)
    if last is None:
        if not full_init(progress, codes=codes, target_date=target_date):
            return False
        with _connect() as conn:
            _require_coverage(
                conn,
                codes,
                expected_date=target_date,
            )
        return True

    total = len(codes)
    if progress:
        print(f"增量更新: {total} 只，从 {last} 补齐，目标日 {target_date}")

    conn = _conn()
    conn.execute("DROP TABLE IF EXISTS DailyQuote_tmp")
    conn.execute(DDL.replace("DailyQuote", "DailyQuote_tmp"))
    cutoff = _cutoff_date(target_date)
    conn.execute(
        "INSERT INTO DailyQuote_tmp SELECT * FROM DailyQuote WHERE trade_date BETWEEN ? AND ?",
        (cutoff, target_date),
    )
    conn.commit()

    try:
        qualified = _history_qualified_codes(conn, "DailyQuote_tmp")
        backfill_codes = [code for code in codes if code not in qualified]
        current = set()
        if last == target_date:
            current = {
                row[0] for row in conn.execute(
                    f"SELECT code FROM DailyQuote_tmp WHERE trade_date = ? AND {_VALID_QUOTE_SQL}",
                    (target_date,),
                )
            }
        update_codes = [code for code in codes if code in qualified and code not in current]

        ok = fail = 0
        samples = []
        # 保留已有历史。复权变动由 _batch_fetch 的重叠日校验处理。
        for group, start, label in ((backfill_codes, cutoff, "补历史"), (update_codes, last, "更新")):
            if not group:
                continue
            batch_ok, batch_fail, batch_samples = _batch_fetch(
                group, start, conn, "DailyQuote_tmp", label, progress, target_date=target_date,
            )
            ok += batch_ok
            fail += batch_fail
            samples.extend(batch_samples)

        latest, count, ratio = _require_coverage(
            conn,
            codes,
            "DailyQuote_tmp",
            expected_date=target_date,
        )
        history_count, history_ratio = _check_history_coverage(
            conn,
            codes,
            table="DailyQuote_tmp",
            target_date=target_date,
        )
        if history_ratio < COVERAGE_GATE:
            raise RuntimeError(
                "增量更新后历史覆盖不足: "
                f"仅 {history_count}/{len(codes)} 只达到 {HISTORY_MIN_ROWS} 行 "
                f"({history_ratio:.1%})"
            )
        if progress:
            print(f"  最新交易日 {latest} 覆盖 {count}/{total} ({ratio:.1%})")

        _replace_table_atomically(conn, "DailyQuote_tmp", "DailyQuote")
    except Exception:
        conn.execute("DROP TABLE IF EXISTS DailyQuote_tmp")
        conn.commit()
        raise
    finally:
        conn.close()

    if progress:
        _print_failures(fail, samples, ok + fail)
        print(f"增量更新完成 (成功 {ok}/{ok + fail})")
    return True


# ---------- 对外接口 ----------


def _check_stamp_path():
    return str(data_file("stocks.last_check"))


def _stamp_matches_target(stamp_value, target_date, latest_date):
    return bool(
        stamp_value
        and target_date
        and latest_date
        and stamp_value == target_date
        and latest_date >= target_date
    )


@_serialized_update
def ensure_data(progress=True, codes=None):
    """确保数据可用且最新，按目标交易日记录检查时间戳，并返回目标交易日。"""
    _init_table()
    target = _target_date()
    if target is None:
        raise RuntimeError("无法获取目标交易日（网络异常），请检查网络后重试")
    target = _date_limit(target)
    codes = _normalize_codes(codes if codes is not None else _all_codes())
    if not codes:
        raise RuntimeError("获取股票列表失败，无法验证数据完整性")

    stamp = Path(_check_stamp_path())
    latest = _latest_date(target)
    with _connect() as conn:
        history_count, history_ratio = _check_history_coverage(conn, codes, target_date=target)
        _, count, ratio = _check_coverage(conn, codes, expected_date=target)
        if latest == target and ratio >= COVERAGE_GATE and history_ratio >= INIT_COVERAGE_GATE:
            # 已尝试补齐但上市不足 60 日的股票，当天不反复拉取。名单新增代码仍需补数。
            checked = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else None
            complete = history_count == len(codes)
            if not complete and _stamp_matches_target(checked, target, latest):
                present = {row[0] for row in conn.execute(
                    "SELECT DISTINCT code FROM DailyQuote WHERE trade_date <= ?", (target,)
                )}
                complete = present.issuperset(codes)
            if complete:
                conn.execute("DELETE FROM DailyQuote WHERE trade_date > ?", (target,))
                if progress:
                    print(f"日线已更新至 {target}，覆盖 {count}/{len(codes)} 只")
                return target

    if latest is None or history_ratio < INIT_COVERAGE_GATE:
        if progress:
            print(f"具备 {HISTORY_MIN_ROWS} 行历史的股票 {history_count}/{len(codes)}，开始全量初始化")
        if not full_init(progress, codes=codes, target_date=target):
            raise RuntimeError("初始化历史数据失败")
    elif not incremental_update(progress, target_date=target, codes=codes):
        raise RuntimeError(f"更新目标交易日 {target} 失败")

    stamp.write_text(target, encoding="utf-8")
    return target


def fetch_quotes_frame(code, start=None, end=None):
    """本地库按代码读取日线，返回标准列 DataFrame（过滤非法 OHLCV）。"""
    params: list = [str(code)]
    clause = "code = ?"
    if start is not None:
        clause += " AND trade_date >= ?"
        params.append(str(start))
    if end is not None:
        clause += " AND trade_date <= ?"
        params.append(str(end))
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {', '.join(_QUOTE_COLUMNS)} FROM DailyQuote "
            f"WHERE {clause} ORDER BY trade_date",
            params,
        ).fetchall()
    return _sanitize_quote_frame(pd.DataFrame(rows, columns=_QUOTE_COLUMNS))


def fetch_quotes(code, start):
    """adata 拉取单只日线并清洗为标准列 DataFrame。

    返回 (frame, error)；供 watch_advice 等技术面取证作为末选数据源。
    """
    _code, rows, err = _fetch_one(code, start)
    if err is not None:
        return pd.DataFrame(columns=_QUOTE_COLUMNS), err
    frame = pd.DataFrame(rows, columns=_QUOTE_COLUMNS)
    return _sanitize_quote_frame(frame), None


def load_all(min_rows=HISTORY_MIN_ROWS, target_date=None):
    """按代码加载日线。指定筛选日时排除停牌或未更新至该日的股票。"""
    query = "SELECT * FROM DailyQuote"
    params = []
    if target_date is not None:
        query += " WHERE trade_date <= ?"
        target_date = _date_limit(target_date)
        params.append(target_date)
    query += " ORDER BY code, trade_date"
    with _connect() as conn:
        df = pd.read_sql(query, conn, params=params)
    df = _sanitize_quote_frame(df)
    if df.empty:
        return {}
    return {
        code: group.reset_index(drop=True)
        for code, group in df.groupby("code")
        if len(group) >= min_rows and (target_date is None or group["trade_date"].iat[-1] == target_date)
    }
