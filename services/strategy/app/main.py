"""策略引擎服务 - FastAPI主应用"""
import sys
import os
import asyncio
import calendar
import hashlib
import json
import threading
import time
import uuid
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from loguru import logger

# 添加共享库路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared import (
    ADMIN_USER_ID,
    AuthError,
    get_current_user,
    install_exception_handlers,
    resolve_actor,
    set_jwt_secret,
    success_response,
    user_scope,
    signal_store,
)

from .config import settings
from .models import (
    StrategyType, StrategyParams, StrategyConfig,
    TradeSignal, BacktestRequest, BacktestResult,
    FactorAnalyzeRequest, SignalDirection,
)
from .scoring import scoring_model
from .influx_query import influx_query
from .stock_sense import router as stock_sense_router
from .replay_router import router as replay_router
from .admin_router import create_admin_router
from .config_router import create_config_router
from .factors_router import router as factors_router
from .backtest_utils import (
    _calc_trade_cost, _safe_num, _resolve_daily_prices,
    _summarize_nav_curve, _empty_backtest_result, _load_sector_history_cache,
    TRADING_DAYS_PER_YEAR,
)
from .backtest_engine import _run_backtest_core
from . import signal_tracker, workshop
from shared import RabbitMQManager, RedisManager

# 配置日志
logger.remove()
logger.add(sys.stderr, level=settings.log_level)

# 初始化连接管理器
rmq = RabbitMQManager()
redis_mgr = RedisManager()

# 与 auth 服务共用密钥，本地验签即可识别当前用户
set_jwt_secret(settings.jwt_secret)


def _require_user(authorization: str | None):
    """解析当前登录用户，缺失或无效时返回 401"""
    try:
        return get_current_user(authorization)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))


class _SystemActor:
    """内部服务调用者：数据归属管理员账号（保留别名，兼容既有引用）"""

    user_id = ADMIN_USER_ID
    username = "system"
    role = "ADMIN"


def _resolve_actor(authorization: str | None, internal_token: str | None = None):
    """确定本次请求的数据归属账号（统一到 shared.resolve_actor，杜绝 fail-open）。

    浏览器请求走 JWT；调度器 / mcp-agent / ai-decision 用 X-Internal-Token
    换管理员身份。两者都没有/无效一律 401，不再有匿名管理员兜底。
    """
    try:
        return resolve_actor(authorization, internal_token, settings.internal_token)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))


def _ukey(user_id: int, suffix: str) -> str:
    """用户维度 Redis 键：user:{id}:{suffix}"""
    return f"{user_scope(user_id)}:{suffix}"




@asynccontextmanager
async def lifespan(app: FastAPI):
    rmq.connect(
        host=settings.rabbitmq_host,
        port=settings.rabbitmq_port,
        user=settings.rabbitmq_user,
        password=settings.rabbitmq_password,
    )
    redis_mgr.connect(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        db=settings.redis_db,
    )
    # 必须在 redis 连接建立之后恢复配置：模块导入期调用必然失败（Redis 未连接），
    # 会导致接口保存的策略配置在服务重启后被丢弃
    # 历史全局策略配置先归并到管理员，再预加载管理员配置
    _migrate_legacy_configs()
    _user_configs(ADMIN_USER_ID)
    # 历史全局个人设置归并到管理员账号，避免旧键与新键两套口径并存
    _migrate_legacy_user_settings()
    # 盘感训练历史记录：stock_sense:records:{username} -> user:{id}:stock_sense:records
    try:
        from .stock_sense import migrate_legacy_records

        migrate_legacy_records()
    except Exception as e:
        logger.warning(f"盘感训练历史记录迁移跳过: {e}")
    # 信号跟踪表：供复盘统计（PG 异常时降级，不影响信号生成主链路）
    try:
        signal_tracker.ensure_schema()
    except Exception as e:
        logger.error(f"初始化信号跟踪表失败，复盘统计不可用: {e}")
    try:
        workshop.ensure_schema()
    except Exception as e:
        logger.error(f"初始化策略工坊表失败，个人策略不可用: {e}")
    yield
    rmq.close()
    redis_mgr.close()


app = FastAPI(title="策略引擎服务", version="1.1.0", lifespan=lifespan)
install_exception_handlers(app)

# 盘感训练（个股K线盲盒回放），路由见 app/stock_sense.py
app.include_router(stock_sense_router)
# 数据回放查询（纯查询，无共享状态），路由见 app/replay_router.py
app.include_router(replay_router)
# 缓存/数据库管理，依赖通过工厂注入，路由见 app/admin_router.py
app.include_router(create_admin_router(
    redis_mgr=redis_mgr, settings=settings, influx_query=influx_query,
))
# 因子分析（自包含），路由见 app/factors_router.py
app.include_router(factors_router)


# 默认策略配置 - 均衡参数
DEFAULT_CONFIGS = {
    StrategyType.AGGRESSIVE: StrategyConfig(
        id=1, strategy_type=StrategyType.AGGRESSIVE, name="激进轮动策略",
        params=StrategyParams(top_n=2, max_position=1.0, hold_days=10, capital_pct=0.7, stop_loss=0.08, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=1.5, score_gap_threshold=2.0, relative_score_gap_ratio=0.12, cooldown_days=6, keep_overlap=True, allow_empty=True, min_score_keep=2.5, market_bear_threshold=0.40, favorable_confirm_days=1,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.08),
    ),
    StrategyType.MODERATE: StrategyConfig(
        id=2, strategy_type=StrategyType.MODERATE, name="稳健轮动策略",
        params=StrategyParams(top_n=3, max_position=0.5, hold_days=5, capital_pct=0.6, stop_loss=0.10, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=2.0, score_gap_threshold=1.0, cooldown_days=2, keep_overlap=True, allow_empty=True, min_score_keep=3.0,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.08),
    ),
    StrategyType.CONSERVATIVE: StrategyConfig(
        id=3, strategy_type=StrategyType.CONSERVATIVE, name="保守轮动策略",
        params=StrategyParams(top_n=3, max_position=0.3, hold_days=10, capital_pct=0.6, stop_loss=0.08, valuation_pct_max=50, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=2.0, score_gap_threshold=1.0, cooldown_days=3, keep_overlap=True, allow_empty=True, min_score_keep=3.0,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.05),
    ),
}

# 出厂默认配置快照：供"恢复默认"使用，避免运行期配置被 Redis/接口修改后原始值丢失
DEFAULT_CONFIG_TEMPLATES = {
    st: cfg.model_copy(deep=True) for st, cfg in DEFAULT_CONFIGS.items()
}

# 用户维度策略配置：user:{id}:strategy_configs
# 进程内缓存按 user_id 分开，且每个用户拿到的是独立深拷贝 —— 早期实现直接原地
# 修改模块级 DEFAULT_CONFIGS，任何用户改参数都会改写全站配置
_CONFIGS_CACHE: dict[int, dict[StrategyType, StrategyConfig]] = {}
_CONFIGS_LOCK = threading.Lock()


def _default_configs() -> dict[StrategyType, StrategyConfig]:
    """返回一份全新的出厂配置（深拷贝，可安全修改）"""
    return {st: cfg.model_copy(deep=True) for st, cfg in DEFAULT_CONFIG_TEMPLATES.items()}


def _configs_key(user_id: int) -> str:
    return _ukey(user_id, "strategy_configs")


def publish_message(routing_key: str, message: dict):
    """发送消息到RabbitMQ（使用共享连接管理器）"""
    rmq.publish(routing_key, message)


@app.get("/health")
def health_check():
    checks = {}
    # InfluxDB
    try:
        checks["influxdb"] = influx_query.health_check()
    except Exception as e:
        checks["influxdb"] = {"status": "fail", "message": str(e)}
    # Redis
    try:
        redis_mgr._client.ping()
        checks["redis"] = {"status": "pass"}
    except Exception as e:
        checks["redis"] = {"status": "fail", "message": str(e)}
    # RabbitMQ
    try:
        rmq_ok = rmq._connection and rmq._connection.is_open
        checks["rabbitmq"] = {"status": "pass" if rmq_ok else "fail"}
    except Exception as e:
        checks["rabbitmq"] = {"status": "fail", "message": str(e)}

    all_ok = all(c.get("status") == "pass" for c in checks.values())
    return {
        "status": "healthy" if all_ok else "degraded",
        "service": "strategy",
        "checks": checks,
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/trade-day/check")
def check_trade_day(date: str = None):
    """检查指定日期是否为交易日"""
    try:
        target_date = date or datetime.now().strftime("%Y-%m-%d")
        is_trade = _is_trade_day(target_date)
        return {
            "code": 200,
            "data": {
                "date": target_date,
                "is_trade_day": is_trade,
                "message": f"{target_date} {'是' if is_trade else '不是'}交易日",
            },
        }
    except Exception as e:
        logger.error(f"交易日检查失败: {e}")
        raise HTTPException(status_code=500, detail=f"交易日检查失败: {e}")


@app.post("/collect")
async def collect_data():
    """触发数据采集：从数据采集服务获取最新板块数据并写入InfluxDB"""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post("http://data-collector:8003/collect/sector-flow")
            if resp.status_code == 200:
                result = resp.json()
                logger.info(f"数据采集完成: {result}")
                return {"code": 200, "message": "数据采集完成", "data": result}
            else:
                logger.error(f"数据采集失败: {resp.status_code}")
                return {"code": 500, "message": "数据采集失败"}
    except Exception as e:
        logger.error(f"数据采集异常: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 交易日历缓存
_trade_dates_cache = {"dates": set(), "update_time": None}
TRADE_DATES_CACHE_TTL = 86400  # 24小时

# A 股法定节假日（休市日）——按年度维护，逐年追加即可
_HOLIDAYS_BY_YEAR: dict[int, set[str]] = {
    2025: {
        # 元旦
        "20250101",
        # 春节
        "20250128", "20250129", "20250130", "20250131", "20250201", "20250202", "20250203", "20250204",
        # 清明节
        "20250404", "20250405", "20250406",
        # 劳动节
        "20250501", "20250502", "20250503", "20250504", "20250505",
        # 端午节
        "20250531", "20250601", "20250602",
        # 中秋+国庆
        "20251001", "20251002", "20251003", "20251004", "20251005", "20251006", "20251007", "20251008",
    },
    2026: {
        # 元旦
        "20260101", "20260102", "20260103",
        # 春节
        "20260215", "20260216", "20260217", "20260218", "20260219", "20260220", "20260221",
        # 清明节
        "20260404", "20260405", "20260406",
        # 劳动节
        "20260501", "20260502", "20260503", "20260504", "20260505",
        # 端午节
        "20260619", "20260620", "20260621",
        # 中秋节
        "20260925", "20260926", "20260927",
        # 国庆节
        "20261001", "20261002", "20261003", "20261004", "20261005", "20261006", "20261007",
    },
    2027: {
        # 元旦
        "20270101", "20270102", "20270103",
        # 春节（预估，以证监会公告为准）
        "20270206", "20270207", "20270208", "20270209", "20270210", "20270211", "20270212",
        # 清明节
        "20270403", "20270404", "20270405",
        # 劳动节
        "20270501", "20270502", "20270503",
        # 端午节
        "20270609", "20270610", "20270611",
        # 中秋节
        "20270915", "20270916", "20270917",
        # 国庆节
        "20271001", "20271002", "20271003", "20271004", "20271005", "20271006", "20271007",
    },
}


def _get_holidays_for_year(year: int) -> set[str]:
    """获取指定年份的节假日集合（M1）。

    已维护年份用内置表；未维护年份（如 2028+）改用 akshare 的真实交易日历
    反推非交易日，并缓存到 Redis（按年，TTL 30 天）。动态源不可用时返回 None
    语义由调用方处理——不再把未维护年份的所有工作日都当交易日。
    """
    builtin = _HOLIDAYS_BY_YEAR.get(year)
    if builtin is not None:
        return builtin

    cache_key = f"trade_calendar:holidays:{year}"
    try:
        cached = redis_mgr.get(cache_key)
        if cached is not None:
            return set(json.loads(cached))
    except Exception:
        pass

    try:
        import akshare as ak
        from shared.akshare_gate import akshare_sync_lock
        with akshare_sync_lock():
            # akshare 1.20.45+ 更名兼容
            trade_date_fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(ak, "tool_trade_date_hist_sina", None)
            if trade_date_fn is None:
                raise AttributeError("akshare 缺少交易日历接口")
            df = trade_date_fn()
        if df is not None and "trade_date" in df.columns:
            trade_dates = set()
            for v in df["trade_date"]:
                ds = str(v).replace("-", "")[:8]
                if ds.startswith(str(year)):
                    trade_dates.add(ds)
            if trade_dates:
                # 该年所有工作日 - 实际交易日 = 节假日（含调休工作日，仍按非交易日处理）
                holidays = set()
                d = datetime(year, 1, 1)
                while d.year == year:
                    if d.weekday() < 5:
                        ds = d.strftime("%Y%m%d")
                        if ds not in trade_dates:
                            holidays.add(ds)
                    d += timedelta(days=1)
                try:
                    redis_mgr.setex(cache_key, 86400 * 30, json.dumps(list(holidays)))
                except Exception:
                    pass
                logger.info(f"动态获取 {year} 年交易日历成功: {len(trade_dates)} 个交易日")
                return holidays
    except Exception as e:
        logger.warning(f"动态获取 {year} 年交易日历失败: {e}")
    # 动态源不可用：返回空集（退化为工作日），但已记录告警
    return set()


def _is_trade_day(date_str: str) -> bool:
    """检查是否为交易日

    判断逻辑：
    1. 周末（周六、周日）不是交易日
    2. 法定节假日不是交易日
    """
    try:
        d = datetime.strptime(date_str.replace("-", ""), "%Y%m%d")
    except ValueError:
        return False

    # 周末不是交易日
    if d.weekday() >= 5:
        return False

    # 法定节假日不是交易日
    date_compact = d.strftime("%Y%m%d")
    if date_compact in _get_holidays_for_year(d.year):
        return False

    return True


# 板块日快照缓存 TTL（秒）。按数据日期分键存储，杜绝跨交易日复用。
SECTOR_SNAPSHOT_TTL = 3600
# 允许回退时，最多向前查找多少个自然日内的有效板块数据
STALE_LOOKBACK_DAYS = 30
# 信号缓存 TTL（7天）：与持仓周期对齐，保证历史信号可追溯、可回看
SIGNAL_CACHE_TTL = 86400 * 7
# /signals/today 在今日无信号时，向前回看多少天
SIGNAL_LOOKBACK_DAYS = 7
# 市场状态（BULL/NEUTRAL/BEAR）保留天数，用于跨交易日连续确认
REGIME_TTL = 86400 * 30
REGIME_HISTORY_DAYS = 10


def _snapshot_cache_key(date_str: str) -> str:
    """板块日快照缓存键（按数据日期分键）"""
    return f"sector_capital_flow:{date_str}"


def _load_sector_snapshot(target_date: str, force_refresh: bool = False) -> list:
    """按精确日期加载板块快照：Redis → InfluxDB。

    只返回 target_date 当天的数据，绝不回退到其它日期；当天无数据时返回空列表，
    由调用方决定是拒绝生成信号，还是改用最近有数据的交易日（并同步修正信号日期）。

    Args:
        force_refresh: 为 True 时跳过 Redis 缓存直接回源 InfluxDB，并用回源结果覆盖
            缓存。信号计算必须走此路径——快照缓存 TTL 为 1 小时，若当日采集入库前
            已缓存过旧值（例如旧口径的估值分位），命中缓存会让评分与 AI 解读
            （后者直查 InfluxDB）在同一分钟拿到两套不同的数据，导致保守档估值
            筛选失真。
    """
    cache_key = _snapshot_cache_key(target_date)
    cached = None if force_refresh else redis_mgr.get(cache_key)
    if cached:
        try:
            rows = json.loads(cached)
            if rows:
                logger.info(f"从Redis获取到 {len(rows)} 条板块数据（日期: {target_date}）")
                return rows
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"板块缓存解析失败，回源InfluxDB: {cache_key}")

    try:
        daily_data = influx_query.query_daily_sectors(target_date, target_date) or {}
        rows = daily_data.get(target_date) or []
        if rows:
            redis_mgr.setex(cache_key, SECTOR_SNAPSHOT_TTL, json.dumps(rows, ensure_ascii=False))
            logger.info(f"从InfluxDB获取到 {len(rows)} 条板块数据（日期: {target_date}）")
        else:
            logger.info(f"InfluxDB中无 {target_date} 的板块数据")
        return rows
    except Exception as e:
        logger.error(f"从InfluxDB读取 {target_date} 板块数据失败: {e}")
        return []


def _regime_key(strategy_type: StrategyType, date_str: str, user_id: int = ADMIN_USER_ID) -> str:
    """市场状态缓存键（按账号+策略+日期，供连续确认 BEAR 使用）

    市场状态虽由行情推导，但强依赖各账号自己的参数（熊市阈值），
    因此不能共享一份，否则乙账号会拿甲账号的 BEAR 判定做连续确认。
    """
    return _ukey(user_id, f"market_regime:{strategy_type.value}:{date_str}")


def _load_regime_history(
    strategy_type: StrategyType, before_date: str,
    user_id: int = ADMIN_USER_ID, days: int = REGIME_HISTORY_DAYS,
) -> list:
    """读取 before_date 之前的市场状态序列（升序，元素为 BULL/NEUTRAL/BEAR）"""
    collected = []
    try:
        for offset in range(1, days + 1):
            d = (
                datetime.strptime(before_date, "%Y-%m-%d") - timedelta(days=offset)
            ).strftime("%Y-%m-%d")
            value = redis_mgr.get(_regime_key(strategy_type, d, user_id))
            if value:
                collected.append(value)
    except Exception as e:
        logger.warning(f"读取市场状态历史失败: {e}")
    collected.reverse()  # 由近及远采集，反转后为时间升序
    return collected


def _save_regime(
    strategy_type: StrategyType, date_str: str, regime: str,
    user_id: int = ADMIN_USER_ID,
) -> None:
    """记录当日市场状态，供后续交易日做连续确认"""
    try:
        redis_mgr.setex(_regime_key(strategy_type, date_str, user_id), REGIME_TTL, regime)
    except Exception as e:
        logger.warning(f"保存市场状态失败: {e}")


def _find_latest_available_date(before_date: str, lookback_days: int = STALE_LOOKBACK_DAYS) -> str:
    """查找不晚于 before_date 且存在板块数据的最近日期，找不到返回空串"""
    try:
        start_date = (
            datetime.strptime(before_date, "%Y-%m-%d") - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%d")
        daily_data = influx_query.query_daily_sectors(start_date, before_date) or {}
        candidates = [d for d, rows in daily_data.items() if rows and d <= before_date]
        return max(candidates) if candidates else ""
    except Exception as e:
        logger.error(f"查找 {before_date} 之前可用数据日期失败: {e}")
        return ""


def _no_data_response(strategy_type: StrategyType, requested_date: str, message: str) -> dict:
    """数据未就绪的统一响应：不生成信号、不动持仓、不推送"""
    return {
        "code": 200,
        "message": message,
        "data": [],
        "strategy_type": strategy_type.value,
        "signal_date": requested_date,
        "data_ready": False,
        "stale": False,
    }


def _load_previous_clear_signals(
    strategy_type: str, signal_date: str, user_id: int = ADMIN_USER_ID,
) -> list:
    """读取该账号当日已缓存的"清仓"卖出信号（direction=SELL 且理由含"清仓"）。

    用于重算得到空仓时保留清仓留痕，避免被空列表覆盖。
    """
    try:
        raw = redis_mgr.get(_ukey(user_id, f"signals:{strategy_type}:{signal_date}"))
        if not raw:
            return []
        return [
            s for s in (json.loads(raw) or [])
            if s.get("direction") == "SELL" and "清仓" in str(s.get("reason") or "")
        ]
    except (json.JSONDecodeError, TypeError) as e:
        logger.warning(f"读取历史清仓记录失败（{strategy_type} {signal_date}）: {e}")
        return []


def _merge_clear_records(signal_dicts: list, signals: list, previous_clears: list):
    """空仓重算时保留历史清仓记录。

    仅当本次计算完全没有信号（空仓）、且该日历史缓存中存在清仓记录时，
    才用历史清仓记录替换本次的空列表；否则沿用本次计算结果。
    返回 (最终写入缓存的信号列表, 是否发生了保留)。
    """
    if signals or not previous_clears:
        return signal_dicts, False
    return previous_clears, True


def _reject_historical_calculate(signal_date: str | None) -> None:
    """禁止用生产计算链路回填历史（H6 根本修复）。

    /calculate 会读当前 Redis 持仓/regime、写生产缓存并广播 signal.generated，
    对历史日期调用必然污染数据与实盘。历史回填只能走 /internal/history-recalc
    隔离链路。调度器的 T+1 回补走内部调用，不经过此守卫。
    """
    if not signal_date or signal_date == datetime.now().strftime("%Y-%m-%d"):
        return
    raise HTTPException(
        status_code=400,
        detail="禁止用 /calculate 回填历史日期；请使用 /internal/history-recalc 隔离工具",
    )


@app.post("/calculate")
async def calculate_signals(
    strategy_type: StrategyType,
    signal_date: str = None,
    allow_stale: bool = False,
    force: bool = False,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """触发当前账号的策略计算，生成买卖信号。

    核心约束：信号日期必须与所用板块数据的日期严格一致，禁止用 T-1 数据生成 T 日信号。

    Args:
        strategy_type: 策略类型
        signal_date: 期望的信号日期，默认今天
        allow_stale: 目标日期无数据（含周末/节假日手动触发、数据尚未采集入库）时，
            是否允许回退到最近有数据的交易日。回退时信号日期会一并修正为该交易日，
            保证"信号日期 == 数据日期"；为 False 时直接拒绝生成信号。
        force: 回退场景下若该日期已有信号，是否强制重算（默认直接返回已有信号，
            避免手动/登录重复触发覆盖当日持仓）
    """
    actor = _resolve_actor(authorization, x_internal_token)
    _reject_historical_calculate(signal_date)
    return await _calculate_for_user(
        actor.user_id, strategy_type, signal_date, allow_stale, force,
    )


@app.post("/calculate/all")
async def calculate_all_users(
    signal_date: str = None,
    allow_stale: bool = True,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """为所有启用账号各算一套信号（调度器每日调用）

    每个账号使用自己的策略参数、自己的持仓与 regime 历史，结果写入各自的
    Redis 键并各自推送。行情快照与历史 K 线在同一次批处理里只加载一遍，
    避免 N 个账号重复打 InfluxDB。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    if actor.role != "ADMIN":
        raise HTTPException(status_code=403, detail="仅管理员或内部调度可批量计算")
    _reject_historical_calculate(signal_date)

    user_ids = await asyncio.to_thread(_active_user_ids)
    if not user_ids:
        user_ids = [ADMIN_USER_ID]

    shared: dict = {}
    results = []
    for uid in user_ids:
        for st in StrategyType:
            try:
                r = await _calculate_for_user(uid, st, signal_date, allow_stale, False, shared)
                results.append({
                    "user_id": uid,
                    "strategy_type": st.value,
                    "signal_date": r.get("signal_date"),
                    "count": len(r.get("data") or []),
                    "data_ready": r.get("data_ready", True),
                })
            except Exception as e:
                logger.error(f"批量计算失败: user={uid}, {st.value}: {e}")
                results.append({
                    "user_id": uid, "strategy_type": st.value,
                    "error": str(e),
                })
    failed = [r for r in results if r.get("error")]
    logger.info(f"批量信号计算完成: {len(user_ids)} 个账号, {len(results)} 次计算, {len(failed)} 失败")
    if failed:
        # M21：部分失败不能伪装成完全成功，让调度端/前端能识别并处理
        return JSONResponse(
            status_code=207 if len(failed) < len(results) else 500,
            content={
                "code": 207 if len(failed) < len(results) else 500,
                "message": f"批量计算完成，{len(failed)}/{len(results)} 失败",
                "data": results,
                "users": user_ids,
            },
        )
    return {"code": 200, "data": results, "users": user_ids}


@app.post("/internal/users/{user_id}/purge")
async def purge_user_data(
    user_id: int,
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """清理已删除账号的全部个人数据（仅服务间调用）

    账号被删除后其 id 会被再次分配——库还原、序列回退、甚至同名重建都可能触发，
    而 Redis 的 user:{id}: 键与 signal_outcomes / trade_signals 里的行都还挂着旧账号
    的数据，新账号一登录就能看到别人的训练记录、信号缓存和市场状态。所以 auth 删除
    账号前必须先调这里清干净，清理失败就不允许删号。
    """
    if not settings.internal_token or x_internal_token != settings.internal_token:
        raise HTTPException(status_code=401, detail="缺少内部凭证")
    if int(user_id) <= 0:
        raise HTTPException(status_code=400, detail="用户 ID 非法")
    try:
        redis_deleted = await asyncio.to_thread(_purge_user_redis, int(user_id))
        pg_rows = await asyncio.to_thread(signal_tracker.purge_user_rows, int(user_id))
        pg_rows += await asyncio.to_thread(workshop.purge_user_rows, int(user_id))
    except Exception as e:
        logger.error(f"清理账号数据失败: user={user_id}, {e}")
        raise HTTPException(status_code=500, detail=f"清理账号数据失败: {e}")
    logger.info(f"账号数据已清理: user={user_id} redis_keys={redis_deleted} pg_rows={pg_rows}")
    return {"code": 200, "data": {"redis_keys": redis_deleted, "pg_rows": pg_rows}}


def _purge_user_redis(user_id: int) -> int:
    """删除该账号在 Redis 中的全部个人数据，返回删除的键数

    RedisManager.delete 失败时只返回 0 而不抛异常，这里每轮删完再扫一次确认，
    三轮还有残留就报错——宁可删号失败，也不能让下一个账号继承旧数据。
    """
    pattern = f"{user_scope(user_id)}:*"
    deleted = 0
    for _ in range(3):
        batch: list[str] = []
        for key in redis_mgr.scan_iter(match=pattern, count=200):
            batch.append(key)
            if len(batch) >= 200:
                deleted += redis_mgr.delete(*batch)
                batch.clear()
        if batch:
            deleted += redis_mgr.delete(*batch)
        if next(iter(redis_mgr.scan_iter(match=pattern, count=10)), None) is None:
            break
    else:
        raise RuntimeError(f"账号 {user_id} 的 Redis 个人数据未清理干净")
    with _CONFIGS_LOCK:
        _CONFIGS_CACHE.pop(user_id, None)
    return int(deleted or 0)


def _active_user_ids() -> list[int]:
    """读取启用状态的账号列表（PG 故障时回退为仅管理员）"""
    try:
        from .signal_tracker import _connect

        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM users WHERE status = 'ACTIVE' ORDER BY id"
                )
                rows = [int(r[0]) for r in cur.fetchall()]
            return rows or [ADMIN_USER_ID]
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"读取账号列表失败，退化为仅计算管理员: {e}")
        return [ADMIN_USER_ID]


async def _calculate_for_user(
    user_id: int,
    strategy_type: StrategyType,
    signal_date: str = None,
    allow_stale: bool = False,
    force: bool = False,
    shared: dict | None = None,
) -> dict:
    """单个账号的策略计算流程

    shared 用于批处理时复用当日行情快照（同一交易日所有账号口径一致）。
    """
    scope = user_scope(user_id)
    try:
        requested_date = signal_date or datetime.now().strftime("%Y-%m-%d")
        effective_date = requested_date
        is_stale = False
        note = ""

        config = _user_configs(user_id).get(strategy_type)
        if not config:
            raise HTTPException(status_code=400, detail=f"未知策略类型: {strategy_type}")

        # 只取目标日期当天的板块数据，不做任何隐式回退
        if _is_trade_day(requested_date):
            if shared is not None and requested_date in shared:
                sector_data = shared[requested_date]
            else:
                sector_data = _load_sector_snapshot(requested_date, force_refresh=True)
                if shared is not None:
                    shared[requested_date] = sector_data
        else:
            sector_data = []

        if not sector_data:
            if not allow_stale:
                reason = "非交易日" if not _is_trade_day(requested_date) else "当日板块数据尚未入库"
                logger.info(f"{requested_date} {reason}，跳过策略计算（allow_stale=False）")
                return _no_data_response(
                    strategy_type, requested_date, f"{requested_date} {reason}，不生成信号"
                )

            # 手动触发场景：回退到最近有数据的交易日，并把信号日期一并修正
            fallback_date = _find_latest_available_date(requested_date)
            if not fallback_date:
                logger.warning(f"{requested_date} 及此前 {STALE_LOOKBACK_DAYS} 天均无板块数据，无法计算")
                return _no_data_response(
                    strategy_type, requested_date,
                    f"{requested_date} 及此前 {STALE_LOOKBACK_DAYS} 天均无板块数据，不生成信号",
                )

            effective_date = fallback_date
            is_stale = True
            note = f"{requested_date} 无板块数据，已回退到最近有数据的交易日 {fallback_date}"
            logger.info(note)

            # 历史日期已有信号时默认不重算，避免重复触发覆盖当日持仓
            cached_signals = redis_mgr.get(f"{scope}:signals:{strategy_type.value}:{effective_date}")
            if cached_signals and not force:
                try:
                    existing = json.loads(cached_signals)
                except (json.JSONDecodeError, TypeError):
                    existing = None
                if existing is not None:
                    logger.info(f"{effective_date} 信号已存在，直接返回（force=False）")
                    return {
                        "code": 200,
                        "message": f"{effective_date} 信号已存在，未重复计算",
                        "data": existing,
                        "strategy_type": strategy_type.value,
                        "signal_date": effective_date,
                        "requested_date": requested_date,
                        "data_ready": True,
                        "stale": True,
                        "note": note,
                    }

            sector_data = _load_sector_snapshot(effective_date, force_refresh=True)
            if not sector_data:
                logger.error(f"回退日期 {effective_date} 仍无板块数据，放弃计算")
                return _no_data_response(
                    strategy_type, requested_date, f"回退日期 {effective_date} 无板块数据，不生成信号"
                )

        # 从Redis读取当前持仓
        current_positions = {}
        try:
            positions_raw = redis_mgr.get(f"{scope}:positions:{strategy_type.value}")
            if positions_raw:
                current_positions = json.loads(positions_raw)
                logger.info(f"读取到当前持仓: {len(current_positions)}个板块")
        except Exception as e:
            # 持仓损坏会导致后续按"空仓"处理（跳过调仓缺口、清仓信号丢失），必须显眼告警
            logger.error(f"读取持仓失败，本次按空仓处理，请检查 {scope}:positions:{strategy_type.value}: {e}")
            current_positions = {}

        # 为单日快照补充板块历史K线/资金流序列。
        # 走势/技术类因子（ma_trend/mfi/vol_ratio等）依赖板块 _history，
        # 若仅用当日快照将导致该类因子置信度为0被剔除，单日信号将无法结合走势与技术指标。
        try:
            if sector_data:
                from bisect import bisect_right
                # 历史序列一律以生效信号日期为界，避免截断到未来或混入 T 日之后的走势
                snapshot_date = effective_date
                item_dates = [str(s.get("date", ""))[:10] for s in sector_data if s.get("date")]
                if item_dates:
                    data_date = max(item_dates)
                    if data_date != effective_date:
                        logger.warning(
                            f"板块数据自带日期 {data_date} 与信号日期 {effective_date} 不一致，以信号日期为准"
                        )
                _hist = _load_sector_history_cache([snapshot_date])
                _attached = 0
                for _s in sector_data:
                    _code = _s.get("sector_code")
                    _rows = _hist.get(_code) if _code else None
                    if not _rows:
                        continue
                    _dates = [r.get("date", "") for r in _rows]
                    _s["_history"] = _rows[:bisect_right(_dates, snapshot_date)]
                    if not _s.get("date"):
                        _s["date"] = snapshot_date
                    _attached += 1
                logger.info(f"已为 {_attached} 条板块补充历史序列（截至 {snapshot_date}），走势/技术因子可用")
        except Exception as e:
            logger.warning(f"补充板块历史序列失败（信号仍可生成，但缺少走势/技术维度）: {e}")

        diagnostics: dict = {}
        regime_history = _load_regime_history(strategy_type, effective_date, user_id)
        signals = scoring_model.calculate_daily_signals(
            sector_data=sector_data,
            strategy_type=strategy_type,
            params=config.params,
            signal_date=effective_date,
            current_positions=current_positions,
            regime_history=regime_history,
            diagnostics=diagnostics,
        )

        # 记录当日市场状态，供后续交易日做连续确认（BEAR 连续确认后才清仓）
        if diagnostics.get("market_regime"):
            _save_regime(strategy_type, effective_date, diagnostics["market_regime"], user_id)

        # 填充 id 和 created_at
        now = datetime.now().isoformat()
        for idx, s in enumerate(signals, 1):
            s.id = idx
            s.created_at = now

        # 扩展信号带价：实盘信号生成时填充 ETF 最新价，供 fund-management 开仓计算数量。
        # 价格统一由 data-collector 采集落库（与收盘盯市同源），此处只查询，不直连数据源。
        # 仅当 effective_date 为今日时填充，避免历史重算/回测路径引入未来函数。
        if effective_date == datetime.now().strftime("%Y-%m-%d"):
            try:
                import httpx

                with httpx.Client(timeout=30) as client:
                    resp = client.get(
                        f"{settings.data_collector_url}/query/etf-prices",
                        params={"date": effective_date},
                    )
                    price_map = resp.json().get("data") or {}
                for s in signals:
                    if s.etf_code and s.etf_code in price_map:
                        s.current_price = float(price_map[s.etf_code])
                if not price_map and signals:
                    # 明确告警：无价信号会被 fund 拒绝开仓，避免误以为是"无信号"
                    logger.warning(
                        f"当日({effective_date}) ETF 收盘价缺失，信号不带价；"
                        f"fund 将因价格非正拒绝开仓（不会静默成交）"
                    )
            except Exception as e:
                logger.warning(f"补充信号 ETF 价格失败（不影响信号生成）: {e}")

        # 缓存信号到Redis
        signal_dicts = [s.model_dump() for s in signals]

        # 更新持仓到Redis（仅在确实产生买卖信号时）。
        # 未产生信号意味着"维持现有持仓"（评分差距不足/市场不景气保持空仓），
        # 此时绝不能用空仓位覆盖，否则真实持仓会被凭空清零、次日被误判为建仓。
        buy_signals = [s for s in signals if s.direction.value == "BUY"]
        sell_signals = [s for s in signals if s.direction.value == "SELL"]
        if buy_signals or sell_signals:
            new_positions = {s.sector_code: s.position_ratio for s in buy_signals}
            for code in [s.sector_code for s in sell_signals]:
                new_positions.pop(code, None)
            redis_mgr.setex(
                f"{scope}:positions:{strategy_type.value}", 86400 * 7,
                json.dumps(new_positions, ensure_ascii=False),
            )
            logger.info(
                f"更新持仓到Redis: {len(new_positions)}个板块 "
                f"(买入{len(buy_signals)}/卖出{len(sell_signals)})"
            )
        else:
            logger.info(f"本次未产生买卖信号，保持现有持仓不变（{len(current_positions)}个板块）")

        # 持仓状态：空仓必须被明确表达，而不是"什么都不返回"
        regime = diagnostics.get("market_regime", "")
        breadth_detail = diagnostics.get("breadth_detail", "")
        if buy_signals:
            position_status = "HOLD"
            empty_reason = ""
        elif sell_signals:
            position_status = "EMPTY"
            empty_reason = f"市场转弱触发清仓（{breadth_detail}）" if breadth_detail else "市场转弱触发清仓"
        elif current_positions:
            position_status = "HOLD"
            empty_reason = ""
        else:
            position_status = "EMPTY"
            if regime == "BEAR":
                empty_reason = f"市场判定熊市，空仓观望（{breadth_detail}）"
            else:
                empty_reason = (
                    f"无板块满足买入条件（{breadth_detail}）" if breadth_detail
                    else "无板块满足买入条件"
                )

        if position_status == "EMPTY":
            logger.info(f"{strategy_type.value} {effective_date} 空仓: {empty_reason}")

        # 写缓存前保留已发生的"清仓"留痕：
        # 清仓是已执行的历史事实，一旦某日产生过清仓卖出信号，后续重算若因市场转平
        # 得到"无信号"，不能用空列表覆盖掉清仓记录，否则日历与推送会丢失"当日已清仓"的证据。
        if not signals:
            previous_clears = _load_previous_clear_signals(
                strategy_type.value, effective_date, user_id
            )
            signal_dicts, preserved = _merge_clear_records(
                signal_dicts, signals, previous_clears
            )
            if preserved:
                position_status = "EMPTY"
                empty_reason = previous_clears[0].get("reason") or empty_reason
                logger.info(
                    f"保留 {len(previous_clears)} 条历史清仓记录，避免空仓重算覆盖"
                    f"（{strategy_type.value} {effective_date}）"
                )

        redis_mgr.setex(
            f"{scope}:signals:{strategy_type.value}:{effective_date}",
            SIGNAL_CACHE_TTL, json.dumps(signal_dicts, ensure_ascii=False),
        )
        # 持仓状态与空仓原因一并缓存，供"今日信号"接口表达空仓语义
        redis_mgr.setex(
            f"{scope}:signals:{strategy_type.value}:{effective_date}:status",
            SIGNAL_CACHE_TTL,
            json.dumps(
                {
                    "position_status": position_status,
                    "market_regime": regime,
                    "empty_reason": empty_reason,
                    "signal_date": effective_date,
                },
                ensure_ascii=False,
            ),
        )

        # 落库供长期复盘统计：信号缓存只有 7 天 TTL，过期后无法还原历史信号与状态。
        # 写入层已内置重试 3 次 + 失败告警与待补录队列。PG 故障不阻塞信号生成（交易优先），
        # 但必须在响应中显式暴露失败状态（M2），不能让调用方误以为已持久化。
        persistence_ok = True
        persistence_error = ""
        try:
            await asyncio.to_thread(
                signal_tracker.save_signals,
                user_id, strategy_type.value, effective_date, signal_dicts,
            )
            await asyncio.to_thread(
                signal_tracker.save_daily_status,
                user_id, strategy_type.value, effective_date,
                position_status, regime, empty_reason,
            )
        except Exception as e:
            persistence_ok = False
            persistence_error = str(e)[:200]
            logger.error(f"信号落库失败（信号已生成，历史复盘可能缺失）: {e}")

        # 通知信号服务：user_id 决定这条信号推给谁，避免把甲账号的信号推给乙
        publish_message("signal.generated", {
            "event": "signals_generated",
            "user_id": user_id,
            "strategy_type": strategy_type.value,
            "signal_date": effective_date,
            "requested_date": requested_date,
            "count": len(signal_dicts),
            "position_status": position_status,
            "empty_reason": empty_reason,
            "signals": signal_dicts,
            "timestamp": datetime.now().isoformat(),
        })

        message = (
            f"策略计算完成：{position_status}，{empty_reason}"
            if position_status == "EMPTY"
            else f"策略计算完成，共生成 {len(signal_dicts)} 条信号"
        )
        if note:
            message = f"{message}；{note}"
        if not persistence_ok:
            message = f"{message}；警告：历史落库失败，该日数据仅存于 7 天缓存"
        return {
            "code": 200,
            "message": message,
            "persistence": {"ok": persistence_ok, "error": persistence_error},
            "data": signal_dicts,
            "strategy_type": strategy_type.value,
            "signal_date": effective_date,
            "requested_date": requested_date,
            "data_ready": True,
            "stale": is_stale,
            "note": note,
            "position_status": position_status,
            "market_regime": regime,
            "empty_reason": empty_reason,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"策略计算失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _load_configs_from_redis(user_id: int) -> dict[StrategyType, StrategyConfig]:
    """加载指定用户的策略配置，缺失项回落到出厂默认值"""
    configs = _default_configs()
    try:
        raw = redis_mgr.get(_configs_key(user_id))
        if raw:
            saved = json.loads(raw)
            for st, cfg in configs.items():
                if st.value in saved:
                    saved_cfg = saved[st.value]
                    cfg.name = saved_cfg.get("name", cfg.name)
                    cfg.is_active = saved_cfg.get("is_active", cfg.is_active)
                    if "params" in saved_cfg:
                        cfg.params = StrategyParams(**saved_cfg["params"])
            logger.info(f"从Redis加载策略配置成功: user={user_id}")
    except Exception as e:
        logger.warning(f"从Redis加载策略配置失败，使用默认值: user={user_id}, {e}")
    return configs


def _migrate_legacy_configs() -> None:
    """历史全局策略配置归并到管理员账号（幂等）

    改造前所有用户共用 strategy_configs 单键。这里搬到 user:1 名下，
    让管理员保留原有参数，其他用户从出厂默认值起步。
    """
    try:
        legacy = redis_mgr.get("strategy_configs")
        if legacy is None:
            return
        target = _configs_key(ADMIN_USER_ID)
        if redis_mgr.get(target) is None:
            redis_mgr.set(target, legacy)
            logger.info(f"历史全局策略配置已归并到管理员账号: strategy_configs -> {target}")
        redis_mgr.delete("strategy_configs")
    except Exception as e:
        logger.warning(f"历史策略配置迁移跳过: {e}")


def _user_configs(user_id: int) -> dict[StrategyType, StrategyConfig]:
    """取用户策略配置（进程内缓存，首次访问从 Redis 加载）"""
    with _CONFIGS_LOCK:
        cached = _CONFIGS_CACHE.get(user_id)
    if cached is not None:
        return cached
    configs = _load_configs_from_redis(user_id)
    with _CONFIGS_LOCK:
        _CONFIGS_CACHE[user_id] = configs
    return configs


def _save_configs_to_redis(user_id: int, configs: dict | None = None) -> None:
    """将指定用户的策略配置写入 Redis。

    configs 可显式传入（调用方已持 _CONFIGS_LOCK 时使用），避免重复取锁。
    """
    try:
        data = {}
        current = configs if configs is not None else _user_configs(user_id)
        for st, cfg in current.items():
            data[st.value] = {
                "name": cfg.name,
                "is_active": cfg.is_active,
                "params": cfg.params.model_dump(),
            }
        redis_mgr.set(_configs_key(user_id), json.dumps(data, ensure_ascii=False))
        logger.info(f"策略配置已保存到Redis: user={user_id}")
    except Exception as e:
        logger.error(f"保存策略配置到Redis失败: user={user_id}, {e}")


@app.get("/signals/today")
def get_today_signals(
    strategy_type: StrategyType,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """获取当前账号的今日信号

    今日无信号时（周末/节假日手动触发生成的信号落在最近交易日），
    自动回退到最近存在信号的日期并返回，响应中标注实际信号日期。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    user_id = actor.user_id

    from shared import signal_store

    def _status_of(date_str: str, rows: list, stale: bool, status_row: dict | None = None) -> dict:
        """组装响应：优先以 PG 日级状态为准，Redis 仅补充缓存中的状态"""
        position_status = "HOLD" if rows else "EMPTY"
        regime = ""
        reason = ""
        src = status_row
        if src is None:
            raw_status = redis_mgr.get(_ukey(user_id, f"signals:{strategy_type.value}:{date_str}:status"))
            if raw_status:
                try:
                    src = json.loads(raw_status)
                except (json.JSONDecodeError, TypeError):
                    src = None
        if src:
            regime = src.get("market_regime", "")
            if src.get("position_status") == position_status:
                reason = src.get("empty_reason", "")
        return {
            "code": 200,
            "data": rows,
            "signal_date": date_str,
            "stale": stale,
            "position_status": position_status,
            "market_regime": regime,
            "empty_reason": reason,
        }

    today = datetime.now().strftime("%Y-%m-%d")
    lookback_start = (
        datetime.strptime(today, "%Y-%m-%d") - timedelta(days=SIGNAL_LOOKBACK_DAYS)
    ).strftime("%Y-%m-%d")
    # PG 优先：查最近有信号的日期，缓存过期后仍可回看
    pg_signals = signal_store.query_signals(
        settings, user_id, strategy_type.value, lookback_start, today,
    )
    pg_dates = sorted({s["signal_date"] for s in pg_signals})
    if pg_dates:
        latest = pg_dates[-1]
        rows = [s for s in pg_signals if s["signal_date"] == latest]
        statuses = signal_store.query_daily_status(
            settings, user_id, strategy_type.value, latest, latest,
        )
        return _status_of(
            latest, rows, latest != today,
            statuses[0] if statuses else None,
        )

    # PG 无记录时回退 Redis（兼容尚未落库的历史数据）
    cached = redis_mgr.get(_ukey(user_id, f"signals:{strategy_type.value}:{today}"))
    if cached:
        return _status_of(today, json.loads(cached), False)

    for offset in range(1, SIGNAL_LOOKBACK_DAYS + 1):
        fallback = (
            datetime.strptime(today, "%Y-%m-%d") - timedelta(days=offset)
        ).strftime("%Y-%m-%d")
        cached = redis_mgr.get(_ukey(user_id, f"signals:{strategy_type.value}:{fallback}"))
        if cached:
            logger.info(f"今日无信号，回退返回 {fallback} 的信号: user={user_id}")
            return _status_of(fallback, json.loads(cached), True)

    # 无任何信号缓存：区分于"已计算且空仓"
    return {
        "code": 200, "data": [], "signal_date": today, "stale": False,
        "position_status": "NO_DATA", "market_regime": "", "empty_reason": "",
    }


@app.get("/positions")
def get_positions(
    strategy_type: StrategyType,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """获取当前账号指定策略的持仓

    持仓由策略计算流程写入 Redis（键 user:{id}:positions:{strategy_type}，TTL 7 天），
    此处仅做只读暴露，供 AI 决策复盘与前端查询。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    key = _ukey(actor.user_id, f"positions:{strategy_type.value}")
    try:
        raw = redis_mgr.get(key)
    except Exception as e:
        logger.error(f"读取持仓失败: {key}: {e}")
        raise HTTPException(status_code=503, detail="持仓读取失败")

    positions = {}
    if raw:
        try:
            positions = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            logger.error(f"持仓数据解析失败: positions:{strategy_type.value}")
            positions = {}

    return success_response(data={
        "positions": positions,
        "total_weight": round(sum(_safe_num(w) for w in positions.values()), 4),
        "count": len(positions),
    })


@app.get("/signals/calendar")
def get_signal_calendar(
    strategy_type: StrategyType,
    month: str = None,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """获取当前账号的信号日历数据（PG 长期历史优先，Redis 仅补齐未落库的日期）"""
    from shared import signal_store

    actor = _resolve_actor(authorization, x_internal_token)
    scope = user_scope(actor.user_id)
    try:
        if month is None:
            month = datetime.now().strftime("%Y-%m")

        year, mon = int(month[:4]), int(month[5:7])
        last_day = calendar.monthrange(year, mon)[1]
        start_date = f"{month}-01"
        end_date = f"{month}-{last_day:02d}"

        # PG 优先：缓存过期后仍能回看历史信号与状态标记
        pg_signals = signal_store.query_signals(
            settings, actor.user_id, strategy_type.value, start_date, end_date,
        )
        pg_statuses = signal_store.query_daily_status(
            settings, actor.user_id, strategy_type.value, start_date, end_date,
        )
        records_by_date = signal_store.build_day_records(pg_statuses, pg_signals)

        results: list[dict] = []
        # 补齐 PG 中尚无记录的日期（历史未落库、或本次计算尚未入库）
        missing_dates = [
            f"{month}-{d:02d}" for d in range(1, last_day + 1)
            if f"{month}-{d:02d}" not in records_by_date
        ]
        if missing_dates:
            pipe = redis_mgr.pipeline()
            status_pipe = redis_mgr.pipeline()
            for date_str in missing_dates:
                cache_key = f"{scope}:signals:{strategy_type.value}:{date_str}"
                pipe.get(cache_key)
                status_pipe.get(f"{cache_key}:status")
            signal_caches = pipe.execute()
            status_caches = status_pipe.execute()
        else:
            signal_caches = []
            status_caches = []

        for date_str, cached, raw_status in zip(missing_dates, signal_caches, status_caches):
            # 注意：已计算但空仓的日期，信号缓存是空列表 "[]"（键存在）而非不存在，
            # 因此不能用 `if cached:` 判断"是否有信号"，否则空仓标记会被短路而永远不输出。
            try:
                signals = json.loads(cached) if cached else []
            except (json.JSONDecodeError, TypeError):
                signals = []
            if signals:
                for sig in signals:
                    sig["signal_date"] = date_str
                results.extend(signals)
                continue
            if cached is None and not raw_status:
                # 既无信号缓存也无状态缓存 → 未计算/无数据，不输出标记
                continue
            # 空仓标记只能由明确写入的 EMPTY 状态触发：状态缺失或损坏时宁可不标，
            # 否则一次 Redis 异常就会把历史日期误显示成"空仓"，且前端不会自行清除。
            if not raw_status:
                continue
            try:
                parsed = json.loads(raw_status) or {}
            except (json.JSONDecodeError, TypeError):
                logger.warning(f"信号状态解析失败，跳过空仓标记: {cache_key}:status")
                continue
            pos_status = parsed.get("position_status")
            if pos_status not in ("EMPTY", "HOLD"):
                continue
            # 已计算但无新信号：输出标记记录，使日历能区分三类状态：
            # - EMPTY：空仓，无持仓信号
            # - HOLD：持仓维持不变（前端据此判定"稳"，否则该日看起来像未计算）
            # 两类标记方向分别为 EMPTY / HELD，均不带真实板块信号。
            is_empty = pos_status == "EMPTY"
            results.append({
                "signal_date": date_str,
                "strategy_type": strategy_type.value,
                "sector_code": "",
                "sector_name": "空仓" if is_empty else "持仓不变",
                "direction": "EMPTY" if is_empty else "HELD",
                "position_ratio": 0.0,
                "score": 0.0,
                "reason": (
                    (parsed.get("empty_reason") or "当日空仓，无持仓信号")
                    if is_empty else "当日无新信号，维持现有持仓"
                ),
                "is_empty_position": is_empty,
                "is_held_position": not is_empty,
                "market_regime": parsed.get("market_regime", ""),
            })

        # PG 历史记录（已按前端结构转换好）优先展示
        for date_str in sorted(records_by_date):
            results.extend(records_by_date[date_str])
        results.sort(key=lambda r: (r.get("signal_date", ""), r.get("sector_code", "")))
        return {"code": 200, "data": results}
    except Exception as e:
        logger.error(f"获取信号日历失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/signals/performance")
async def get_signal_performance(
    strategy_type: StrategyType = StrategyType.MODERATE,
    horizon_days: int = signal_tracker.DEFAULT_HORIZON,
    start_date: str = None,
    end_date: str = None,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """策略信号复盘统计：命中率、平均净/毛收益、盈亏比等

    口径见 signal_tracker 模块：T+1 开盘价买入、第 N 个交易日收盘价结算；
    收益已按方向取号（卖出后下跌计为盈利）并扣除往返交易成本；
    尚未走完持有期的信号计入 pending_count，不进入命中率分母。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    try:
        data = await asyncio.to_thread(
            signal_tracker.query_performance,
            strategy_type.value, horizon_days, start_date, end_date, actor.user_id,
        )
        data["horizons"] = list(signal_tracker.HORIZONS)
        return {"code": 200, "data": data}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"获取策略复盘统计失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/signals/sync")
async def sync_signal_cache(
    lookback_days: int = 7,
    all_users: bool = False,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """把 Redis 中仍然存活的信号补录到数据库（信号缓存仅 7 天，用于兜底）

    all_users=True 时遍历全部启用账号（调度器使用），否则只补录当前账号。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    try:
        user_id = None if all_users else actor.user_id
        data = await asyncio.to_thread(signal_tracker.sync_from_cache, lookback_days, user_id)
        return {"code": 200, "data": data, "message": "信号缓存补录完成"}
    except Exception as e:
        logger.error(f"补录信号缓存失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/internal/history-recalc")
async def history_recalc(
    run_id: str,
    start_date: str,
    end_date: str,
    user_id: int = None,
    strategy_type: StrategyType = None,
    dry_run: bool = True,
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """隔离的历史信号重算（只写 history_recalc_results，不碰生产数据与推送）

    与 /calculate 的区别：
    - 持仓从 PG 信号序列推演，不用当前 Redis 持仓
    - regime 从 PG signal_daily_status 读取，不用过期 Redis
    - 不广播 signal.generated、不写持仓/信号 Redis、不覆盖 trade_signals
    - dry_run=True 时只返回重算结果，完全不落库

    run_id 用于区分多次重算；同一 run_id 重复执行幂等覆盖独立表。
    需要 X-Internal-Token（内部运维工具，不暴露给前端用户）。
    """
    from . import history_recalc as hr

    if not settings.internal_token or x_internal_token != settings.internal_token:
        raise HTTPException(status_code=401, detail="缺少内部凭证")
    if not run_id or len(run_id) > 64:
        raise HTTPException(status_code=400, detail="run_id 非法")
    try:
        datetime.strptime(start_date, "%Y-%m-%d")
        datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式须为 YYYY-MM-DD")
    if start_date > end_date:
        raise HTTPException(status_code=400, detail="start_date 不得晚于 end_date")

    def _run() -> dict:
        hr.ensure_table()
        user_ids = [user_id] if user_id is not None else [ADMIN_USER_ID]
        strategies = [strategy_type] if strategy_type is not None else list(StrategyType)
        results = []
        for uid in user_ids:
            for st in strategies:
                # 一次性加载该账号该策略的全部 PG 信号，供持仓推演
                all_signals = signal_store.query_signals(
                    settings, uid, st.value, "2000-01-01", end_date,
                )
                by_date: dict[str, list[dict]] = {}
                for s in all_signals:
                    by_date.setdefault(s["signal_date"], []).append(s)

                dates = _trade_dates_between(start_date, end_date)
                if not dates:
                    continue
                # 批量加载板块快照与历史 K 线（2 次 InfluxDB 查询）
                snapshots = influx_query.query_daily_sectors(dates[0], dates[-1]) or {}
                history_cache = _load_sector_history_cache(dates, use_memo=False)
                cfg = _user_configs(uid).get(st)
                if not cfg:
                    continue

                for date_str in dates:
                    day_rows = snapshots.get(date_str) or []
                    if not day_rows:
                        results.append({"user_id": uid, "strategy_type": st.value,
                                        "signal_date": date_str, "error": "无板块数据"})
                        continue
                    recalc = hr.compute_history_signals(
                        uid, st, date_str, scoring_model, cfg,
                        [dict(r) for r in day_rows], history_cache, by_date,
                    )
                    if not dry_run:
                        hr.save_recalc_results(
                            run_id, uid, st.value, date_str, recalc,
                        )
                    results.append({
                        "user_id": uid, "strategy_type": st.value, "signal_date": date_str,
                        "signals": len(recalc["signals"]),
                        "position_status": recalc["position_status"],
                        "market_regime": recalc["market_regime"],
                        "positions_used": recalc["positions_used"],
                    })
        return {"run_id": run_id, "dry_run": dry_run, "results": results}

    try:
        data = await asyncio.to_thread(_run)
        return {"code": 200, "data": data, "message": "历史重算完成"}
    except Exception as e:
        logger.error(f"历史重算失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/internal/history-recalc/compare")
async def history_recalc_compare(
    run_id: str,
    start_date: str,
    end_date: str,
    user_id: int = None,
    strategy_type: StrategyType = None,
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """对比重算结果与生产 PG 数据；仅内部运维使用。"""
    from . import history_recalc as hr

    if not settings.internal_token or x_internal_token != settings.internal_token:
        raise HTTPException(status_code=401, detail="缺少内部凭证")

    def _run() -> dict:
        reports = []
        uids = [user_id] if user_id is not None else _active_user_ids()
        sts = [strategy_type] if strategy_type is not None else list(StrategyType)
        for uid in uids:
            for st in sts:
                dates = _trade_dates_between(start_date, end_date)
                for d in dates:
                    report = hr.compare_with_production(uid, st.value, d, run_id)
                    reports.append({
                        "user_id": uid, "strategy_type": st.value,
                        "signal_date": d, **report,
                    })
        return {"run_id": run_id, "reports": reports}

    try:
        return {"code": 200, "data": await asyncio.to_thread(_run)}
    except Exception as e:
        logger.error(f"重算对比失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/internal/history-recalc/apply")
async def apply_history_recalc(
    run_id: str,
    start_date: str,
    end_date: str,
    user_id: int = None,
    strategy_type: StrategyType = None,
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """把已核对的隔离重算结果回填生产表（仅内部运维使用）

    仅写 history_recalc_results 中指定 run_id / 日期范围的行，
    不广播通知、不写 Redis、不动持仓。调用方需先清理目标日期的污染数据。
    """
    from . import history_recalc as hr

    if not settings.internal_token or x_internal_token != settings.internal_token:
        raise HTTPException(status_code=401, detail="缺少内部凭证")
    try:
        data = await asyncio.to_thread(
            hr.apply_recalc_to_production,
            run_id, start_date, end_date, user_id,
            strategy_type.value if strategy_type else None,
        )
        return {"code": 200, "data": data, "message": "历史重算结果已回填"}
    except Exception as e:
        logger.error(f"历史重算回填失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _trade_dates_between(start_date: str, end_date: str) -> list[str]:
    """列出区间内的交易日（跳过周末与节假日）"""
    dates = []
    cur = datetime.strptime(start_date, "%Y-%m-%d")
    end = datetime.strptime(end_date, "%Y-%m-%d")
    while cur <= end:
        ds = cur.strftime("%Y-%m-%d")
        if _is_trade_day(ds):
            dates.append(ds)
        cur += timedelta(days=1)
    return dates


@app.post("/signals/backfill")
async def backfill_signal_outcomes(
    lookback_days: int = signal_tracker.DEFAULT_LOOKBACK_DAYS,
    all_users: bool = False,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """回填信号后收益：行情走完持有期后按 T+1 开盘价入场自动评估命中率与净收益

    all_users=True 时遍历全部启用账号（调度器使用），否则只回填当前账号。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    try:
        user_id = None if all_users else actor.user_id
        data = await asyncio.to_thread(signal_tracker.backfill_outcomes, lookback_days, user_id)
        return {"code": 200, "data": data, "message": "信号收益回填完成"}
    except Exception as e:
        logger.error(f"回填信号收益失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==================== 回测执行（同步接口与后台任务共用） ====================

# 回测单次 10~20 秒，走同步 HTTP 时手机切换网络会让浏览器断开连接并重发请求：
# 用户看到「回测失败」，后端却已经算完并写库，重发一次就多出一条重复记录。
# 因此前端改为「提交任务 → 轮询状态」，提交端用参数指纹做幂等，任务状态存 Redis。
_BACKTEST_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="backtest-task")
_BACKTEST_TASK_TTL = 1800   # 任务状态保留 30 分钟，够前端轮询与刷新后查询
_BACKTEST_LOCK_TTL = 900    # 同参数任务锁，任务结束立即释放


def _merge_backtest_params(user_id: int, request: BacktestRequest) -> StrategyParams:
    """回测参数采用“当前策略配置 + 请求覆盖字段”合并：
    前端仅提交表单可见字段，未提交字段必须保留配置中的止损模式/评分门槛/冷却期等，
    否则会退化为 StrategyParams 模型默认值（fixed 止损、高买入门槛），与页面展示的配置严重不一致。
    """
    config = _user_configs(user_id).get(request.strategy_type)
    if not config:
        raise HTTPException(status_code=400, detail="未知策略类型")
    if request.params is None:
        return config.params
    incoming = request.params.model_dump(exclude_unset=True)
    return config.params.model_copy(update=incoming)


def _backtest_fingerprint(request: BacktestRequest, params: StrategyParams) -> str:
    """同账号下「策略 + 区间 + 本金 + 完整参数」的指纹，用于识别重复提交"""
    payload = json.dumps(
        {
            "strategy_type": request.strategy_type.value,
            "start_date": request.start_date,
            "end_date": request.end_date,
            "initial_capital": round(float(request.initial_capital), 2),
            "params": params.model_dump(),
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _execute_backtest(
    user_id: int,
    strategy_type: StrategyType,
    start_date: str,
    end_date: str,
    initial_capital: float,
    params: StrategyParams,
    on_progress=None,
) -> dict:
    """执行一次回测并落库（同步），返回完整结果

    on_progress(done, total): 逐日回放进度回调，同步接口不传，异步任务用它刷新任务进度。
    """
    scope = user_scope(user_id)
    daily_data = influx_query.query_daily_sectors(start_date, end_date)
    if not daily_data:
        raise HTTPException(status_code=404, detail="没有可用的历史数据")

    sorted_dates = sorted(daily_data.keys())
    trading_days = len(sorted_dates)
    logger.info(f"回测 {strategy_type.value}: {trading_days} 个交易日, {sorted_dates[0]} ~ {sorted_dates[-1]}")

    # 获取上证指数数据作为基准
    sh_returns = influx_query.query_sh_index_returns(sorted_dates[0], sorted_dates[-1])
    result_data = _run_backtest_core(
        daily_data, sorted_dates, strategy_type, params, initial_capital,
        return_full=True, sh_index_returns=sh_returns, on_progress=on_progress,
    )

    bt_id = f"bt_{strategy_type.value}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
    result_data["id"] = bt_id
    result_data["created_at"] = datetime.now().isoformat()

    # 保存回测结果到Redis（按账号隔离）
    redis_mgr.setex(f"{scope}:backtest:{bt_id}", 7 * 86400, json.dumps(result_data, ensure_ascii=False))

    # 保存到回测历史列表
    history_key = f"{scope}:backtest_history:{strategy_type.value}"
    history_entry = {
        "id": bt_id,
        "strategy_type": strategy_type.value,
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": initial_capital,
        "total_return": result_data["total_return"],
        "annual_return": result_data["annual_return"],
        "max_drawdown": result_data["max_drawdown"],
        "sharpe_ratio": result_data.get("sharpe_ratio", 0),
        "params": params.model_dump(),
        "created_at": result_data["created_at"],
        "trading_days": trading_days,
    }
    try:
        history_raw = redis_mgr.get(history_key)
        history = json.loads(history_raw) if history_raw else []
    except Exception:
        history = []
    history.insert(0, history_entry)
    history = history[:20]
    redis_mgr.setex(history_key, 30 * 86400, json.dumps(history, ensure_ascii=False))

    return result_data


def _update_backtest_task(task_key: str, **fields) -> None:
    """合并更新任务状态（状态量小，整体重写即可）"""
    raw = redis_mgr.get(task_key)
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}
    data.update(fields)
    redis_mgr.setex(task_key, _BACKTEST_TASK_TTL, json.dumps(data, ensure_ascii=False))


def _run_backtest_task(
    user_id: int,
    task_key: str,
    lock_key: str,
    strategy_type: StrategyType,
    start_date: str,
    end_date: str,
    initial_capital: float,
    params: StrategyParams,
) -> None:
    """后台线程执行回测，状态写 Redis 供前端轮询"""
    started_at = datetime.now()
    last_progress = -1

    def report_progress(done: int, total: int) -> None:
        """逐日回放占进度 5%~95%，余下留给取数与落库；每涨 3 个百分点写一次 Redis"""
        nonlocal last_progress
        percent = 5 + int(done / max(total, 1) * 90)
        if percent - last_progress < 3 and done < total:
            return
        last_progress = percent
        _update_backtest_task(
            task_key, status="running", progress=percent,
            progress_done=done, progress_total=total,
            elapsed_seconds=round((datetime.now() - started_at).total_seconds(), 1),
            updated_at=datetime.now().isoformat(),
        )

    _update_backtest_task(
        task_key, status="running", progress=1,
        elapsed_seconds=0, updated_at=datetime.now().isoformat(),
    )
    try:
        result_data = _execute_backtest(
            user_id, strategy_type, start_date, end_date, initial_capital, params,
            on_progress=report_progress,
        )
        _update_backtest_task(
            task_key, status="done", progress=100, bt_id=result_data["id"],
            elapsed_seconds=round((datetime.now() - started_at).total_seconds(), 1),
            finished_at=datetime.now().isoformat(), updated_at=datetime.now().isoformat(),
        )
    except HTTPException as e:
        logger.error(f"回测任务失败: {e.detail}")
        _update_backtest_task(
            task_key, status="failed", error=str(e.detail),
            finished_at=datetime.now().isoformat(), updated_at=datetime.now().isoformat(),
        )
    except Exception as e:
        logger.error(f"回测任务失败: {e}")
        _update_backtest_task(
            task_key, status="failed", error=str(e),
            finished_at=datetime.now().isoformat(), updated_at=datetime.now().isoformat(),
        )
    finally:
        # 任务结束后释放锁，相同参数可以立即重跑
        redis_mgr.delete(lock_key)


@app.post("/backtest/async")
async def submit_backtest(
    request: BacktestRequest,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """提交回测任务（异步执行，用 GET /backtest/task/{task_id} 轮询）

    相同参数在任务结束前重复提交会复用同一个 task_id，避免网络重发产生重复记录。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    scope = user_scope(actor.user_id)
    params = _merge_backtest_params(actor.user_id, request)

    task_id = f"btt_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}"
    task_key = f"{scope}:backtest_task:{task_id}"
    lock_key = f"{scope}:backtest_submit:{_backtest_fingerprint(request, params)}"
    now = datetime.now().isoformat()

    # 先写任务状态再抢锁：锁一旦可见，其指向的任务状态必然已就绪，
    # 重复提交读到锁时不会出现「锁已存在但状态还没写」的空窗。
    _update_backtest_task(
        task_key, task_id=task_id, status="queued",
        strategy_type=request.strategy_type.value,
        start_date=request.start_date, end_date=request.end_date,
        initial_capital=request.initial_capital,
        created_at=now, updated_at=now,
    )

    # SET NX 保证并发/重发的两次提交只有一个能创建任务（M6）
    try:
        claimed = bool(redis_mgr.client.set(lock_key, task_id, nx=True, ex=_BACKTEST_LOCK_TTL))
    except Exception as e:
        # 不再降级为无条件提交：锁不可用时重复提交会创建多个后台任务
        logger.error(f"回测提交锁不可用，拒绝提交: {e}")
        redis_mgr.delete(task_key)
        raise HTTPException(status_code=503, detail="提交锁服务暂不可用，请稍后重试")

    if not claimed:
        existing_task = redis_mgr.get(lock_key)
        raw = redis_mgr.get(f"{scope}:backtest_task:{existing_task}") if existing_task else None
        redis_mgr.delete(task_key)  # 丢弃本次多写的任务状态
        if existing_task and raw:
            logger.info(f"回测重复提交，复用任务 {existing_task}")
            return {"code": 200, "data": {**json.loads(raw), "reused": True}}
        # 锁指向的任务状态已不存在（数据异常），宁可让用户重试也不重复计算
        redis_mgr.delete(lock_key)
        raise HTTPException(status_code=503, detail="回测提交冲突，请重试")

    try:
        _BACKTEST_EXECUTOR.submit(
            _run_backtest_task, actor.user_id, task_key, lock_key, request.strategy_type,
            request.start_date, request.end_date, request.initial_capital, params,
        )
    except Exception as e:
        logger.error(f"回测任务提交失败: {e}")
        redis_mgr.delete(lock_key)
        _update_backtest_task(task_key, status="failed", error=f"任务提交失败: {e}", updated_at=now)
        raise HTTPException(status_code=500, detail=f"回测任务提交失败: {e}")

    return {"code": 200, "data": {"task_id": task_id, "status": "queued", "reused": False}}


@app.get("/backtest/task/{task_id}")
def get_backtest_task(
    task_id: str,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """查询回测任务状态（账号隔离，他人 task_id 不可见）"""
    actor = _resolve_actor(authorization, x_internal_token)
    raw = redis_mgr.get(f"{user_scope(actor.user_id)}:backtest_task:{task_id}")
    if not raw:
        raise HTTPException(status_code=404, detail="回测任务不存在或已过期")
    return {"code": 200, "data": json.loads(raw)}


@app.post("/backtest")
async def run_backtest(
    request: BacktestRequest,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """运行策略回测 - 基于真实历史数据逐日回放（结果仅归当前账号）

    同步接口，供 scheduler / mcp-agent / ai-decision 等内部服务调用；
    浏览器侧走 /backtest/async + 轮询，避免长连接被手机网络切换中断。
    """
    actor = _resolve_actor(authorization, x_internal_token)
    try:
        params = _merge_backtest_params(actor.user_id, request)
        # 放到线程池执行，避免阻塞事件循环
        loop = asyncio.get_event_loop()
        result_data = await loop.run_in_executor(
            None,
            lambda: _execute_backtest(
                actor.user_id, request.strategy_type, request.start_date,
                request.end_date, request.initial_capital, params,
            ),
        )
        return {"code": 200, "data": result_data}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"回测失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 历史 K 线按日期区间做进程内缓存：同一交易日内所有账号的批量计算
# 只打一次 InfluxDB，而不是每个账号每个策略各打两次（N×3 放大）












@app.get("/backtest/history")
def get_backtest_history(
    strategy_type: StrategyType = None,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """获取当前账号的回测历史记录"""
    actor = _resolve_actor(authorization, x_internal_token)
    scope = user_scope(actor.user_id)
    try:
        results = []
        if strategy_type:
            keys = [f"{scope}:backtest_history:{strategy_type.value}"]
        else:
            keys = [f"{scope}:backtest_history:{st.value}" for st in StrategyType]

        for key in keys:
            raw = redis_mgr.get(key)
            if raw:
                results.extend(json.loads(raw))

        results.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return {"code": 200, "data": results}
    except Exception as e:
        logger.error(f"获取回测历史失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/backtest/{bt_id}")
def get_backtest_detail(
    bt_id: str,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """获取当前账号的回测详情（他人 bt_id 不可见）"""
    actor = _resolve_actor(authorization, x_internal_token)
    raw = redis_mgr.get(f"{user_scope(actor.user_id)}:backtest:{bt_id}")
    if raw:
        return {"code": 200, "data": json.loads(raw)}
    raise HTTPException(status_code=404, detail="回测记录不存在")


@app.get("/data/availability")
def get_data_availability():
    """查询InfluxDB中历史数据的可用日期范围"""
    try:
        min_date, max_date = influx_query.get_available_date_range()
        return {
            "code": 200,
            "data": {
                "has_data": bool(min_date and max_date),
                "min_date": min_date,
                "max_date": max_date,
            },
        }
    except Exception as e:
        logger.error(f"查询数据可用范围失败: {e}")
        return {"code": 200, "data": {"has_data": False, "min_date": "", "max_date": ""}}


# 个人偏好（按用户保存）：实时推送开关与订阅的策略档位
USER_SETTINGS_KEYS = {"ws_push_enabled", "ws_push_strategy_types"}
# 系统级参数（全局一份，仅管理员可改）：数据源、缓存天数、调度时间
SYSTEM_SETTINGS_KEYS = {
    "data_source",
    "data_source_config",
    "cache_ttl_days",
    "scheduler_enabled",
    "scheduler_times",
}
ALLOWED_SETTINGS_KEYS = USER_SETTINGS_KEYS | SYSTEM_SETTINGS_KEYS

SETTINGS_DEFAULTS = {
    "ws_push_enabled": True,
    "ws_push_strategy_types": ["AGGRESSIVE", "MODERATE", "CONSERVATIVE"],
    "data_source": "akshare_ths",
    "data_source_config": {
        "name": "AkShare (同花顺)",
        "is_mock": False,
        "description": "AkShare同花顺数据源，提供真实K线和行业汇总数据",
    },
    "cache_ttl_days": 7,
    "scheduler_enabled": True,
    "scheduler_times": {
        "collect": "15:30",
        "calculate": "15:35",
        "north_bound": "16:00",
    },
}


def _user_settings_key(user_id: int, key: str) -> str:
    return f"{user_scope(user_id)}:settings:{key}"


def _parse_setting(raw):
    """解析历史遗留的非 JSON 格式（str(True) / str(123)）"""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        if raw == "True":
            return True
        if raw == "False":
            return False
        try:
            return int(raw)
        except (ValueError, TypeError):
            return raw


def _read_setting(redis_key: str):
    raw = redis_mgr.get(redis_key)
    return None if raw is None else _parse_setting(raw)


def _migrate_legacy_user_settings():
    """历史全局个人设置归并到管理员账号（幂等）

    改造前 ws_push_* 存在 settings:* 全局键里，多用户共用一份。这里把它们搬到
    user:1 下（管理员），并删除旧键，避免"全局设置"与新口径并存造成误读。
    """
    for key in USER_SETTINGS_KEYS:
        legacy_key = f"settings:{key}"
        legacy_value = redis_mgr.get(legacy_key)
        if legacy_value is None:
            continue
        target_key = _user_settings_key(ADMIN_USER_ID, key)
        if redis_mgr.get(target_key) is None:
            redis_mgr.set(target_key, legacy_value)
            logger.info(f"历史设置迁移到管理员账号: {legacy_key} -> {target_key}")
        redis_mgr.delete(legacy_key)


@app.get("/settings")
def get_system_settings(authorization: str | None = Header(None, alias="Authorization")):
    """获取设置：个人偏好取自当前用户，系统级参数全局共享"""
    user = _require_user(authorization)
    try:
        settings_map = dict(SETTINGS_DEFAULTS)
        for key in SYSTEM_SETTINGS_KEYS:
            value = _read_setting(f"settings:{key}")
            if value is not None:
                settings_map[key] = value
        for key in USER_SETTINGS_KEYS:
            value = _read_setting(_user_settings_key(user.user_id, key))
            if value is not None:
                settings_map[key] = value
        return {"code": 200, "data": settings_map}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取设置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/settings")
def update_system_settings(settings_body: dict, authorization: str | None = Header(None, alias="Authorization")):
    """更新设置：个人偏好写入当前用户，系统级参数仅管理员可改"""
    user = _require_user(authorization)
    invalid_keys = set(settings_body.keys()) - ALLOWED_SETTINGS_KEYS
    if invalid_keys:
        raise HTTPException(status_code=400, detail=f"不允许的设置项: {', '.join(invalid_keys)}")

    system_updates = set(settings_body.keys()) & SYSTEM_SETTINGS_KEYS
    if system_updates and not user.is_admin:
        raise HTTPException(
            status_code=403,
            detail=f"系统级设置仅管理员可修改: {', '.join(sorted(system_updates))}",
        )

    try:
        updated = {}
        for key, value in settings_body.items():
            redis_key = _user_settings_key(user.user_id, key) if key in USER_SETTINGS_KEYS else f"settings:{key}"
            redis_mgr.set(redis_key, json.dumps(value, ensure_ascii=False))
            updated[key] = value
        logger.info(f"设置已更新: user={user.user_id}, keys={list(updated.keys())}")
        return {"code": 200, "message": "设置已更新", "data": updated}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"更新设置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))




# 全局叠加回测进度状态（与寻优同构：后台线程执行，请求立即返回）
_overlay_progress = {"active": False, "completed": 0, "total": 1, "error": None}
# 最近一次完成的叠加回测完整结果（前端轮询拉取）
_overlay_result: dict | None = None

# 全局寻优进度状态
_optimization_progress = {
    "active": False,
    "completed": 0,
    "total": 0,
    "best_return": 0.0,
    "best_sharpe": 0.0,
}# 最近一次寻优的完整结果（完成后写入，供前端轮询拉取）
_optimization_result: dict = None


def _run_optimization(daily_data, sorted_dates, strategy_type, initial_capital, n_trials, sh_index_returns=None, n_jobs=1, oos_dates=None):
    """执行 Optuna 优化（支持并行 + 进度日志 + 样本外验证）

    优化目标为夏普比率（已扣无风险利率、空仓期按无风险利率计息）。
    不再使用 总收益/最大回撤：该比值在回撤趋零时会被无限放大，会系统性地
    选出"仓位极小、几乎不交易"的无效参数。

    Args:
        n_jobs: 并行数。1=串行可复现，>1=并行但结果不可复现
        oos_dates: 样本外交易日列表；非空时先在剩余区间寻优，再在该区间做样本外验证
    """
    global _optimization_result
    import optuna
    import threading
    optuna.logging.set_verbosity(optuna.logging.WARNING)

    if n_jobs > 1:
        logger.warning(f"并行模式(n_jobs={n_jobs})下结果不可复现，如需复现请设 n_jobs=1")
    n_jobs = min(n_jobs, n_trials)

    # 训练/样本外切分：样本外区间不参与寻优，仅用于验证参数泛化能力
    oos_set = set(oos_dates or [])
    train_dates = [d for d in sorted_dates if d not in oos_set] if oos_set else list(sorted_dates)
    if len(train_dates) < 10:
        # 训练区间过短时退化为全样本寻优（接口层默认仅在 >=60 个交易日时切分）
        train_dates = list(sorted_dates)
        oos_set = set()

    progress_lock = threading.Lock()
    _optimization_progress.update({
        "active": True, "completed": 0, "total": n_trials + (1 if oos_set else 0),
        "best_return": 0.0, "best_sharpe": 0.0,
    })

    try:
        # 预加载板块历史一次，全部试验复用（避免每次回测重复查询InfluxDB）
        history_cache = _load_sector_history_cache(train_dates)

        def objective(trial):
            params_dict = _suggest_params(trial, strategy_type)
            params = StrategyParams(**params_dict)
            result = _run_backtest_core(daily_data, train_dates, strategy_type, params, initial_capital,
                                        sh_index_returns=sh_index_returns, history_cache=history_cache)
            sharpe = result["sharpe_ratio"]
            # 惩罚无效解：样本内交易笔数过少时夏普不具备统计意义
            score = sharpe if result["trade_count_actual"] >= 3 else sharpe - 10.0

            # 缓存回测结果到 trial user attributes，避免后续重算
            trial.set_user_attr("total_return", result["total_return"])
            trial.set_user_attr("annual_return", result["annual_return"])
            trial.set_user_attr("max_drawdown", result["max_drawdown"])
            trial.set_user_attr("sharpe_ratio", sharpe)
            trial.set_user_attr("win_rate", result["win_rate"])
            trial.set_user_attr("turnover_rate", result["turnover_rate"])
            trial.set_user_attr("profit_factor", result["profit_factor"])
            trial.set_user_attr("trade_count", result["trade_count_actual"])
            trial.set_user_attr("params", params_dict)

            with progress_lock:
                _optimization_progress["completed"] += 1
                if result["total_return"] > _optimization_progress["best_return"]:
                    _optimization_progress["best_return"] = result["total_return"]
                if sharpe > _optimization_progress["best_sharpe"]:
                    _optimization_progress["best_sharpe"] = sharpe

            return score

        study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=42))
        study.optimize(objective, n_trials=n_trials, n_jobs=n_jobs, show_progress_bar=False)

        # 从缓存的 trial attributes 读取结果（不重跑回测）
        all_results = []
        for trial in study.trials:
            if trial.state == optuna.trial.TrialState.COMPLETE and trial.user_attrs:
                all_results.append({
                    "params": trial.user_attrs.get("params", {}),
                    "total_return": trial.user_attrs.get("total_return", 0),
                    "trial": trial.number,
                    "annual_return": trial.user_attrs.get("annual_return", 0),
                    "max_drawdown": trial.user_attrs.get("max_drawdown", 0),
                    "sharpe_ratio": trial.user_attrs.get("sharpe_ratio", 0),
                    "win_rate": trial.user_attrs.get("win_rate", 0),
                    "turnover_rate": trial.user_attrs.get("turnover_rate", 0),
                    "profit_factor": trial.user_attrs.get("profit_factor", 0),
                    "trade_count": trial.user_attrs.get("trade_count", 0),
                    "objective_score": round(trial.value, 4) if trial.value else 0,
                })

        all_results.sort(key=lambda x: x["sharpe_ratio"], reverse=True)

        best_params_dict = _suggest_params(study.best_trial, strategy_type)
        best_params = StrategyParams(**best_params_dict)
        final_result = _run_backtest_core(daily_data, train_dates, strategy_type, best_params, initial_capital,
                                          return_full=True, sh_index_returns=sh_index_returns, history_cache=history_cache)

        # 样本外验证：用训练得到的最优参数在未参与寻优的区间回测（历史预热仅取自该区间之前）
        oos_result = None
        if oos_set:
            oos_sorted = sorted(oos_set)
            oos_history = _load_sector_history_cache(oos_sorted)
            # 样本外必须以「训练集结束时的权益」为初始资金：若同样按 100 万起算，
            # 与训练集拼接后收益曲线会在切分点处跳变（不连续）。
            oos_capital = final_result.get("final_capital") or initial_capital
            # 基准净值同样继承训练集末的值：否则策略曲线连续、基准曲线却在切分点跳变
            train_nav = final_result.get("nav_curve") or []
            oos_bench_start = train_nav[-1].get("benchmark") if train_nav else None
            logger.info(f"样本外初始资金={oos_capital:.2f}, 基准起点={oos_bench_start}")
            oos_result = _run_backtest_core(daily_data, oos_sorted, strategy_type, best_params, oos_capital,
                                            return_full=True, sh_index_returns=sh_index_returns, history_cache=oos_history,
                                            initial_bench_capital=oos_bench_start)
            with progress_lock:
                _optimization_progress["completed"] += 1
            logger.info(f"样本外验证 {oos_sorted[0]}~{oos_sorted[-1]}: 收益={oos_result['total_return']*100:.2f}%, "
                        f"回撤={oos_result['max_drawdown']*100:.2f}%, 夏普={oos_result['sharpe_ratio']}")

        logger.info(f"自动寻优完成: {len(all_results)} 次有效试验({n_jobs}线程并行), "
                    f"样本内收益={final_result['total_return']*100:.2f}%, 夏普={final_result['sharpe_ratio']}")

        # 全区间汇总：训练集 + 样本外拼接后重算指标，使顶部指标与完整曲线口径一致。
        # （此前顶部指标取自训练集 best_result，与拼接曲线末端的资金对不上）
        combined_summary = None
        if oos_result:
            combined_nav = (final_result.get("nav_curve") or []) + (oos_result.get("nav_curve") or [])
            combined_summary = _summarize_nav_curve(
                combined_nav, getattr(best_params, "risk_free_rate", 0.02))
            if combined_summary:
                combined_summary["trade_count_actual"] = (
                    final_result.get("trade_count_actual", 0)
                    + oos_result.get("trade_count_actual", 0))
                logger.info(
                    f"全区间汇总: {len(combined_nav)} 日, "
                    f"总收益={combined_summary['total_return'] * 100:.2f}%, "
                    f"回撤={combined_summary['max_drawdown'] * 100:.2f}%, "
                    f"夏普={combined_summary['sharpe_ratio']}")

        result_payload = {
            "combined_summary": combined_summary,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "strategy_type": strategy_type.value if hasattr(strategy_type, "value") else str(strategy_type),
            "n_trials": n_trials,
            "best_params": best_params_dict,
            "best_result": final_result,
            "all_results": all_results,
            "out_of_sample": oos_result,
            "train_range": [train_dates[0], train_dates[-1]] if train_dates else [],
            "oos_range": [sorted(oos_set)[0], sorted(oos_set)[-1]] if oos_set else [],
        }
        _optimization_result = result_payload
        # 追加历史摘要（最新在前），仅保留最近 20 次；完整结果另存归档供「查看详情」
        opt_id = result_payload["created_at"]
        _optimization_history.insert(0, {
            "id": opt_id,
            "created_at": opt_id,
            "strategy_type": result_payload["strategy_type"],
            "n_trials": n_trials,
            "trial_count": len(all_results),
            "sharpe_ratio": final_result.get("sharpe_ratio", 0),
            "total_return": final_result.get("total_return", 0),
            "max_drawdown": final_result.get("max_drawdown", 0),
            "train_range": result_payload["train_range"],
        })
        _optimization_archive[opt_id] = result_payload
        # 淘汰超出 20 条的旧记录时同步清归档，避免内存无限增长
        for old in _optimization_history[20:]:
            _optimization_archive.pop(old.get("id"), None)
        del _optimization_history[20:]
        return {"code": 200, "data": result_payload}
    finally:
        # 任何异常都必须复位，否则后续寻优会被 active 标志永久阻塞
        _optimization_progress["active"] = False


# 历史寻优记录摘要（最新在前，最多 20 条），供前端按时间倒序展示
_optimization_history: list = []
# 历史记录对应的完整结果归档，按 id（created_at）索引，供「查看详情」拉取
_optimization_archive: dict = {}


@app.get("/data/replay/strategy-optimize/history")
def get_optimize_history():
    """获取历史寻优记录（最新在前，按完成时间倒序）"""
    return {"code": 200, "data": list(_optimization_history)}


@app.get("/data/replay/strategy-optimize/history/{opt_id}")
def get_optimize_history_detail(opt_id: str):
    """获取某次历史寻优的完整结果，供点击历史记录查看详情"""
    result = _optimization_archive.get(opt_id)
    if not result:
        raise HTTPException(status_code=404, detail="该寻优记录已过期或不存在")
    return {"code": 200, "data": result}


@app.get("/data/replay/optimize-progress")
def get_optimize_progress():
    """获取当前寻优进度"""
    return {"code": 200, "data": dict(_optimization_progress)}


@app.get("/data/replay/strategy-optimize/result")
def get_optimize_result():
    """获取最近一次完成的寻优结果"""
    global _optimization_result
    if _optimization_progress["active"]:
        return {"code": 200, "data": {"status": "running", "result": None}}
    return {"code": 200, "data": {"status": "done", "result": _optimization_result}}


@app.post("/data/replay/strategy-optimize")
async def optimize_strategy_params(request_body: dict):
    """自动寻优 - 使用 Optuna 贝叶斯优化找最优参数"""
    try:
        import optuna
        optuna.logging.set_verbosity(optuna.logging.WARNING)

        start_date = request_body.get("start_date", "")
        end_date = request_body.get("end_date", "")
        strategy_type_str = request_body.get("strategy_type", "MODERATE")
        initial_capital = request_body.get("initial_capital", 1000000.0)
        n_trials = request_body.get("n_trials", 50)
        n_jobs = request_body.get("n_jobs", 1)  # 默认串行可复现

        if not start_date or not end_date:
            raise HTTPException(status_code=400, detail="必须提供 start_date 和 end_date")

        try:
            strategy_type = StrategyType(strategy_type_str)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"未知策略类型: {strategy_type_str}")

        daily_data = influx_query.query_daily_sectors(start_date, end_date)
        if not daily_data:
            raise HTTPException(status_code=404, detail="该时间范围内无历史数据")

        # 已有寻优任务进行中则拒绝重复启动
        if _optimization_progress["active"]:
            raise HTTPException(status_code=409, detail="已有寻优任务运行中，请稍候")

        sorted_dates = sorted(daily_data.keys())

        # 留出后 30% 作为样本外区间（不参与寻优），避免在同一段数据上选参数又报收益
        oos_dates = None
        if request_body.get("walk_forward", True) and len(sorted_dates) >= 60:
            split = int(len(sorted_dates) * 0.7)
            oos_dates = sorted_dates[split:]
            logger.info(f"自动寻优: {len(sorted_dates)} 个交易日, 最多 {n_trials} 次试验, "
                        f"样本外 {oos_dates[0]}~{oos_dates[-1]} ({len(oos_dates)}天)")
        else:
            logger.info(f"自动寻优: {len(sorted_dates)} 个交易日, 最多 {n_trials} 次试验")

        loop = asyncio.get_event_loop()

        # 获取上证指数数据作为基准
        sh_returns = await loop.run_in_executor(
            None,
            lambda: influx_query.query_sh_index_returns(sorted_dates[0], sorted_dates[-1]),
        )

        # 后台线程执行寻优（可能远超HTTP超时），请求立即返回，前端轮询进度后拉取结果
        global _optimization_result
        _optimization_result = None
        loop.run_in_executor(
            None,
            lambda: _run_optimization(daily_data, sorted_dates, strategy_type, initial_capital, n_trials,
                                      sh_index_returns=sh_returns, n_jobs=n_jobs, oos_dates=oos_dates),
        )
        return {"code": 200, "data": {"accepted": True, "message": "寻优已启动，请通过进度接口查询"}}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"自动寻优失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _suggest_params(trial, strategy_type: StrategyType) -> dict:
    """根据策略类型生成 Optuna 参数建议"""
    # 交易成本参数（固定）
    base = {
        "commission_rate": 0.0003,
        "stamp_tax_rate": 0.001,
        "slippage_rate": 0.001,
        "keep_overlap": True,
        "allow_empty": True,
    }

    if strategy_type == StrategyType.AGGRESSIVE:
        min_score = trial.suggest_float("min_score_threshold", 0.5, 2.5, step=0.5)
        return {
            **base,
            "top_n": trial.suggest_int("top_n", 1, 3),
            "max_position": 1.0,
            "hold_days": trial.suggest_int("hold_days", 3, 6),
            "capital_pct": trial.suggest_float("capital_pct", 0.5, 1.0, step=0.1),
            "stop_loss": trial.suggest_float("stop_loss", 0.05, 0.12, step=0.01),
            "min_score_threshold": min_score,
            "score_gap_threshold": trial.suggest_float("score_gap_threshold", 0.5, 2.0, step=0.5),
            "cooldown_days": trial.suggest_int("cooldown_days", 1, 6),
            "market_bear_threshold": trial.suggest_float("market_bear_threshold", 0.30, 0.45, step=0.05),
            "favorable_confirm_days": trial.suggest_int("favorable_confirm_days", 1, 2),
            "min_score_keep": min(min_score + 0.5, 2.5),
        }
    elif strategy_type == StrategyType.MODERATE:
        min_score = trial.suggest_float("min_score_threshold", 1.0, 3.0, step=0.5)
        return {
            **base,
            "top_n": trial.suggest_int("top_n", 2, 4),
            "max_position": 0.5,
            "hold_days": trial.suggest_int("hold_days", 3, 7),
            "capital_pct": 0.3,
            "stop_loss": trial.suggest_float("stop_loss", 0.03, 0.15, step=0.01),
            "min_score_threshold": min_score,
            "score_gap_threshold": trial.suggest_float("score_gap_threshold", 0.5, 2.0, step=0.5),
            "cooldown_days": trial.suggest_int("cooldown_days", 1, 3),
            "min_score_keep": min(min_score + 0.5, 3.0),
        }
    else:  # CONSERVATIVE
        min_score = trial.suggest_float("min_score_threshold", 1.5, 3.5, step=0.5)
        return {
            **base,
            "top_n": trial.suggest_int("top_n", 3, 5),
            "max_position": 0.3,
            "hold_days": trial.suggest_int("hold_days", 5, 10),
            "capital_pct": 0.2,
            "stop_loss": trial.suggest_float("stop_loss", 0.02, 0.10, step=0.01),
            "valuation_pct_max": 50,
            "min_score_threshold": min_score,
            "score_gap_threshold": trial.suggest_float("score_gap_threshold", 0.5, 2.0, step=0.5),
            "cooldown_days": trial.suggest_int("cooldown_days", 2, 5),
            "min_score_keep": min(min_score + 0.5, 3.5),
        }


def _run_overlay_task(daily_data, sorted_dates, strategy_type, params, initial_capital, sh_returns):
    """后台执行叠加回测，结果写入全局 _overlay_result。
    与寻优同构：HTTP 请求立即返回，计算在线程池进行，前端轮询进度/结果。
    """
    global _overlay_result
    try:
        result_data = _run_backtest_core(
            daily_data, sorted_dates, strategy_type, params, initial_capital,
            return_full=True, sh_index_returns=sh_returns,
        )
        nav_curve = result_data.pop("nav_curve", [])
        daily_signals = result_data.pop("daily_signals", [])
        position_changes = result_data.pop("position_changes", [])
        portfolio_snapshots = result_data.pop("portfolio_snapshots", [])
        _overlay_result = {
            "summary": result_data,
            "nav_curve": nav_curve,
            "daily_signals": daily_signals,
            "position_changes": position_changes,
            "portfolio_snapshots": portfolio_snapshots,
        }
        _overlay_progress.update({"active": False, "completed": 1, "total": 1, "error": None})
        logger.info(f"策略叠加回测完成: {len(sorted_dates)} 个交易日")
    except Exception as e:
        logger.error(f"后台策略叠加回测失败: {e}")
        _overlay_result = None
        _overlay_progress.update({"active": False, "completed": 0, "total": 1, "error": str(e)})


@app.get("/data/replay/strategy-overlay/progress")
def get_overlay_progress():
    """叠加回测进度（后台任务模式）"""
    return {"code": 200, "data": dict(_overlay_progress)}


@app.get("/data/replay/strategy-overlay/result")
def get_overlay_result():
    """最近一次完成的叠加回测完整结果"""
    if _overlay_progress["active"]:
        return {"code": 200, "data": {"status": "running", "result": None, "error": None}}
    if _overlay_progress.get("error"):
        return {"code": 200, "data": {"status": "failed", "result": None, "error": _overlay_progress["error"]}}
    return {"code": 200, "data": {"status": "done", "result": _overlay_result, "error": None}}


@app.post("/data/replay/strategy-overlay")
async def replay_strategy_overlay(
    request_body: dict,
    authorization: str | None = Header(None, alias="Authorization"),
    x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
):
    """数据回放 - 策略叠加：启动后台任务，立即返回；前端轮询进度后拉取结果。
    与寻优同构，计算不依赖前端连接——切页/刷新都不会中断回测。
    """
    global _overlay_result
    actor = _resolve_actor(authorization, x_internal_token)
    try:
        start_date = request_body.get("start_date", "")
        end_date = request_body.get("end_date", "")
        strategy_type_str = request_body.get("strategy_type", "MODERATE")
        initial_capital = request_body.get("initial_capital", 1000000.0)
        params_override = request_body.get("params", None)

        if not start_date or not end_date:
            raise HTTPException(status_code=400, detail="必须提供 start_date 和 end_date")

        try:
            strategy_type = StrategyType(strategy_type_str)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"未知策略类型: {strategy_type_str}")

        config = _user_configs(actor.user_id).get(strategy_type)
        if not config:
            raise HTTPException(status_code=400, detail="未知策略类型")
        params = StrategyParams(**params_override) if params_override else config.params

        daily_data = influx_query.query_daily_sectors(start_date, end_date)
        if not daily_data:
            raise HTTPException(status_code=404, detail="该时间范围内无历史数据")

        if _overlay_progress["active"]:
            raise HTTPException(status_code=409, detail="已有叠加回测运行中，请稍候")

        sorted_dates = sorted(daily_data.keys())
        loop = asyncio.get_event_loop()
        sh_returns = await loop.run_in_executor(
            None,
            lambda: influx_query.query_sh_index_returns(sorted_dates[0], sorted_dates[-1]),
        )

        _overlay_result = None
        _overlay_progress.update({"active": True, "completed": 0, "total": 1, "error": None})
        loop.run_in_executor(
            None,
            lambda: _run_overlay_task(daily_data, sorted_dates, strategy_type, params, initial_capital, sh_returns),
        )
        return {"code": 200, "data": {"accepted": True, "message": "叠加回测已启动，请通过进度接口查询"}}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"启动策略叠加回测失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==================== 策略工坊 ====================
# 用户自定义策略全部按 JWT 的 userId 归属；公开策略只读，复制才进入自己的账户。


def _workshop_strategy(user_id: int, strategy_id: int) -> dict:
    strategy = workshop.get_strategy(user_id, strategy_id)
    if not strategy:
        raise HTTPException(status_code=404, detail="策略不存在")
    return strategy


@app.post("/workshop/strategies")
async def workshop_create_strategy(
    payload: workshop.StrategyPayload,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    try:
        return {"code": 200, "data": workshop.create_strategy(user.user_id, payload)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/workshop/strategies")
async def workshop_list_strategies(
    scope: str = "mine",
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    if scope not in {"mine", "public"}:
        raise HTTPException(status_code=400, detail="scope 仅支持 mine/public")
    return {"code": 200, "data": workshop.list_strategies(user.user_id, scope)}


@app.get("/workshop/strategies/{strategy_id}")
async def workshop_get_strategy(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    strategy = workshop.get_strategy(user.user_id, strategy_id)
    if not strategy:
        strategy = workshop.get_strategy(user.user_id, strategy_id, public_only=True)
    if not strategy:
        raise HTTPException(status_code=404, detail="策略不存在")
    return {"code": 200, "data": strategy}


@app.put("/workshop/strategies/{strategy_id}")
async def workshop_update_strategy(
    strategy_id: int,
    payload: workshop.StrategyPayload,
    change_note: str = "",
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    try:
        updated = workshop.update_strategy(user.user_id, strategy_id, payload, change_note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not updated:
        raise HTTPException(status_code=404, detail="策略不存在")
    return {"code": 200, "data": updated}


@app.delete("/workshop/strategies/{strategy_id}")
async def workshop_delete_strategy(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    if not workshop.delete_strategy(user.user_id, strategy_id):
        raise HTTPException(status_code=404, detail="策略不存在")
    return {"code": 200, "message": "策略已删除"}


@app.get("/workshop/strategies/{strategy_id}/versions")
async def workshop_versions(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    _workshop_strategy(user.user_id, strategy_id)
    return {"code": 200, "data": workshop.list_versions(user.user_id, strategy_id)}


@app.post("/workshop/strategies/{strategy_id}/fork")
async def workshop_fork_strategy(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    try:
        copied = workshop.fork_strategy(user.user_id, strategy_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not copied:
        raise HTTPException(status_code=404, detail="公开策略不存在")
    return {"code": 200, "data": copied}


@app.post("/workshop/strategies/{strategy_id}/apply")
async def workshop_apply_strategy(
    strategy_id: int,
    request: workshop.ApplyRequest,
    authorization: str | None = Header(None, alias="Authorization"),
):
    """运行策略：simulation=历史回测；live=当日计算（沿用 signal.generated 链路）"""
    user = _require_user(authorization)
    if request.mode not in {"simulation", "live"}:
        raise HTTPException(status_code=400, detail="mode 仅支持 simulation/live")
    strategy = _workshop_strategy(user.user_id, strategy_id)
    started_at = datetime.now()
    try:
        if request.mode == "simulation":
            end_date = request.end_date or started_at.strftime("%Y-%m-%d")
            start_date = request.start_date or (started_at - timedelta(days=120)).strftime("%Y-%m-%d")
            backtest_request = BacktestRequest(
                strategy_type=StrategyType(strategy["scenario"]),
                start_date=start_date, end_date=end_date,
                initial_capital=request.initial_capital,
                params=workshop.params_from_strategy(strategy),
            )
            params = _merge_backtest_params(user.user_id, backtest_request)
            loop = asyncio.get_event_loop()
            raw = await loop.run_in_executor(
                None,
                lambda: _execute_backtest(
                    user.user_id, backtest_request.strategy_type, start_date, end_date,
                    request.initial_capital, params,
                ),
            )
            nav = raw.get("nav_curve") or []
            step = max(1, len(nav) // 120)
            result = {
                "start_date": start_date, "end_date": end_date,
                "initial_capital": request.initial_capital,
                "total_return": raw.get("total_return"), "annual_return": raw.get("annual_return"),
                "max_drawdown": raw.get("max_drawdown"), "sharpe_ratio": raw.get("sharpe_ratio"),
                "win_rate": raw.get("win_rate"), "trade_count": raw.get("trade_count"),
                "nav_curve": nav[::step],
                "note": "回测按风控参数逐日回放；触发条件与执行动作在实盘信号层生效",
            }
        else:
            response = await _calculate_for_user(
                user.user_id, StrategyType(strategy["scenario"]), allow_stale=True, force=True,
            )
            signals = response.get("data") or []
            # 信号本身不带板块行情/估值指标，按 sector_code 注入当日快照，
            # 使「强势动量/资金流入/低估值」等算法条件能在信号层真实匹配
            try:
                snapshot = await asyncio.to_thread(
                    _load_sector_snapshot, response.get("signal_date"), False
                ) or []
                sectors_by_code = {row.get("sector_code"): row for row in snapshot}
                for sig in signals:
                    row = sectors_by_code.get(sig.get("sector_code")) or {}
                    for field in workshop.SNAPSHOT_FIELDS:
                        if field in row:
                            sig[field] = row[field]
            except Exception as e:
                logger.warning(f"策略工坊注入板块指标失败，相关条件将不匹配: {e}")
            accepted, stats = workshop.apply_rules(signals, strategy)
            result = {
                "signal_date": response.get("signal_date"),
                "market_regime": response.get("market_regime"),
                "position_status": response.get("position_status"),
                "stats": stats, "signals": accepted,
                "note": "采纳信号沿用既有 signal.generated 链路；工坊规则仅过滤/调整本次生成的信号",
            }
        run = workshop.save_run(user.user_id, strategy_id, request.mode, "success", result,
                                started_at=started_at.strftime("%Y-%m-%d %H:%M:%S"))
        return {"code": 200, "data": {"run": run, "result": result}}
    except Exception as e:
        logger.error(f"策略工坊运行失败: strategy={strategy_id}, {e}")
        workshop.save_run(user.user_id, strategy_id, request.mode, "failed", error=str(e),
                          started_at=started_at.strftime("%Y-%m-%d %H:%M:%S"))
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/workshop/runs")
async def workshop_list_runs(
    strategy_id: int | None = None,
    limit: int = 50,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    return {"code": 200, "data": workshop.list_runs(user.user_id, strategy_id, min(limit, 100))}


@app.get("/workshop/runs/{run_id}")
async def workshop_get_run(
    run_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    run = workshop.get_run(user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return {"code": 200, "data": run}


@app.post("/workshop/strategies/{strategy_id}/like")
async def workshop_like_strategy(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    """点赞公开策略：同一账号只计一次（数据库唯一约束兜底）"""
    user = _require_user(authorization)
    if not workshop.get_strategy(user.user_id, strategy_id, public_only=True):
        raise HTTPException(status_code=404, detail="公开策略不存在")
    return {"code": 200, "data": workshop.like_strategy(user.user_id, strategy_id)}


@app.delete("/workshop/strategies/{strategy_id}/like")
async def workshop_unlike_strategy(
    strategy_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    if not workshop.get_strategy(user.user_id, strategy_id, public_only=True):
        raise HTTPException(status_code=404, detail="公开策略不存在")
    return {"code": 200, "data": workshop.unlike_strategy(user.user_id, strategy_id)}


@app.get("/workshop/algorithms/builtin")
async def workshop_builtin_algorithms(
    authorization: str | None = Header(None, alias="Authorization"),
):
    """系统内置算法：一键插入触发条件，字段与后端白名单保持一致"""
    _require_user(authorization)
    return {"code": 200, "data": workshop.BUILTIN_ALGORITHMS}


@app.get("/workshop/algorithms")
async def workshop_list_algorithms(
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    return {"code": 200, "data": workshop.list_algorithms(user.user_id)}


@app.post("/workshop/algorithms")
async def workshop_create_algorithm(
    payload: workshop.AlgorithmPayload,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    try:
        return {"code": 200, "data": workshop.create_algorithm(user.user_id, payload)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/workshop/algorithms/{algorithm_id}")
async def workshop_update_algorithm(
    algorithm_id: int,
    payload: workshop.AlgorithmPayload,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    try:
        updated = workshop.update_algorithm(user.user_id, algorithm_id, payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not updated:
        raise HTTPException(status_code=404, detail="算法不存在")
    return {"code": 200, "data": updated}


@app.delete("/workshop/algorithms/{algorithm_id}")
async def workshop_delete_algorithm(
    algorithm_id: int,
    authorization: str | None = Header(None, alias="Authorization"),
):
    user = _require_user(authorization)
    if not workshop.delete_algorithm(user.user_id, algorithm_id):
        raise HTTPException(status_code=404, detail="算法不存在")
    return {"code": 200, "message": "算法已删除"}


# 策略配置路由在全部依赖函数定义之后挂载，见 app/config_router.py
app.include_router(create_config_router(
    resolve_actor=_resolve_actor, user_configs=_user_configs,
    configs_lock=_CONFIGS_LOCK, default_templates=DEFAULT_CONFIG_TEMPLATES,
    save_configs=_save_configs_to_redis,
))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=settings.service_port)
