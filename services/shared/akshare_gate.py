"""akshare 全局串行闸门（H13 根本修复）。

akshare 多个接口内部构造 py_mini_racer 的 V8 实例。V8 sandbox 不允许同一
进程内并发构造多个实例，否则触发 partition_address_space.cc 的 FATAL 断言
直接 abort 整个进程（退出码 133，Python try/except 无法捕获）。

实测：并发调用 ak.stock_a_ttm_lyr + ak.stock_index_pe_lg×2 → 必现崩溃；
同样调用串行执行 → 全部正常返回。

受影响的进程不止 ai-decision：data-collector 与 strategy 也 import akshare，
因此闸门必须下沉到共享库，三服务统一走此入口。
"""
from __future__ import annotations

import asyncio
import threading

# 唯一的进程级锁：异步路径与同步路径共用同一把锁，杜绝任一组合的 V8 并发构造。
_akshare_sync_lock = threading.RLock()


def akshare_sync_lock() -> threading.RLock:
    """同步上下文（scoring.py 等）直接 `with akshare_sync_lock():` 使用"""
    return _akshare_sync_lock


def akshare_lock() -> threading.RLock:
    """兼容别名：返回同一把进程锁"""
    return _akshare_sync_lock


async def run_akshare(func, *args, timeout: int = 20, **kwargs):
    """在线程池中执行 akshare 同步函数：进程内全局串行 + 超时控制。

    锁包裹在 executor 内的同步函数外层：这样异步路径与同步路径
    （with akshare_sync_lock）共用同一把 threading 锁，不会出现
    "一个 asyncio 调用 + 一个同步调用同时构造 V8"的漏网场景。
    wait_for 超时不会中断已持有的线程锁，但函数会自然释放，不会死锁。
    """
    def _guarded():
        with _akshare_sync_lock:
            return func(*args, **kwargs)

    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, _guarded),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        raise TimeoutError(f"AkShare 调用超时({timeout}s)")
