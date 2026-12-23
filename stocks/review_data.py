"""一次日复盘内共用只读行情，退出时释放所有快照。"""

from collections import Counter
from concurrent.futures import Future
from contextlib import contextmanager


_batch = None
_counts = Counter()
_stale = set()


@contextmanager
def snapshot():
    global _batch
    if active():
        yield _counts
        return
    _batch = {}
    _counts.clear()
    try:
        yield _counts
    finally:
        _batch = None
        _stale.clear()


def active():
    return _batch is not None


def count(event):
    if active():
        _counts[event] += 1


def has_errors(data):
    """工具可能按整份结果、逐只自选或逐日情绪返回错误。"""
    if isinstance(data, dict):
        if data.get("errors"):
            return True
        data = data.get("items")
    return isinstance(data, list) and any(
        isinstance(row, dict) and row.get("errors") for row in data
    )


def _key(fetch, args, kwargs):
    return fetch, args, tuple(sorted(kwargs.items()))


def mark_stale(fetch, *args, **kwargs):
    """保留首批共享，等各工具取数结束后一起清理错日快照。"""
    if active():
        _stale.add(_key(fetch, args, kwargs))


def discard_failures():
    """首批取数结束后清理失败或降级项，供模型按需补查。"""
    for key, task in list(_batch.items()):
        value = None if task.exception() else task.result()
        # 自选和强势榜共享的技术快照以 (None, 错误) 表示拉取失败。
        failed_tech = isinstance(value, tuple) and len(value) == 2 and value[0] is None
        if key in _stale or value is None or getattr(value, "empty", False) or failed_tech or has_errors(value):
            del _batch[key]
    _stale.clear()


def shared(fetch, *args, **kwargs):
    """同一批工具同时请求相同数据时，只由第一个调用方取数。"""
    batch = _batch
    if batch is None:
        return fetch(*args, **kwargs)
    key = _key(fetch, args, kwargs)
    pending = Future()
    result = batch.setdefault(key, pending)
    if result is pending:
        count("取数")
        try:
            result.set_result(fetch(*args, **kwargs))
        except BaseException as exc:
            result.set_exception(exc)
            count("取数异常")
            raise
    else:
        count("复用")
    return result.result()
