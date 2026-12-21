"""日复盘首批行情。独立运行 python -m stocks.ai.daily_review 只取行情，不调用模型。"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from stocks import review_data
from stocks.ai import tools
from stocks.util import load_dotenv

# 先启动耗时长的扫描。龙头要等主线确定，新闻和问财按需补证。
MARKET_TOOLS = (
    "rot", "strength", "rank", "etf", "crowd",
    "mood", "watch_advice", "hot", "style", "list",
)


def _fetch(name):
    started = time.perf_counter()
    result = tools.call(name)
    if name == "rot" and result["ok"]:
        groups = result["data"]
        result = {
            **result,
            "group_counts": {k: len(rows) for k, rows in groups.items()},
            "data": {k: rows[:10] for k, rows in groups.items()},
        }
    return result, time.perf_counter() - started


def collect(*, timing=False):
    """同一轮取证共用行情，单项失败保留工具返回的缺口。"""
    started = time.perf_counter()
    with (
        review_data.snapshot() as counts,
        tools.quiet_batch(),
        ThreadPoolExecutor(max_workers=5) as pool,
    ):
        fetched = dict(zip(MARKET_TOOLS, pool.map(_fetch, MARKET_TOOLS)))
        review_data.discard_failures()
    results = {name: result for name, (result, _) in fetched.items()}
    if timing:
        seconds = time.perf_counter() - started
        details = " ".join(f"{k}={t:.2f}s" for k, (_, t) in fetched.items())
        size = len(tools.dumps(results).encode())
        print(f"行情总耗时 {seconds:.2f}s，{size} 字节，{details}", file=sys.stderr)
        if counts:
            summary = " ".join(f"{name}={n}" for name, n in counts.items())
            print(f"共享行情 {summary}", file=sys.stderr)
    return results


if __name__ == "__main__":
    load_dotenv()
    print(tools.dumps(collect(timing=True)))
