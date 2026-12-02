"""信号日历回归测试：用户隔离、空仓标记边界、空响应语义

覆盖历史问题：
- 通知服务日历接口读取无 user 前缀的 Redis key，永远拿不到策略计算写入的数据
- 通知服务日历接口没有账号身份，跨账号可见
- 状态缺失/损坏时默认按 EMPTY 处理，导致历史日期被误标为空仓
- 前端在接口返回空数组时保留上一次加载的数据（本文件通过后端空响应契约验证）
"""
import importlib
import json
import os
import tempfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.strategy.app import main as strategy_main


class FakePipeline:
    def __init__(self, store: dict):
        self.store = store
        self.keys: list[str] = []

    def get(self, key: str):
        self.keys.append(key)
        return self

    def execute(self) -> list:
        return [self.store.get(key) for key in self.keys]


class FakeRedis:
    def __init__(self, initial: dict | None = None):
        self.store = dict(initial or {})

    def get(self, key: str):
        return self.store.get(key)

    def setex(self, key: str, ttl: int, value: str):
        self.store[key] = value
        return True

    def pipeline(self):
        return FakePipeline(self.store)


MONTH = "2026-11"
EMPTY_DAY = "2026-11-25"
NO_STATUS_DAY = "2026-11-26"
BROKEN_STATUS_DAY = "2026-11-27"


def _strategy_client(monkeypatch, store: dict, user_id: int = 1) -> TestClient:
    monkeypatch.setattr(strategy_main, "redis_mgr", FakeRedis(store))
    monkeypatch.setattr(
        strategy_main, "_resolve_actor",
        lambda authorization, internal_token=None: SimpleNamespace(user_id=user_id),
    )
    return TestClient(strategy_main.app)


def _notification_main():
    """按文件路径加载服务主模块；切到空目录避免根目录 .env 的 docker 变量
    触发 pydantic-settings 的 extra=forbid 校验。"""
    old_cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            return importlib.import_module("signal-notification.app.main")
        finally:
            os.chdir(old_cwd)


NOTIFICATION_MAIN = _notification_main()


def _notification_client(monkeypatch, store: dict, user_id: int = 1) -> TestClient:
    monkeypatch.setattr(NOTIFICATION_MAIN, "redis_mgr", FakeRedis(store))
    monkeypatch.setattr(NOTIFICATION_MAIN, "_resolve_user_id",
                        lambda authorization, internal_token=None: user_id)
    monkeypatch.setattr(NOTIFICATION_MAIN.settings, "internal_token", "")
    return TestClient(NOTIFICATION_MAIN.app)


CALENDAR_PATH = f"/signals/calendar?strategy_type=MODERATE&month={MONTH}"


@pytest.mark.parametrize("client_factory", [
    _strategy_client,
    _notification_client,
], ids=["strategy", "signal-notification"])
def test_calendar_reads_user_scoped_signals_only(monkeypatch, client_factory):
    """两个接口都必须只返回当前账号的信号，不能跨账号泄漏。"""
    mine = [{"sector_code": "MINE", "sector_name": "我的板块", "direction": "BUY"}]
    theirs = [{"sector_code": "OTHERS", "sector_name": "他人板块", "direction": "BUY"}]
    store = {
        f"user:1:signals:MODERATE:{EMPTY_DAY}": json.dumps(mine),
        f"user:2:signals:MODERATE:{EMPTY_DAY}": json.dumps(theirs),
    }

    resp = client_factory(monkeypatch, store, user_id=1).get(CALENDAR_PATH)

    assert resp.status_code == 200
    assert [s["sector_code"] for s in resp.json()["data"]] == ["MINE"]


@pytest.mark.parametrize("client_factory", [
    _strategy_client,
    _notification_client,
], ids=["strategy", "signal-notification"])
def test_calendar_emits_empty_only_for_explicit_status(monkeypatch, client_factory):
    """只有明确写入 EMPTY 状态的日期才输出空仓标记。

    - 空仓日：signals="[]" + status=EMPTY → 输出标记
    - 状态缺失：signals="[]" 但无 :status → 不输出（未计算/旧数据）
    - 状态损坏：:status 不是合法 JSON → 不输出（避免误标）
    """
    store = {
        f"user:1:signals:MODERATE:{EMPTY_DAY}": "[]",
        f"user:1:signals:MODERATE:{EMPTY_DAY}:status": json.dumps({
            "position_status": "EMPTY",
            "market_regime": "BEAR",
            "empty_reason": "市场判定熊市，空仓观望",
        }, ensure_ascii=False),
        f"user:1:signals:MODERATE:{NO_STATUS_DAY}": "[]",
        f"user:1:signals:MODERATE:{BROKEN_STATUS_DAY}": "[]",
        f"user:1:signals:MODERATE:{BROKEN_STATUS_DAY}:status": "{broken",
    }

    resp = client_factory(monkeypatch, store).get(CALENDAR_PATH)

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert [s["signal_date"] for s in data] == [EMPTY_DAY]
    assert data[0]["is_empty_position"] is True
    assert data[0]["direction"] == "EMPTY"
    assert data[0]["reason"] == "市场判定熊市，空仓观望"


@pytest.mark.parametrize("client_factory", [
    _strategy_client,
    _notification_client,
], ids=["strategy", "signal-notification"])
def test_calendar_emits_held_marker_for_no_new_signals(monkeypatch, client_factory):
    """HOLD + 空信号表示持仓维持不变，需输出 HELD 标记供前端判定"稳"。"""
    store = {
        f"user:1:signals:MODERATE:{NO_STATUS_DAY}": "[]",
        f"user:1:signals:MODERATE:{NO_STATUS_DAY}:status": json.dumps({
            "position_status": "HOLD", "market_regime": "BULL",
            "empty_reason": "", "signal_date": NO_STATUS_DAY,
        }, ensure_ascii=False),
    }

    resp = client_factory(monkeypatch, store).get(CALENDAR_PATH)

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 1
    assert data[0]["direction"] == "HELD"
    assert data[0]["is_held_position"] is True
    assert data[0]["is_empty_position"] is False


@pytest.mark.parametrize("client_factory", [
    _strategy_client,
    _notification_client,
], ids=["strategy", "signal-notification"])
def test_calendar_returns_empty_list_when_no_data(monkeypatch, client_factory):
    """没有任何缓存时返回空数组，前端据此清空旧数据。"""
    resp = client_factory(monkeypatch, {}).get(CALENDAR_PATH)

    assert resp.status_code == 200
    assert resp.json()["data"] == []
