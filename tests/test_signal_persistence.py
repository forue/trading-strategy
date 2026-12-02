"""信号持久化回归测试：日级状态表、共享查询层、重试与待补录队列

这些测试不依赖真实 PG：通过 mock connect / _connect 验证 SQL 与重试行为。
"""
import json
from types import SimpleNamespace

import pytest

from services.strategy.app import signal_tracker
from shared import signal_store


class FakeCursor:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeConn:
    def __init__(self, rows=None, fail_execute=False):
        self.cur = FakeCursor(rows)
        self.committed = False
        self.closed = False
        self.fail_execute = fail_execute

    def cursor(self, cursor_factory=None):
        return self.cur

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


@pytest.fixture
def settings():
    return SimpleNamespace(
        postgres_host="localhost", postgres_port=5432, postgres_db="test",
        postgres_user="test", postgres_password="test",
    )


def test_build_day_records_marks_empty_and_held(monkeypatch, settings):
    """PG 行转换为前端标记：EMPTY / HELD 与真实信号互斥。"""
    signals = [{
        "signal_date": "2026-11-25", "strategy_type": "AGGRESSIVE",
        "sector_code": "BK001", "sector_name": "半导体", "direction": "BUY",
        "position_ratio": 0.25, "score": 80.0, "reason": "买入",
    }]
    statuses = [
        {"signal_date": "2026-11-24", "strategy_type": "AGGRESSIVE",
         "position_status": "EMPTY", "market_regime": "BEAR",
         "empty_reason": "市场判定熊市"},
        {"signal_date": "2026-11-25", "strategy_type": "AGGRESSIVE",
         "position_status": "HOLD", "market_regime": "BULL", "empty_reason": ""},
        {"signal_date": "2026-11-26", "strategy_type": "AGGRESSIVE",
         "position_status": "HOLD", "market_regime": "BULL", "empty_reason": ""},
    ]

    records = signal_store.build_day_records(statuses, signals)

    assert records["2026-11-24"][0]["direction"] == "EMPTY"
    assert records["2026-11-24"][0]["is_empty_position"] is True
    # 当日有真实信号时不再叠加 HELD 标记
    assert [r["direction"] for r in records["2026-11-25"]] == ["BUY"]
    assert records["2026-11-26"][0]["direction"] == "HELD"
    assert records["2026-11-26"][0]["is_held_position"] is True


def test_query_signals_returns_empty_on_pg_failure(monkeypatch, settings):
    """PG 不可用时返回空列表（接口降级到 Redis），不抛异常"""
    def _fail(*args, **kwargs):
        raise ConnectionError("pg down")

    monkeypatch.setattr(signal_store, "connect", _fail)

    assert signal_store.query_signals(settings, 1, "MODERATE", "2026-11-01", "2026-11-30") == []
    assert signal_store.query_daily_status(settings, 1, "MODERATE", "2026-11-01", "2026-11-30") == []


def test_save_daily_status_retries_and_enqueues(monkeypatch, tmp_path):
    """日级状态落库失败 3 次后写入待补录队列"""
    calls = {"n": 0}

    def _fail():
        calls["n"] += 1
        raise RuntimeError("pg down")

    monkeypatch.setattr(signal_tracker, "_PG_WRITE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(signal_tracker, "_PENDING_DIR", tmp_path)
    monkeypatch.setattr(signal_tracker, "_PENDING_FILE", tmp_path / "pending.jsonl")

    ok = signal_tracker._pg_write_with_retry(
        "signal_daily_status", {"user_id": 1}, _fail,
    )

    assert ok is False
    assert calls["n"] == 3
    pending = (tmp_path / "pending.jsonl").read_text(encoding="utf-8")
    assert json.loads(pending)["kind"] == "signal_daily_status"


def test_replay_pending_writes_without_re_enqueue(monkeypatch, tmp_path):
    """重放成功时清空队列；失败时不重复追加"""
    pending = tmp_path / "pending.jsonl"
    pending.write_text(
        json.dumps({"kind": "signal_daily_status", "user_id": 1,
                    "strategy_type": "MODERATE", "signal_date": "2026-11-25",
                    "position_status": "EMPTY", "market_regime": "BEAR",
                    "empty_reason": "测试"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(signal_tracker, "_PENDING_FILE", pending)
    monkeypatch.setattr(signal_tracker, "save_daily_status", lambda *a, **kw: True)

    assert signal_tracker.replay_pending_writes() == 1
    assert not pending.exists()
