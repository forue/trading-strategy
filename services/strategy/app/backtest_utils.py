"""回测公共辅助函数（阶段4从 main.py 抽出）。

被 main.py 与 backtest_engine.py 共同使用，避免循环 import。
函数体为原文精确搬移，逻辑零改动。
"""
import numpy as np
import threading
import time
from datetime import datetime

from .models import StrategyType
from .influx_query import influx_query
from loguru import logger

TRADING_DAYS_PER_YEAR = 252

def _calc_trade_cost(amount: float, commission_rate: float, stamp_tax_rate: float, slippage_rate: float, is_sell: bool = False) -> dict:
    commission = max(amount * commission_rate, 5.0)
    stamp_tax = amount * stamp_tax_rate if is_sell else 0.0
    slippage = amount * slippage_rate
    return {
        "commission": commission,
        "stamp_tax": stamp_tax,
        "slippage": slippage,
        "total": commission + stamp_tax + slippage,
    }



def _safe_num(value, default=0.0) -> float:
    """安全转换为 float，兼容 None / 空字符串 / NaN / Inf"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return v



def _resolve_daily_prices(sector_data: list, last_close: dict) -> dict:
    """解析当日伪价格，供逐仓份额记账使用

    优先使用数据源的 index_close / open；缺失时用最近收盘价与涨跌幅合成，
    保证只有涨跌幅的数据源也能得到自洽的价格序列。

    Args:
        sector_data: 当日板块数据列表
        last_close: {sector_code: 最近一次收盘价}

    Returns:
        {sector_code: {"open": float, "close": float, "chg": float, "prev_close": float}}
    """
    px = {}
    for s in sector_data:
        code = s.get("sector_code")
        if not code:
            continue
        chg = _safe_num(s.get("index_change_pct", 0)) / 100.0
        close_p = _safe_num(s.get("index_close", 0))
        prev = _safe_num(last_close.get(code, 0))
        if close_p <= 0:
            base = prev if prev > 0 else 100.0
            close_p = base * (1 + chg)
        if close_p <= 0:
            continue
        if prev <= 0:
            prev = close_p / (1 + chg) if chg > -0.99 else close_p
            if prev <= 0:
                prev = close_p
        open_p = _safe_num(s.get("open", 0))
        if open_p <= 0:
            open_p = prev
        px[code] = {"open": open_p, "close": close_p, "chg": chg, "prev_close": prev}
    return px



def _summarize_nav_curve(nav_list: list, risk_free_rate: float = 0.02) -> dict | None:
    """对拼接后的完整净值曲线重算全区间指标（训练集 + 样本外）

    指标口径与 _run_backtest_core 内部保持一致：
    - 年化按 252 交易日；夏普按超额日收益 (mean * 252) / (std * sqrt(252))
    - 最大回撤按净值峰值回算；日胜率为日收益 > 0 的占比
    用于让寻优结果顶部指标与拼接后的完整曲线一致，而非仅反映训练集。
    """
    navs = [_safe_num(x.get("nav")) for x in (nav_list or [])]
    navs = [v for v in navs if v > 0]
    if len(navs) < 2:
        return None

    n = len(navs)
    first, last = navs[0], navs[-1]
    total_return = last / first - 1 if first > 0 else 0.0
    annual_return = ((1 + total_return) ** (TRADING_DAYS_PER_YEAR / n) - 1
                     if total_return > -1 else -1.0)

    peak, max_dd = navs[0], 0.0
    for v in navs:
        if v > peak:
            peak = v
        dd = (peak - v) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    rets = np.diff(navs) / navs[:-1]
    rf_daily = (1 + _safe_num(risk_free_rate)) ** (1 / TRADING_DAYS_PER_YEAR) - 1
    std = float(np.std(rets))
    sharpe = 0.0
    if std > 0:
        sharpe = float((np.mean(rets - rf_daily) * TRADING_DAYS_PER_YEAR)
                       / (std * np.sqrt(TRADING_DAYS_PER_YEAR)))

    return {
        "initial_capital": round(first, 2),
        "final_capital": round(last, 2),
        "total_return": round(total_return, 6),
        "annual_return": round(annual_return, 6),
        "max_drawdown": round(max_dd, 6),
        "sharpe_ratio": round(sharpe, 4),
        "daily_win_rate": round(float(np.mean(rets > 0)), 4),
        "trading_days": n,
    }



def _empty_backtest_result(strategy_type, initial_capital, return_full):
    """返回空的回测结果"""
    result = {
        "strategy_type": strategy_type.value if hasattr(strategy_type, "value") else str(strategy_type),
        "start_date": "",
        "end_date": "",
        "initial_capital": initial_capital,
        "final_capital": initial_capital,
        "total_return": 0.0,
        "annual_return": 0.0,
        "max_drawdown": 0.0,
        "sharpe_ratio": 0.0,
        "win_rate": 0.0,
        "daily_win_rate": 0.0,
        "trading_days": 0,
        "trade_count": 0,
        "buy_count": 0,
        "sell_count": 0,
        "closed_trades": 0,
        "total_commission": 0.0,
        "total_stamp_tax": 0.0,
        "total_slippage_cost": 0.0,
        "total_trade_cost": 0.0,
        "total_traded_amount": 0.0,
        "trade_count_actual": 0,
        "turnover_rate": 0.0,
        "empty_days_pct": 0.0,
        "profit_factor": 0.0,
        "max_consecutive_wins": 0,
        "max_consecutive_losses": 0,
        "risk_free_rate": 0.0,
        "params": {},
    }
    if return_full:
        result["nav_curve"] = []
        result["daily_signals"] = []
        result["position_changes"] = []
        result["portfolio_snapshots"] = []
    return result


_HISTORY_CACHE: dict[tuple, tuple[float, dict]] = {}
_HISTORY_LOCK = threading.Lock()
_HISTORY_CACHE_TTL = 600
_HISTORY_CACHE_MAX = 4


def _load_sector_history_cache(sorted_dates, use_memo: bool = True) -> dict:
    """批量加载所有板块历史数据（2次InfluxDB查询），供回测/信号计算复用

    Returns:
        {sector_code: [rows按date升序, 合并K线(OHLCV)与资金流/估值字段], ...}
    """
    cache_key = (sorted_dates[0], sorted_dates[-1]) if sorted_dates else None
    now = time.monotonic()
    if use_memo and cache_key is not None:
        with _HISTORY_LOCK:
            hit = _HISTORY_CACHE.get(cache_key)
        if hit and now - hit[0] < _HISTORY_CACHE_TTL:
            return hit[1]

    sector_history_cache = {}
    try:
        from datetime import timedelta
        # 回溯 400 自然日 ≈ 270 个交易日，覆盖最长因子窗口（trend 60日均线、technical 35日等）
        hist_start = (datetime.strptime(sorted_dates[0], "%Y-%m-%d") - timedelta(days=400)).strftime("%Y-%m-%d")
        hist_end = sorted_dates[-1]
        all_kline = influx_query.query_all_sector_kline(hist_start, hist_end)
        all_flow = influx_query.query_daily_sectors(hist_start, hist_end)
        flow_by_sector = {}
        for date_key, sectors in all_flow.items():
            for s in sectors:
                code = s.get("sector_code", "")
                if code not in flow_by_sector:
                    flow_by_sector[code] = []
                flow_by_sector[code].append({"date": date_key, **s})
        all_codes = set(list(all_kline.keys()) + list(flow_by_sector.keys()))
        for code in all_codes:
            kline = all_kline.get(code, [])
            flow = flow_by_sector.get(code, [])
            if kline:
                flow_map = {f["date"]: f for f in flow}
                for k in kline:
                    f = flow_map.get(k["date"], {})
                    k.update({k2: v2 for k2, v2 in f.items() if k2 != "date" and v2})
                sector_history_cache[code] = kline
            elif flow:
                sector_history_cache[code] = flow
        for rows in sector_history_cache.values():
            rows.sort(key=lambda r: r.get("date", ""))
        logger.info(f"回测预加载历史: {len(sector_history_cache)}个板块, {hist_start}~{hist_end}, 2次查询")
        if use_memo and cache_key is not None and sector_history_cache:
            with _HISTORY_LOCK:
                _HISTORY_CACHE[cache_key] = (time.monotonic(), sector_history_cache)
                # 只保留最近若干个区间，避免长跑进程无限增长
                for stale_key in list(_HISTORY_CACHE)[:-_HISTORY_CACHE_MAX]:
                    _HISTORY_CACHE.pop(stale_key, None)
    except Exception as e:
        logger.warning(f"回测历史预加载失败: {e}")
    return sector_history_cache

