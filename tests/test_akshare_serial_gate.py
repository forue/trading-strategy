"""akshare 全局串行闸门回归测试。

py_mini_racer 的 V8 引擎在同一进程并发构造会触发 FATAL（进程 abort，退出码 133），
Python 层无法捕获。所有 akshare 同步调用必须经共享闸门串行执行。
本测试防止后续改动重新引入裸并发调用，或让异步/同步路径使用两把不同的锁。
"""
import asyncio
import importlib.util
import inspect
import sys
import threading
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "services"))
sys.path.insert(0, str(_ROOT))

from shared import akshare_lock, akshare_sync_lock, run_akshare

# 服务目录名含连字符，无法作为包导入，按文件路径加载
_MODULE_PATH = _ROOT / "services" / "ai-decision" / "app" / "external_data.py"
_spec = importlib.util.spec_from_file_location("external_data", _MODULE_PATH)
external_data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(external_data)


def test_no_bare_run_in_executor_in_external_data():
    """所有 akshare 调用必须走闸门，不允许裸 run_in_executor"""
    source = inspect.getsource(external_data)
    callsites = [
        line.strip()
        for line in source.splitlines()
        if "run_in_executor" in line and not line.strip().startswith("#")
    ]
    assert len(callsites) == 0, f"发现绕过闸门的裸 executor 调用: {callsites}"


def test_async_and_sync_paths_share_one_lock():
    """异步入口与同步入口必须共用同一把进程锁，否则会漏掉交叉并发场景"""
    assert akshare_lock() is akshare_sync_lock(), "异步与同步路径必须使用同一把锁"
    assert external_data._akshare_lock() is akshare_sync_lock(), "服务别名应指向共享锁"
    assert isinstance(akshare_sync_lock(), type(threading.RLock()))


def test_akshare_calls_are_globally_serialized():
    """并发调用时，同一时刻只有一个 akshare 同步函数在执行"""
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_akshare(i):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        import time
        time.sleep(0.02)
        with lock:
            active -= 1
        return i

    async def scenario():
        return await asyncio.gather(
            run_akshare(fake_akshare, 1, timeout=5),
            run_akshare(fake_akshare, 2, timeout=5),
            run_akshare(fake_akshare, 3, timeout=5),
        )

    results = asyncio.run(scenario())

    assert sorted(results) == [1, 2, 3]
    assert peak == 1, f"akshare 闸门必须串行，实测峰值并发 {peak}"


def test_timeout_releases_lock():
    """超时的 akshare 调用必须释放锁，否则后续调用全部卡死"""

    def slow():
        import time
        time.sleep(0.4)
        return "slow"

    async def scenario():
        with pytest.raises(TimeoutError):
            await run_akshare(slow, timeout=0.05)
        # 锁已释放：后续调用应能立即拿到锁并完成
        return await run_akshare(lambda: "ok", timeout=2)

    assert asyncio.run(scenario()) == "ok"
