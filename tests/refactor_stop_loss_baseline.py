"""止损策略专项门禁：为 7 个风控分支中的 6 个可触发策略固化黄金样本。

在 strategy 容器内运行：
    python /app/tests_refactor/refactor_stop_loss_baseline.py snapshot
    python /app/tests_refactor/refactor_stop_loss_baseline.py verify

样本选用真实数据 + 特定参数组合，确保每个策略独立触发（不被紧急退出抢占）。
"""
import hashlib
import json
import os
import sys
import urllib.request

BASE = "http://localhost:8002"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stop_loss_baseline.json")
TOKEN = os.getenv("INTERNAL_TOKEN", "10da878f447f5517275ddc784280e8eeda63a884c0ff88e9")

COMMON_OFF = dict(stop_loss=0, trailing_stop_loss=0, max_drawdown_stop=0,
                  benchmark_stop_loss=0, ma_stop_loss=0)

# (名称, 日期区间, 参数, 期望触发的关键词)
def _params(**overrides):
    p = dict(COMMON_OFF)
    p["stop_loss_mode"] = "fixed"
    p.update(overrides)
    return p

CASES = [
    ("trend_break", "2026-09-01", "2026-10-31",
     dict(stop_loss_mode="trend_break", trend_ma_days=60, ma_stop_loss=0.02), "趋势破位止损"),
    ("fixed_dd", "2026-09-01", "2026-10-31",
     _params(stop_loss=0.01), "固定回撤止损"),
    ("trailing", "2026-09-01", "2026-10-31",
     _params(trailing_stop_loss=0.01), "移动止损"),
    ("max_dd", "2026-09-01", "2026-10-31",
     _params(max_drawdown_stop=0.01), "最大回撤止损"),
    ("benchmark", "2026-04-01", "2026-05-31",
     _params(benchmark_stop_loss=0.01), "基准相对止损"),
    ("emergency", "2025-09-01", "2025-10-31",
     _params(), "紧急退出"),
]


def _digest(obj):
    s = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(s.encode()).hexdigest()


def _run(start, end, params):
    body = json.dumps({
        "strategy_type": "MODERATE", "start_date": start, "end_date": end,
        "initial_capital": 1000000.0, "params": params,
    }).encode()
    req = urllib.request.Request(BASE + "/backtest", data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Internal-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read())["data"]


def collect():
    out = {}
    for name, start, end, params, keyword in CASES:
        d = _run(start, end, params)
        nav = d.get("nav_curve", [])
        reasons = [c.get("reason", "") for c in d.get("position_changes", [])]
        triggered = [r for r in reasons if keyword in r]
        if not triggered:
            raise RuntimeError(f"{name}: 未触发 {keyword}，样本失效")
        out[name] = {
            "start": start, "end": end, "params": params, "keyword": keyword,
            "trigger_count": len(triggered),
            "trigger_digest": _digest(triggered),
            "nav_digest": _digest(nav),
            "metrics": {k: round(float(d.get(k) or 0), 6)
                        for k in ("total_return", "max_drawdown", "trade_count", "trade_count_actual")},
        }
        print(f"[GATE] {name}: {len(triggered)} triggers, nav_digest={out[name]['nav_digest'][:12]}")
    return out


def snapshot():
    base = collect()
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    print(f"[SNAPSHOT] saved {OUT}: {len(base)} cases")


def verify():
    with open(OUT, "r", encoding="utf-8") as f:
        base = json.load(f)
    ok = True
    for name, start, end, params, keyword in CASES:
        d = _run(start, end, params)
        nav = d.get("nav_curve", [])
        reasons = [c.get("reason", "") for c in d.get("position_changes", [])]
        triggered = [r for r in reasons if keyword in r]
        exp = base[name]
        checks = {
            "trigger_count": len(triggered),
            "trigger_digest": _digest(triggered),
            "nav_digest": _digest(nav),
            "metrics": {k: round(float(d.get(k) or 0), 6)
                        for k in ("total_return", "max_drawdown", "trade_count", "trade_count_actual")},
        }
        for k, v in checks.items():
            if v != exp[k]:
                ok = False
                print(f"[FAIL] {name}.{k}: expected={exp[k]} got={v}")
        if all(v == exp[k] for k, v in checks.items()):
            print(f"[PASS] {name}: 触发{len(triggered)}次, nav/指标一致")
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("snapshot", "verify"):
        print("usage: refactor_stop_loss_baseline.py snapshot|verify")
        sys.exit(2)
    (snapshot if sys.argv[1] == "snapshot" else verify)()
