"""信号持久化查询层：从 PostgreSQL 读取长期历史信号与日级状态。

Redis 缓存（TTL 7 天）只用于当日热数据；历史复盘必须走本模块，
否则缓存过期后日历与历史接口会丢失数据。两个 Python 服务共用此实现，
避免策略服务与通知服务各自维护一套 SQL 口径。

连接由调用方传入 settings（需含 postgres_host/db/user/password/port），
避免共享库依赖具体服务的 config 模块。
"""
from __future__ import annotations

from typing import Any

import psycopg2
from psycopg2.extras import RealDictCursor
from loguru import logger


def connect(settings: Any) -> psycopg2.extensions.connection:
    """按调用方配置建立连接（调用频率低，不做连接池）"""
    return psycopg2.connect(
        host=settings.postgres_host,
        port=getattr(settings, "postgres_port", 5432),
        database=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password,
        connect_timeout=5,
    )


def query_signals(
    settings: Any, user_id: int, strategy_type: str,
    start_date: str, end_date: str,
) -> list[dict]:
    """查询 [start_date, end_date] 内的真实板块信号，signal_date 升序。"""
    conn = None
    try:
        conn = connect(settings)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT signal_date::text AS signal_date, strategy_type, sector_code,
                       sector_name, etf_code, etf_name,
                       direction, position_ratio::float AS position_ratio,
                       score::float AS score, reason, created_at::text AS created_at
                FROM trade_signals
                WHERE user_id = %s AND strategy_type = %s
                  AND signal_date BETWEEN %s AND %s
                ORDER BY signal_date, sector_code, direction
            """, (int(user_id), strategy_type, start_date, end_date))
            return [dict(row) for row in cur.fetchall()]
    except Exception as e:
        logger.error(f"查询持久化信号失败: {e}")
        return []
    finally:
        if conn is not None:
            conn.close()


def query_daily_status(
    settings: Any, user_id: int, strategy_type: str,
    start_date: str, end_date: str,
) -> list[dict]:
    """查询日级状态（EMPTY/HOLD），signal_date 升序。"""
    conn = None
    try:
        conn = connect(settings)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT signal_date::text AS signal_date, strategy_type, position_status,
                       market_regime, empty_reason, updated_at::text AS updated_at
                FROM signal_daily_status
                WHERE user_id = %s AND strategy_type = %s
                  AND signal_date BETWEEN %s AND %s
                ORDER BY signal_date
            """, (int(user_id), strategy_type, start_date, end_date))
            return [dict(row) for row in cur.fetchall()]
    except Exception as e:
        logger.error(f"查询日级状态失败: {e}")
        return []
    finally:
        if conn is not None:
            conn.close()


def build_day_records(statuses: list[dict], signals: list[dict]) -> dict[str, list[dict]]:
    """把 PG 行转换为前端兼容的按日期索引记录。

    EMPTY/HOLD 合成与 Redis 路径一致的标记记录（direction=EMPTY/HELD），
    前端 classifyCalendarDay / isEmptyPositionSignal / isHeldPositionSignal 无需改动。
    """
    records: dict[str, list[dict]] = {}
    by_date: dict[str, list[dict]] = {}
    for s in signals:
        d = s["signal_date"]
        records.setdefault(d, []).append({
            "signal_date": d,
            "strategy_type": s.get("strategy_type", ""),
            "sector_code": s.get("sector_code", ""),
            "sector_name": s.get("sector_name", ""),
            "etf_code": s.get("etf_code"),
            "etf_name": s.get("etf_name"),
            "direction": s.get("direction", ""),
            "position_ratio": float(s.get("position_ratio") or 0),
            "score": float(s.get("score") or 0),
            "reason": s.get("reason", ""),
        })
        by_date[d] = records[d]

    for st in statuses:
        d = st["signal_date"]
        # 当日已有真实信号时，不再叠加状态标记（日级状态只是对当日计算的补充描述）
        if d in by_date:
            continue
        status = st.get("position_status", "")
        if status not in ("EMPTY", "HOLD"):
            continue
        is_empty = status == "EMPTY"
        records.setdefault(d, []).append({
            "signal_date": d,
            "strategy_type": st.get("strategy_type", ""),
            "sector_code": "",
            "sector_name": "空仓" if is_empty else "持仓不变",
            "direction": "EMPTY" if is_empty else "HELD",
            "position_ratio": 0.0,
            "score": 0.0,
            "reason": (
                (st.get("empty_reason") or "当日空仓，无持仓信号")
                if is_empty else "当日无新信号，维持现有持仓"
            ),
            "is_empty_position": is_empty,
            "is_held_position": not is_empty,
            "market_regime": st.get("market_regime", ""),
        })
    return records
