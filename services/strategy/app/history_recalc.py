"""隔离的历史信号重算工具：回填 Redis/PG 缺失日期，不产生任何生产副作用。

与 POST /calculate 的本质区别：
- /calculate 读当前持仓 Redis、读 TTL 缓存的 regime/清仓留痕、写生产键、广播 signal.generated
- 本模块从 PG 已持久化的信号序列重建历史持仓与 regime，只写"回填目标表"，
  不写信号/持仓 Redis、不发通知、不动 fund 实盘、不覆盖已有 PG 行

历史持仓重建：从 trade_signals 按日期推演（BUY 建仓、SELL 平仓），
这与前端日历 effectivePosition() 的口径一致——虚拟持仓本就是信号推演出来的，
不是 fund 的真实成交（fund 侧 positions/trades 常为空或有偏差）。

历史 regime 重建：优先从 signal_daily_status.market_regime 读取（已持久化），
缺失时降级为空（熊市连续确认可能失真，报告中标注）。

输出写入 history_recalc_results 表（只读备份），供人工核对后再决定是否回填生产表。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from loguru import logger

from . import signal_tracker
from .config import settings
from .models import StrategyType, TradeSignal


CREATE_RECALC_TABLE = """
CREATE TABLE IF NOT EXISTS history_recalc_results (
    id BIGSERIAL PRIMARY KEY,
    run_id VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    strategy_type VARCHAR(20) NOT NULL,
    signal_date DATE NOT NULL,
    sector_code VARCHAR(20),
    sector_name VARCHAR(50),
    etf_code VARCHAR(20),
    etf_name VARCHAR(50),
    direction VARCHAR(10),
    position_ratio DECIMAL(5,4),
    score DECIMAL(10,4),
    reason TEXT,
    position_status VARCHAR(10),
    market_regime VARCHAR(20),
    empty_reason TEXT,
    computed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_recalc_run UNIQUE(run_id, user_id, strategy_type, signal_date, sector_code, direction)
)
"""


def _connect():
    return signal_tracker._connect()


def ensure_table() -> None:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_RECALC_TABLE)
            # 老库补列：重算结果需保留 ETF 代号，回填生产表时才不会清空
            cur.execute("ALTER TABLE history_recalc_results ADD COLUMN IF NOT EXISTS etf_code VARCHAR(20)")
            cur.execute("ALTER TABLE history_recalc_results ADD COLUMN IF NOT EXISTS etf_name VARCHAR(50)")
        conn.commit()
    finally:
        conn.close()


def load_pg_signals(
    user_id: int, strategy_type: str, start_date: str, end_date: str,
) -> dict[str, list[dict]]:
    """从 PG 读取已持久化的信号，按日期分组。仅用于推演持仓，不修改。"""
    from shared import signal_store

    rows = signal_store.query_signals(settings, user_id, strategy_type, start_date, end_date)
    by_date: dict[str, list[dict]] = {}
    for row in rows:
        by_date.setdefault(row["signal_date"], []).append(row)
    return by_date


def replay_positions(
    signals_by_date: dict[str, list[dict]], as_of_date: str,
) -> tuple[dict[str, float], list[dict]]:
    """从 as_of_date 之前的信号序列推演持仓。

    语义：策略信号表达的是"目标持仓"而非增量交易。
    - 若某日有 BUY 信号：该日收盘后持仓 = 这些 BUY 的板块（完整替换）
    - 若某日只有 SELL：从当前持仓中移除对应板块
    - 若某日无信号：维持前一日持仓

    因此以"最近一次有 BUY 信号的日期"为基准，再叠加其后的 SELL，
    而不是累积所有历史 BUY（那会残留早已被替换的板块）。
    """
    positions: dict[str, float] = {}
    clears: list[dict] = []
    dates = sorted(d for d in signals_by_date if d < as_of_date)
    for date in dates:
        day_signals = signals_by_date[date]
        buys = [s for s in day_signals if s.get("direction") == "BUY" and s.get("sector_code")]
        sells = [s for s in day_signals if s.get("direction") == "SELL" and s.get("sector_code")]
        if buys:
            # BUY 信号代表目标组合，直接替换（部分调仓时也以新 BUY 集合为准）
            positions = {
                s["sector_code"]: float(s.get("position_ratio") or 0)
                for s in buys
            }
        for s in sells:
            positions.pop(s["sector_code"], None)
            if "清仓" in str(s.get("reason") or ""):
                clears.append(s)
    return positions, clears[-10:]


def load_regime_history(
    user_id: int, strategy_type: str, before_date: str, days: int = 10,
) -> list[str]:
    """从 PG signal_daily_status 读取 before_date 前的 regime 序列（升序）。

    Redis 的 regime 键 TTL 30 天已过期，PG 是唯一可靠来源。
    """
    from datetime import timedelta

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT signal_date::text, market_regime
                FROM signal_daily_status
                WHERE user_id = %s AND strategy_type = %s
                  AND signal_date < %s AND signal_date >= %s
                  AND market_regime IS NOT NULL AND market_regime != ''
                ORDER BY signal_date DESC LIMIT %s
            """, (
                int(user_id), strategy_type, before_date,
                (datetime.strptime(before_date, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d"),
                days,
            ))
            rows = cur.fetchall()
        return [r[1] for r in reversed(rows)]
    except Exception as e:
        logger.warning(f"从 PG 读取 regime 历史失败: {e}")
        return []
    finally:
        conn.close()


def compute_history_signals(
    user_id: int,
    strategy_type: StrategyType,
    signal_date: str,
    scoring_model,
    config,
    sector_snapshot: list[dict],
    history_cache: dict[str, Any],
    signals_by_date: dict[str, list[dict]],
) -> dict:
    """单日隔离重算：复用 scoring_model.calculate_daily_signals，全部输入来自历史快照。

    Args:
        history_cache: {code: [{date, open, close}, ...]} 历史 K 线，供因子计算
        signals_by_date: PG 中该账号该策略的全部历史信号，用于推演持仓

    Returns:
        {signals, position_status, market_regime, empty_reason, diagnostics, positions_used}
    """
    from bisect import bisect_right

    # 1. 从 PG 信号推演当日开盘前的持仓（只消费 signal_date 之前的信号）
    positions, _clears = replay_positions(signals_by_date, signal_date)

    # 2. 从 PG 读取 regime 历史（替代过期的 Redis）
    regime_history = load_regime_history(user_id, strategy_type.value, signal_date)

    # 3. 为板块快照补充截断到 signal_date 的历史序列（防止未来函数）
    for sector in sector_snapshot:
        code = sector.get("sector_code")
        rows = history_cache.get(code) or []
        dates = [str(r.get("date", ""))[:10] for r in rows]
        sector["_history"] = rows[:bisect_right(dates, signal_date)]
        if not sector.get("date"):
            sector["date"] = signal_date

    # 4. 调用真实评分逻辑（与生产完全同口径）
    diagnostics: dict = {}
    signals: list[TradeSignal] = scoring_model.calculate_daily_signals(
        sector_data=sector_snapshot,
        strategy_type=strategy_type,
        params=config.params,
        signal_date=signal_date,
        current_positions=positions,
        regime_history=regime_history,
        diagnostics=diagnostics,
    )

    # 5. 推导日级状态（与 main.py:848-868 同口径）
    buy_signals = [s for s in signals if s.direction.value == "BUY"]
    sell_signals = [s for s in signals if s.direction.value == "SELL"]
    regime = diagnostics.get("market_regime", "")
    breadth = diagnostics.get("breadth_detail", "")
    if buy_signals:
        position_status, empty_reason = "HOLD", ""
    elif sell_signals:
        position_status, empty_reason = "EMPTY", (
            f"市场转弱触发清仓（{breadth}）" if breadth else "市场转弱触发清仓"
        )
    elif positions:
        position_status, empty_reason = "HOLD", ""
    else:
        position_status = "EMPTY"
        empty_reason = (
            f"市场判定熊市，空仓观望（{breadth}）" if regime == "BEAR"
            else (f"无板块满足买入条件（{breadth}）" if breadth else "无板块满足买入条件")
        )

    return {
        "signals": [s.model_dump() for s in signals],
        "position_status": position_status,
        "market_regime": regime,
        "empty_reason": empty_reason,
        "diagnostics": diagnostics,
        "positions_used": positions,
        "regime_history_used": regime_history,
    }


def save_recalc_results(
    run_id: str, user_id: int, strategy_type: str, signal_date: str, result: dict,
) -> int:
    """把重算结果写入独立表（不碰 trade_signals / signal_daily_status）。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            rows = []
            sigs = result["signals"]
            if sigs:
                for s in sigs:
                    rows.append((
                        run_id, int(user_id), strategy_type, signal_date,
                        s.get("sector_code", ""), s.get("sector_name", ""),
                        s.get("etf_code"), s.get("etf_name"),
                        s.get("direction", ""), float(s.get("position_ratio") or 0),
                        float(s.get("score") or 0), s.get("reason", ""),
                        result["position_status"], result["market_regime"], result["empty_reason"],
                    ))
            else:
                rows.append((
                    run_id, int(user_id), strategy_type, signal_date,
                    "", "", None, None, result["position_status"], 0, 0, result["empty_reason"],
                    result["position_status"], result["market_regime"], result["empty_reason"],
                ))
            from psycopg2.extras import execute_values
            execute_values(cur, """
                INSERT INTO history_recalc_results
                    (run_id, user_id, strategy_type, signal_date, sector_code, sector_name,
                     etf_code, etf_name, direction, position_ratio, score, reason, position_status,
                     market_regime, empty_reason)
                VALUES %s
                ON CONFLICT (run_id, user_id, strategy_type, signal_date, sector_code, direction)
                DO UPDATE SET
                    position_ratio = EXCLUDED.position_ratio,
                    score = EXCLUDED.score,
                    reason = EXCLUDED.reason,
                    position_status = EXCLUDED.position_status,
                    market_regime = EXCLUDED.market_regime,
                    empty_reason = EXCLUDED.empty_reason,
                    computed_at = CURRENT_TIMESTAMP
            """, rows)
        conn.commit()
        return len(rows)
    except Exception as e:
        logger.error(f"保存重算结果失败: {e}")
        return 0
    finally:
        conn.close()


def apply_recalc_to_production(
    run_id: str, start_date: str, end_date: str,
    user_id: int | None = None, strategy_type: str | None = None,
) -> dict:
    """把隔离重算结果回填到生产表（trade_signals / signal_daily_status）。

    仅回填重算表中"已确认"的日期，不触碰其它日期；按业务唯一键幂等覆盖。
    调用前应先清理该日期的生产数据（本函数只新增/覆盖，不删除多余行）。
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            sql = """
                SELECT user_id, strategy_type, signal_date::text,
                       sector_code, sector_name, etf_code, etf_name, direction, position_ratio::float,
                       score::float, reason, position_status, market_regime, empty_reason
                FROM history_recalc_results
                WHERE run_id = %s AND signal_date BETWEEN %s AND %s
            """
            params: list = [run_id, start_date, end_date]
            if user_id is not None:
                sql += " AND user_id = %s"
                params.append(int(user_id))
            if strategy_type is not None:
                sql += " AND strategy_type = %s"
                params.append(strategy_type)
            sql += " ORDER BY signal_date, user_id, strategy_type"
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()

    from collections import defaultdict
    by_day: dict[tuple, list] = defaultdict(list)
    for r in rows:
        (uid, st, date_str, code, name, etf_code, etf_name, direction, ratio, score, reason,
         pos_status, regime, empty_reason) = r
        by_day[(uid, st, date_str)].append({
            "code": code, "name": name, "etf_code": etf_code, "etf_name": etf_name,
            "direction": direction, "ratio": ratio,
            "score": score, "reason": reason, "position_status": pos_status,
            "regime": regime, "empty_reason": empty_reason,
        })

    # M11：单事务回填 + 先清理目标日期旧行，避免中途失败留下半成品或重复行。
    # 原来逐条 save_signals/save_daily_status 各自开连接、各自提交，无原子性。
    applied = {"days": 0, "signals": 0, "statuses": 0}
    conn = _connect()
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            for (uid, st, date_str), items in by_day.items():
                # 先删除该账号/策略/日期的旧生产行，保证回填结果与重算完全一致
                cur.execute(
                    "DELETE FROM trade_signals WHERE user_id=%s AND strategy_type=%s AND signal_date=%s",
                    (uid, st, date_str),
                )
                cur.execute(
                    "DELETE FROM signal_daily_status WHERE user_id=%s AND strategy_type=%s AND signal_date=%s",
                    (uid, st, date_str),
                )
                real_signals = [
                    s for s in items if s["direction"] in ("BUY", "SELL") and s["code"]
                ]
                for s in real_signals:
                    cur.execute("""
                        INSERT INTO trade_signals
                            (user_id, signal_date, strategy_type, sector_code, sector_name,
                             etf_code, etf_name, direction, position_ratio, score, reason)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (user_id, strategy_type, signal_date, sector_code, direction)
                        DO UPDATE SET score=EXCLUDED.score, reason=EXCLUDED.reason,
                                      position_ratio=EXCLUDED.position_ratio, sector_name=EXCLUDED.sector_name,
                                      etf_code=EXCLUDED.etf_code, etf_name=EXCLUDED.etf_name
                    """, (uid, date_str, st, s["code"], s["name"], s["etf_code"], s["etf_name"],
                          s["direction"], s["ratio"], s["score"], s["reason"]))
                    applied["signals"] += 1

                status_row = items[0]
                status = status_row["position_status"]
                if status in ("EMPTY", "HOLD"):
                    cur.execute("""
                        INSERT INTO signal_daily_status
                            (user_id, strategy_type, signal_date, position_status,
                             market_regime, empty_reason)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (user_id, strategy_type, signal_date)
                        DO UPDATE SET position_status=EXCLUDED.position_status,
                                      market_regime=EXCLUDED.market_regime,
                                      empty_reason=EXCLUDED.empty_reason
                    """, (uid, st, date_str, status, status_row["regime"] or "",
                          status_row["empty_reason"] or ""))
                    applied["statuses"] += 1
                applied["days"] += 1
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("历史重算回填入库失败，已整体回滚")
        raise
    finally:
        conn.autocommit = True
        conn.close()
    logger.info(f"历史重算结果已回填生产表（单事务）: run={run_id} {applied}")
    return applied


def compare_with_production(
    user_id: int, strategy_type: str, signal_date: str, run_id: str,
) -> dict:
    """对比重算结果与生产 PG 数据，返回差异报告。"""
    from shared import signal_store

    prod = signal_store.query_signals(settings, user_id, strategy_type, signal_date, signal_date)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT sector_code, direction, position_ratio::float, score::float, reason
                FROM history_recalc_results
                WHERE run_id = %s AND user_id = %s AND strategy_type = %s AND signal_date = %s
                  AND sector_code != ''
            """, (run_id, int(user_id), strategy_type, signal_date))
            recalc = [
                {"sector_code": r[0], "direction": r[1], "position_ratio": r[2],
                 "score": r[3], "reason": r[4]}
                for r in cur.fetchall()
            ]
    finally:
        conn.close()

    def _key(s: dict) -> tuple:
        return (s.get("sector_code", ""), s.get("direction", ""))

    prod_map = {_key(s): s for s in prod}
    recalc_map = {_key(s): s for s in recalc}
    only_prod = sorted(set(prod_map) - set(recalc_map))
    only_recalc = sorted(set(recalc_map) - set(prod_map))
    changed = []
    for key in set(prod_map) & set(recalc_map):
        p, r = prod_map[key], recalc_map[key]
        diffs = {}
        if abs(float(p.get("position_ratio") or 0) - float(r.get("position_ratio") or 0)) > 1e-4:
            diffs["position_ratio"] = [p.get("position_ratio"), r.get("position_ratio")]
        if abs(float(p.get("score") or 0) - float(r.get("score") or 0)) > 1e-4:
            diffs["score"] = [p.get("score"), r.get("score")]
        if diffs:
            changed.append({"key": key, "diffs": diffs})
    return {
        "prod_count": len(prod), "recalc_count": len(recalc),
        "only_in_prod": only_prod, "only_in_recalc": only_recalc,
        "changed": sorted(changed),
        "identical": not only_prod and not only_recalc and not changed,
    }
