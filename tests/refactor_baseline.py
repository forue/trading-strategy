"""重构基线工具：生成并校验端点快照与回测黄金样本。

在 strategy 容器内运行：
    python /app/tests_refactor/refactor_baseline.py snapshot
    python /app/tests_refactor/refactor_baseline.py verify

走真实 HTTP /backtest 端点（不经缓存），快照写入同目录 baseline.json。
"""
import hashlib
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/app")
from app.main import app

BASE = "http://localhost:8002"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baseline.json")

# 四组黄金样本：均为库中有真实数据的区间，覆盖不同市场阶段与策略类型
SCENARIOS = [
    {"name": "autumn26", "start": "2026-09-01", "end": "2026-10-31", "strategy": "MODERATE"},
    {"name": "spring26", "start": "2026-04-01", "end": "2026-05-31", "strategy": "CONSERVATIVE"},
    {"name": "winter26", "start": "2026-01-01", "end": "2026-02-28", "strategy": "AGGRESSIVE"},
    {"name": "autumn25", "start": "2025-09-01", "end": "2025-10-31", "strategy": "MODERATE"},
]

METRIC_KEYS = ("total_return", "annual_return", "max_drawdown", "sharpe_ratio",
               "win_rate", "trade_count", "trade_count_actual")


def _route_snapshot():
    routes = set()
    for r in app.routes:
        for m in (getattr(r, "methods", None) or []):
            if m in ("HEAD", "OPTIONS"):
                continue
            routes.add(f"{m} {getattr(r, 'path', '?')}")
    return sorted(routes)


def _canonical(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _canonical(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_canonical(v) for v in obj]
    return obj


def _digest(obj):
    return hashlib.sha256(
        json.dumps(_canonical(obj), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _backtest(sc):
    body = json.dumps({
        "strategy_type": sc["strategy"],
        "start_date": sc["start"],
        "end_date": sc["end"],
        "initial_capital": 1000000.0,
    }).encode()
    req = urllib.request.Request(
        BASE + "/backtest", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Internal-Token": os.getenv("INTERNAL_TOKEN", "10da878f447f5517275ddc784280e8eeda63a884c0ff88e9")},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        # 业务错误也封装在 JSON body（如 {"code":404,"message":"没有可用的历史数据"}）
        payload = json.loads(e.read())
        raise RuntimeError(f"回测请求失败: code={payload.get('code')} msg={payload.get('message')}")
    if payload.get("code") != 200:
        raise RuntimeError(f"回测返回异常: {payload.get('message')}")
    data = payload["data"]
    # position_changes 在容器重启后连动作/标的/日期都非确定性（数据层种子
    # 或板块映射重建所致），不适合做跨重启基线。nav_curve 是逐日净值精确值，
    # 已完整覆盖所有交易决策的影响——调仓逻辑一旦变化，nav 必然变化。
    return {
        "nav_count": len(data.get("nav_curve", [])),
        "nav_digest": _digest(data.get("nav_curve", [])),
        "metrics": {k: round(float(data.get(k) or 0), 6) for k in METRIC_KEYS},
        "metrics_digest": _digest({k: data.get(k) for k in METRIC_KEYS}),
    }


def snapshot():
    base = {"routes": _route_snapshot(), "scenarios": {}}
    for sc in SCENARIOS:
        rec = _backtest(sc)
        base["scenarios"][sc["name"]] = rec
        print(f"[SNAPSHOT] {sc['name']}: nav={rec['nav_count']} metrics={rec['metrics']}")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    print(f"[SNAPSHOT] saved {OUT}; routes={len(base['routes'])}")


def verify():
    with open(OUT, "r", encoding="utf-8") as f:
        base = json.load(f)
    ok = True
    now_routes = _route_snapshot()
    if now_routes != base["routes"]:
        ok = False
        print("[FAIL] routes changed")
        print("  removed:", sorted(set(base["routes"]) - set(now_routes)))
        print("  added:", sorted(set(now_routes) - set(base["routes"])))
    else:
        print(f"[PASS] routes unchanged: {len(now_routes)}")

    for sc in SCENARIOS:
        got = _backtest(sc)
        exp = base["scenarios"][sc["name"]]
        for k in ("nav_count", "nav_digest", "metrics_digest"):
            if got[k] != exp[k]:
                ok = False
                print(f"[FAIL] {sc['name']}.{k}: expected={exp[k]} got={got[k]}")
        if got["metrics"] != exp["metrics"]:
            ok = False
            print(f"[FAIL] {sc['name']}.metrics: expected={exp['metrics']} got={got['metrics']}")
        if all(got[k] == exp[k] for k in ("nav_count", "nav_digest", "metrics_digest")):
            print(f"[PASS] {sc['name']}: nav/metrics identical")
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("snapshot", "verify"):
        print("usage: refactor_baseline.py snapshot|verify")
        sys.exit(2)
    (snapshot if sys.argv[1] == "snapshot" else verify)()
