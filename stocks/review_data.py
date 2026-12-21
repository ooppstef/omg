"""一次日复盘内共用只读行情，退出时释放所有快照。"""

from collections import Counter
from concurrent.futures import Future
from contextlib import contextmanager


_batch = None
_counts = Counter()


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


def active():
    return _batch is not None


def count(event):
    if active():
        _counts[event] += 1


def discard_failures():
    """首批取数结束后再清理失败项，供模型按需补查。"""
    for key, task in list(_batch.items()):
        value = None if task.exception() else task.result()
        if value is None or getattr(value, "empty", False):
            del _batch[key]


def shared(fetch, *args, **kwargs):
    """同一批工具同时请求相同数据时，只由第一个调用方取数。"""
    batch = _batch
    if batch is None:
        return fetch(*args, **kwargs)
    key = (fetch, args, tuple(sorted(kwargs.items())))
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
