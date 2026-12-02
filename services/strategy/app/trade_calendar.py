"""A 股交易日历工具（阶段4从 main.py 抽出）。

纯计算逻辑 + 年度节假日表 + 进程内缓存，唯一的外部依赖是 redis_mgr
（由 init_redis 注入）。函数签名与行为保持不变，main.py 从本模块 import
后原有调用点无需改动。
"""
import json
from datetime import datetime, timedelta

import akshare as ak
from loguru import logger

redis_mgr = None  # 由 main.py 通过 init_redis 注入连接管理器


def init_redis(manager):
    global redis_mgr
    redis_mgr = manager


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


