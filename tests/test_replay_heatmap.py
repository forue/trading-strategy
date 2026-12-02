"""板块资金流热力图口径：days 表示最近 N 个有数据的交易日，而非自然日。"""
from fastapi.testclient import TestClient

from services.strategy.app import main as strategy_main
import services.strategy.app.replay_router as replay_router


TRADING_DATES = [
    "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26",
    "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02",
]


class FakeInflux:
    """用固定交易日序列模拟 InfluxDB，便于精确断言窗口边界。"""

    def __init__(self, dates=None):
        self.dates = list(TRADING_DATES if dates is None else dates)

    def get_trading_dates(self):
        return list(self.dates)

    def query_daily_sectors(self, start_date, end_date):
        data = {}
        for i, day in enumerate(self.dates):
            if start_date <= day <= end_date:
                data[day] = [
                    {"sector_name": "甲", "main_net_inflow": float(i), "index_change_pct": 1.0},
                    {"sector_name": "乙", "main_net_inflow": float(i + 10), "index_change_pct": 2.0},
                ]
        return data


def _client(monkeypatch, fake):
    monkeypatch.setattr(replay_router, "influx_query", fake)
    return TestClient(strategy_main.app)


def test_heatmap_uses_last_n_trading_days(monkeypatch):
    client = _client(monkeypatch, FakeInflux())
    resp = client.get("/data/replay/heatmap", params={"days": 3})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["dates"] == TRADING_DATES[-3:]
    assert all(day in TRADING_DATES for day in data["dates"])
    # 每个板块在 3 个交易日上取均值：甲 = (6+7+8)/3 = 7，乙 = 17
    by_name = {item["sector_name"]: item for item in data["sectors"]}
    assert by_name["甲"]["main_net_inflow"] == 7.0
    assert by_name["乙"]["main_net_inflow"] == 17.0
    assert by_name["乙"]["days"] == 3


def test_heatmap_clamps_to_available_trading_days(monkeypatch):
    client = _client(monkeypatch, FakeInflux())
    resp = client.get("/data/replay/heatmap", params={"days": 99})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["dates"] == TRADING_DATES


def test_heatmap_sorted_by_net_inflow_desc(monkeypatch):
    client = _client(monkeypatch, FakeInflux())
    resp = client.get("/data/replay/heatmap", params={"days": 5})
    inflows = [item["main_net_inflow"] for item in resp.json()["data"]["sectors"]]
    assert inflows == sorted(inflows, reverse=True)


def test_heatmap_empty_when_no_trading_days(monkeypatch):
    client = _client(monkeypatch, FakeInflux(dates=[]))
    resp = client.get("/data/replay/heatmap", params={"days": 5})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["dates"] == []
    assert data["sectors"] == []
