"""回测核心引擎（阶段4从 main.py 整体搬移，函数体零改动）。

内部 9 个内嵌函数与 20+ 闭包状态保持原有结构，确保计算语义完全一致。
后续可在此基础上逐函数细拆为 state/execution/risk/metrics 模块。
"""
import numpy as np
from loguru import logger

from .models import SignalDirection, TradeSignal
from .scoring import scoring_model
from .backtest_utils import (
    _safe_num, _calc_trade_cost, _resolve_daily_prices,
    _summarize_nav_curve, _empty_backtest_result, _load_sector_history_cache,
    TRADING_DAYS_PER_YEAR,
)

def _run_backtest_core(daily_data, sorted_dates, strategy_type, params, initial_capital, return_full=False, sh_index_returns=None, history_cache=None, initial_bench_capital=None, on_progress=None):
    """回测核心逻辑（统一入口）

    成交模型（T+1 统一）：
        T 日收盘生成信号 → T+1 开盘按开盘价成交。
        - T+1 开盘买入的份额：当日按 open→close 计收益（用市值记账自动实现）
        - T+1 开盘卖出的份额：当日只计 prev_close→open 的隔夜跳空
        - T+1 未交易的持仓：按 prev_close→close 计全天收益
        所有风险事件（止损 / 紧急退出 / 熊市清仓 / 均线止盈）同样次日开盘执行，
        杜绝"用当日收盘数据按当日收盘价成交"的未来函数。

    记账方式：
        逐仓份额记账 positions = {code: {"shares", "avg_cost"}}，
        组合权益 = 现金 + Σ 份额 × 收盘价，权重随价格自然漂移；
        现金按日无风险利率计息，空仓日收益 = 无风险利率日收益。

    Args:
        sh_index_returns: 上证指数每日涨跌幅 {date_str: return_decimal}，为 None 时使用板块等权平均
        history_cache: 预加载的板块历史缓存 {sector_code: [rows...]}（按日期升序），
                      寻优时由外层构建一次并复用，避免每次试验重复查询InfluxDB

    Returns:
        dict: 回测结果，含 nav_curve（逐日净值）、position_changes（仓位调整明细）、daily_signals 等
    """
    if not sorted_dates or initial_capital <= 0:
        return _empty_backtest_result(strategy_type, initial_capital, return_full)

    # ============ 账户状态 ============
    cash = float(initial_capital)                # 现金账本（含利息，不允许为负）
    positions = {}                                # {sector_code: {"shares": float, "avg_cost": float}}
    last_close = {}                               # {sector_code: 最近一次收盘价}
    equity = float(initial_capital)               # 组合权益 = 现金 + 持仓市值

    daily_nav = []
    position_hold_counter = 0
    stop_loss_triggered = False
    stop_loss_cooldown = 0
    rebalance_cooldown = 0
    pending_rebalance = None   # 待执行调仓：{new_positions, signals_by_code, signal_day_chg, signal_date}
    pending_orders = []        # 待执行风险单：[{code, shares(None=全清), action, reason}]
    nav_curve = []
    daily_returns = []
    daily_signals_out = []
    position_changes = []      # 仓位调整明细
    total_commission = 0.0
    total_stamp_tax = 0.0
    total_slippage_cost = 0.0
    traded_amount_total = 0.0  # 累计成交额（买卖双边）
    trade_count_actual = 0
    trade_pnls = []            # 每笔平仓的已实现盈亏（含交易成本）
    # 动态市场状态追踪
    regime_history = []        # 最近市场状态 ["BULL"/"NEUTRAL"/"BEAR"]
    empty_days = 0             # 连续空仓天数
    bear_empty = False         # 处于市场BEAR引发的空仓（回补需恢复门控确认）
    # 多重止损追踪
    peak_capital = equity              # 权益峰值
    trailing_peak = equity             # 移动止损用的近期高点
    max_dd_from_initial = 0.0          # 从初始资金的最大回撤比例
    cumulative_benchmark_return = 0.0  # 累计基准收益率（用于相对止损）
    nav_history = []                   # 净值历史（用于均线止损/止盈）
    reference_capital = equity         # 止损重置后的参考资金（用于相对止损，避免清仓后旧亏损拖累）
    portfolio_snapshots = []           # 收盘持仓快照
    day_entered = {}                   # {sector_code: date} 各板块建仓日期（用于最少持有天数）
    take_profit_level = 0              # 当前止盈阶梯级别
    take_profit_base_shares = {}       # {sector_code: shares} 止盈开始时的原始份额

    rf_daily = (1 + _safe_num(params.risk_free_rate)) ** (1 / TRADING_DAYS_PER_YEAR) - 1
    # 基准净值起点：默认等于初始资金；样本外回测需显式传入训练集末的基准净值，
    # 否则拼接后基准曲线会在切分点跳变（策略净值连续但基准不连续）
    bench_nav = float(initial_bench_capital if initial_bench_capital is not None else initial_capital)
    raw_sectors = []
    px = {}                                       # 当日行情 {code: {open/close/chg/prev_close}}
    equity_open = float(initial_capital)          # 当日开盘前权益（按最近收盘价估值）
    day_position_detail = {}                      # 当日收盘持仓明细

    # ============ 内部工具函数（闭包共享当日行情与账户） ============

    def _open_price(code):
        v = px.get(code)
        if v and v["open"] > 0:
            return v["open"]
        return last_close.get(code, 0.0)

    def _position_value(code):
        """按开盘价估值持仓市值（调仓时点使用）"""
        pos = positions.get(code)
        if not pos:
            return 0.0
        return pos["shares"] * (_open_price(code) or last_close.get(code, 0.0) or pos["avg_cost"])

    def _sector_name(code):
        info = next((s for s in raw_sectors if s.get("sector_code") == code), None)
        if info:
            return info.get("sector_name", "") or code
        return sector_meta.get(code, {}).get("sector_name", "") or code

    def _mark_equity(price_key: str) -> float:
        """按指定价格口径（prev_close / open / close）计算组合权益"""
        total = cash
        for code, pos in positions.items():
            p = 0.0
            v = px.get(code)
            if v:
                p = v.get(price_key, 0.0)
            if p <= 0:
                p = last_close.get(code, 0.0)
            if p <= 0:
                p = pos["avg_cost"]
            total += pos["shares"] * p
        return total

    def _record_position_change(date, sector_code, sector_name, action, amount, cost, reason="", remaining_value=0.0):
        """记录仓位调整明细"""
        weight = (remaining_value / equity_open) if equity_open > 0 else 0.0
        position_changes.append({
            "date": date,
            "sector_code": sector_code,
            "sector_name": sector_name,
            "action": action,  # ADD / REDUCE / CLEAR / HOLD / STOP_LOSS / EMERGENCY_EXIT / BEAR_EXIT / TAKE_PROFIT
            "amount": round(amount, 2),
            "cost": round(cost, 2),
            "remaining_weight": round(weight, 4),
            "remaining_amount": round(remaining_value, 2),
            "reason": reason,
        })

    def _sell(sector_code, shares, action, reason="", sector_name=""):
        """按当日开盘价卖出指定份额，返回成交金额"""
        nonlocal cash, total_commission, total_stamp_tax, total_slippage_cost
        nonlocal trade_count_actual, traded_amount_total
        pos = positions.get(sector_code)
        if not pos or shares <= 0:
            return 0.0
        shares = min(shares, pos["shares"])
        price = _open_price(sector_code) or pos["avg_cost"]
        gross = shares * price
        cost_info = _calc_trade_cost(gross, params.commission_rate, params.stamp_tax_rate, params.slippage_rate, is_sell=True)
        fee = cost_info["total"]
        cash += gross - fee
        total_commission += cost_info["commission"]
        total_stamp_tax += cost_info["stamp_tax"]
        total_slippage_cost += cost_info["slippage"]
        trade_count_actual += 1
        traded_amount_total += gross
        trade_pnls.append((price - pos["avg_cost"]) * shares - fee)

        pos["shares"] -= shares
        remaining_shares = pos["shares"]
        remaining_value = 0.0
        if remaining_shares <= 1e-9:
            positions.pop(sector_code, None)
            day_entered.pop(sector_code, None)
            take_profit_base_shares.pop(sector_code, None)
            remaining_shares = 0.0
        else:
            remaining_value = remaining_shares * price
        _record_position_change(date, sector_code, sector_name or _sector_name(sector_code),
                                action, gross, fee, reason, remaining_value)
        return gross

    def _buy(sector_code, target_amount, action, reason="", sector_name=""):
        """按当日开盘价买入，金额受可用现金约束，返回实际成交金额"""
        nonlocal cash, total_commission, total_stamp_tax, total_slippage_cost
        nonlocal trade_count_actual, traded_amount_total
        price = _open_price(sector_code) or last_close.get(sector_code, 0.0)
        if price <= 0 or target_amount <= 0:
            return 0.0
        # 现金约束：买入金额 + 交易成本不得超过可用现金（佣金有5元下限，需迭代收敛）
        amount = min(target_amount, max(cash, 0.0))
        for _ in range(6):
            cost_info = _calc_trade_cost(amount, params.commission_rate, params.stamp_tax_rate, params.slippage_rate, is_sell=False)
            if amount + cost_info["total"] <= cash + 1e-9:
                break
            amount = max(0.0, amount - (amount + cost_info["total"] - cash))
        if amount <= 1e-6:
            return 0.0
        cost_info = _calc_trade_cost(amount, params.commission_rate, params.stamp_tax_rate, params.slippage_rate, is_sell=False)
        fee = cost_info["total"]
        cash -= amount + fee
        total_commission += cost_info["commission"]
        total_slippage_cost += cost_info["slippage"]
        trade_count_actual += 1
        traded_amount_total += amount

        add_shares = amount / price
        pos = positions.get(sector_code)
        if pos is None:
            pos = {"shares": 0.0, "avg_cost": price}
            positions[sector_code] = pos
        new_shares = pos["shares"] + add_shares
        pos["avg_cost"] = (pos["avg_cost"] * pos["shares"] + amount) / new_shares if new_shares > 0 else price
        pos["shares"] = new_shares

        _record_position_change(date, sector_code, sector_name or _sector_name(sector_code),
                                action, amount, fee, reason, new_shares * price)
        return amount

    def _reset_tracking(base_equity=None):
        """清仓后重置峰值追踪，避免新仓被旧峰值拖累立即再次触发止损"""
        nonlocal peak_capital, trailing_peak, max_dd_from_initial, cumulative_benchmark_return, reference_capital
        base = base_equity if base_equity and base_equity > 0 else equity
        peak_capital = base
        trailing_peak = base
        max_dd_from_initial = 0.0
        cumulative_benchmark_return = 0.0
        reference_capital = base
        nav_history.clear()

    def _record_portfolio_snapshot(date):
        """收盘后记录持仓快照（各板块权重、市值、当日涨跌、贡献）"""
        if not positions:
            return
        portfolio = []
        for code, pos in positions.items():
            price = (px.get(code) or {}).get("close", 0.0) or last_close.get(code, 0.0) or pos["avg_cost"]
            value = pos["shares"] * price
            weight = value / equity if equity > 0 else 0.0
            day_change = (px.get(code) or {}).get("chg", 0.0)
            portfolio.append({
                "sector_code": code,
                "sector_name": sector_meta.get(code, {}).get("sector_name", "") or code,
                "weight": round(weight, 4),
                "amount": round(value, 2),
                "day_change_pct": round(day_change * 100, 2),
                "contribution_pct": round(weight * day_change * 100, 4),
            })
        portfolio.sort(key=lambda x: x["weight"], reverse=True)
        portfolio_snapshots.append({
            "date": date,
            "portfolio": portfolio,
            "cash": round(cash, 2),
            "total_value": round(equity, 2),
        })

    # ============ 数据准备 ============
    if history_cache is None:
        sector_history_cache = _load_sector_history_cache(sorted_dates)
    else:
        sector_history_cache = history_cache
    hist_dates = {code: [r.get("date", "") for r in rows] for code, rows in sector_history_cache.items()}

    # 预构建板块元信息（名称/ETF），供每日持仓明细展示
    sector_meta: dict[str, dict] = {}
    for day_sectors in daily_data.values():
        for s in day_sectors:
            code = s.get("sector_code")
            if not code:
                continue
            m = sector_meta.get(code)
            if m is None:
                m = {"sector_name": s.get("sector_name", ""), "etf_code": s.get("etf_code"), "etf_name": s.get("etf_name")}
                sector_meta[code] = m
            elif not m.get("etf_code") and s.get("etf_code"):
                m["etf_code"] = s.get("etf_code")
                m["etf_name"] = s.get("etf_name")

    from bisect import bisect_right

    for i, date in enumerate(sorted_dates):
        raw_sectors = daily_data.get(date, [])
        px = _resolve_daily_prices(raw_sectors, last_close) if raw_sectors else {}
        traded_today = False
        day_position_detail = {}

        # 开盘前权益（按最近收盘价估值），作为当日收益与仓位的基准
        equity_open = _mark_equity("prev_close")

        # ========== 开盘：执行 T 日挂起、T+1 开盘价成交的订单 ==========
        if pending_orders:
            full_exit = False
            for order in pending_orders:
                code = order["code"]
                pos = positions.get(code)
                if not pos:
                    continue
                sell_shares = pos["shares"] if order["shares"] is None else min(order["shares"], pos["shares"])
                if sell_shares <= 0:
                    continue
                _sell(code, sell_shares, order["action"], order["reason"])
                traded_today = True
                if order["shares"] is None:
                    full_exit = True
            if full_exit:
                _reset_tracking(_mark_equity("open"))
                pending_rebalance = None
                take_profit_level = 0
                take_profit_base_shares.clear()
                day_entered.clear()
                position_hold_counter = 0
                if not positions:
                    logger.info(f"[{date}] 风险事件清仓完成，重置追踪基准 equity={equity_open:.0f}")
            elif not positions:
                take_profit_level = 0
                take_profit_base_shares.clear()
                position_hold_counter = 0
            pending_orders = []

        elif pending_rebalance is not None:
            pr = pending_rebalance
            signals_by_code = pr["signals_by_code"]
            signal_day_chg = pr.get("signal_day_chg", {})
            min_keep = params.min_score_keep if params.min_score_keep else 2.5
            max_total = params.max_position if params.max_position else 1.0

            old_codes = set(positions.keys())
            target_value = {c: equity_open * w for c, w in pr["new_positions"].items() if w > 0}
            new_total = sum(target_value.values())

            # 1) 继续持有判断：只使用信号日(T日)已经公开的评分与涨跌，避免未来函数
            kept_value = {}
            kept_info = {}
            for code in list(positions.keys()):
                if code in target_value:
                    continue
                sig = signals_by_code.get(code, {})
                score = _safe_num(sig.get("score", 0))
                day_chg = _safe_num(signal_day_chg.get(code, 0))
                if score >= min_keep and day_chg > 0:
                    kept_value[code] = _position_value(code)
                    kept_info[code] = (score, day_chg)

            kept_budget = max(0.0, equity_open * max_total - new_total)
            kept_sum = sum(kept_value.values())
            for code, val in kept_value.items():
                score, day_chg = kept_info[code]
                allow = val * (kept_budget / kept_sum) if kept_sum > kept_budget > 0 or (kept_sum > 0 and kept_budget <= 0) else val
                if allow < val - 1e-6:
                    price = _open_price(code)
                    if price > 0:
                        _sell(code, (val - allow) / price, "HOLD",
                              f"继续持有(缩仓): 评分{score:.2f}>=阈值{min_keep:.2f}, 缩至{max_total:.0%}仓位以内")
                        traded_today = True
                else:
                    _record_position_change(date, code, _sector_name(code), "HOLD", 0, 0,
                                            f"继续持有: 评分{score:.2f}>=阈值{min_keep:.2f}, 信号日涨{day_chg:.2%}",
                                            remaining_value=_position_value(code))
                day_entered[code] = i

            # 2) 清仓：旧有新无且未继续持有（按开盘价全卖，当日仅计隔夜跳空）
            for code in list(old_codes):
                if code in target_value or code in kept_value:
                    continue
                pos = positions.get(code)
                if not pos:
                    continue
                sig_reason = signals_by_code.get(code, {}).get("reason", "")
                _sell(code, pos["shares"], "CLEAR",
                      f"调仓清仓 {sig_reason}" if sig_reason else f"调仓清仓(T+1 {pr['signal_date']}→{date})")
                traded_today = True
                day_entered.pop(code, None)

            # 3) 共有标的调整到目标金额 + 新建仓（先卖后买，买入受现金约束）
            buy_orders = []
            for code, target in target_value.items():
                cur = _position_value(code)
                old_w = cur / equity_open if equity_open > 0 else 0.0
                new_w = target / equity_open if equity_open > 0 else 0.0
                diff = target - cur
                if diff < -1e-6:
                    price = _open_price(code)
                    if price > 0:
                        _sell(code, -diff / price, "REDUCE", f"减仓 {old_w:.2%} → {new_w:.2%} (T+1)")
                        traded_today = True
                elif diff > 1e-6:
                    buy_orders.append((code, diff, old_w, new_w, code in old_codes))

            for code, amount, old_w, new_w, is_add in buy_orders:
                reason = f"加仓 {old_w:.2%} → {new_w:.2%} (T+1)" if is_add else f"新建仓 权重{new_w:.2%} (T+1)"
                if _buy(code, amount, "ADD", reason) > 0:
                    traded_today = True
                    day_entered[code] = i

            # 4) 调仓后设置锁定期，避免频繁换手
            if positions:
                base_hold = params.hold_days
                total_sectors = len(raw_sectors)
                up_count = sum(1 for s in raw_sectors if _safe_num(s.get("index_change_pct", 0)) > 0)
                up_ratio = up_count / max(total_sectors, 1)
                avg_change_val = sum(_safe_num(s.get("index_change_pct", 0)) for s in raw_sectors) / max(total_sectors, 1)
                bull_thr = params.market_bull_threshold if params.market_bull_threshold is not None else 0.5
                bear_thr = params.market_bear_threshold if params.market_bear_threshold is not None else 0.4
                if up_ratio >= bull_thr and avg_change_val > 0:
                    market_regime_open = "BULL"
                elif up_ratio < bear_thr and avg_change_val < 0:
                    market_regime_open = "BEAR"
                else:
                    market_regime_open = "NEUTRAL"
                if market_regime_open == "BULL":
                    dynamic_hold = max(base_hold - 1, 1)
                elif market_regime_open == "BEAR":
                    dynamic_hold = base_hold + 1
                else:
                    dynamic_hold = base_hold
                position_hold_counter = dynamic_hold
                stop_loss_triggered = False
                rebalance_cooldown = params.cooldown_days if params.cooldown_days else 2
                empty_days = 0

            pending_rebalance = None

        # ========== 收盘：市值重估 + 现金计息 ==========
        for code, v in px.items():
            last_close[code] = v["close"]
        if rf_daily:
            cash += cash * rf_daily
        equity = _mark_equity("close")
        strategy_daily_return = (equity - equity_open) / equity_open if equity_open > 0 else 0.0

        daily_nav.append(equity)
        daily_returns.append(strategy_daily_return)

        if sh_index_returns and date in sh_index_returns:
            benchmark_return = _safe_num(sh_index_returns[date])
        elif raw_sectors:
            all_changes = [_safe_num(s.get("index_change_pct", 0)) / 100.0 for s in raw_sectors]
            benchmark_return = float(np.mean(all_changes)) if all_changes else 0.0
        else:
            benchmark_return = 0.0
        bench_nav *= (1 + benchmark_return)

        if equity > peak_capital:
            peak_capital = equity
        if equity > trailing_peak:
            trailing_peak = equity
        dd_from_initial = (reference_capital - equity) / reference_capital if reference_capital > 0 else 0.0
        if dd_from_initial > max_dd_from_initial:
            max_dd_from_initial = dd_from_initial
        cumulative_benchmark_return = (1 + cumulative_benchmark_return) * (1 + benchmark_return) - 1
        nav_history.append(equity)
        if len(nav_history) > 120:
            nav_history = nav_history[-120:]

        # ========== 多重止损检查（触发后次日开盘执行） ==========
        stop_loss_reason = None
        # 所有持仓都已持有一天以上才允许止损（新建仓当天不触发）
        min_hold_met = all(
            day_entered.get(code, -999) < i
            for code in positions
        ) if positions else False

        if positions and min_hold_met:
            logger.debug(f"[{date}] 止损检查: equity={equity:.0f} peak={peak_capital:.0f} trailing={trailing_peak:.0f} "
                         f"ref={reference_capital:.0f} dd_peak={(peak_capital - equity) / peak_capital if peak_capital > 0 else 0:.2%} "
                         f"rel_under={cumulative_benchmark_return - (equity - reference_capital) / reference_capital if reference_capital > 0 else 0:.2%}")

        if params.stop_loss_mode == "trend_break":
            # 趋势破位止损：仅在组合净值有效跌破长周期均线时清仓（宽松化止损，避免牛市低点踏空）
            if positions and min_hold_met and not stop_loss_triggered:
                win = min(len(nav_history), params.trend_ma_days)
                if win >= 20:
                    tma = sum(nav_history[-win:]) / win
                    if tma > 0 and (tma - equity) / tma >= params.ma_stop_loss:
                        stop_loss_reason = (
                            f"趋势破位止损: 当前{equity / 1e4:.2f}万跌破{params.trend_ma_days}日均线{tma / 1e4:.2f}万, "
                            f"偏离{(tma - equity) / tma:.2%} >= 阈值{params.ma_stop_loss:.0%}"
                        )
        else:
            # 2a: 固定回撤止损（从峰值回撤超阈值）
            if params.stop_loss and not stop_loss_triggered and peak_capital > 0 and positions and min_hold_met:
                drawdown_from_peak = (peak_capital - equity) / peak_capital
                if drawdown_from_peak >= params.stop_loss:
                    stop_loss_reason = (
                        f"固定回撤止损: 组合从峰值{peak_capital / 1e4:.2f}万回落至{equity / 1e4:.2f}万, "
                        f"回撤{drawdown_from_peak:.2%} >= 阈值{params.stop_loss:.0%}"
                    )

            # 2b: 移动止损 — 从近期高点回撤超阈值
            if not stop_loss_reason and params.trailing_stop_loss and not stop_loss_triggered and trailing_peak > 0 and positions and min_hold_met:
                trailing_dd = (trailing_peak - equity) / trailing_peak
                if trailing_dd >= params.trailing_stop_loss:
                    stop_loss_reason = (
                        f"移动止损: 近期高点{trailing_peak / 1e4:.2f}万回落至{equity / 1e4:.2f}万, "
                        f"回撤{trailing_dd:.2%} >= 阈值{params.trailing_stop_loss:.0%}"
                    )

            # 2c: 最大回撤止损 — 从参考资金累计亏损超阈值
            if not stop_loss_reason and params.max_drawdown_stop and not stop_loss_triggered and positions and min_hold_met:
                if max_dd_from_initial >= params.max_drawdown_stop:
                    stop_loss_reason = (
                        f"最大回撤止损: 从参考资金{reference_capital / 1e4:.2f}万累计亏损{max_dd_from_initial:.2%} "
                        f">= 阈值{params.max_drawdown_stop:.0%}, 当前{equity / 1e4:.2f}万"
                    )

            # 2d: 基准相对止损 — 落后大盘超阈值
            if not stop_loss_reason and params.benchmark_stop_loss and not stop_loss_triggered and positions and min_hold_met:
                relative_underperform = cumulative_benchmark_return - (equity - reference_capital) / reference_capital if reference_capital > 0 else 0
                if relative_underperform >= params.benchmark_stop_loss:
                    my_return = (equity - reference_capital) / reference_capital if reference_capital > 0 else 0
                    stop_loss_reason = (
                        f"基准相对止损: 策略收益{my_return:.2%}, 大盘收益{cumulative_benchmark_return:.2%}, "
                        f"落后{relative_underperform:.2%} >= 阈值{params.benchmark_stop_loss:.0%}"
                    )

            # 2e: 均线止损 — 净值跌破N日均线超阈值
            if not stop_loss_reason and params.ma_stop_loss and params.ma_stop_days and not stop_loss_triggered and positions and min_hold_met:
                window = min(len(nav_history), params.ma_stop_days)
                if window >= 10:
                    ma_val = sum(nav_history[-window:]) / window
                    if ma_val > 0 and (ma_val - equity) / ma_val >= params.ma_stop_loss:
                        stop_loss_reason = (
                            f"均线止损: 当前{equity / 1e4:.2f}万 < {window}日均线{ma_val / 1e4:.2f}万, "
                            f"偏离{(ma_val - equity) / ma_val:.2%} >= 阈值{params.ma_stop_loss:.0%}"
                        )

        if stop_loss_reason and positions:
            pending_orders = [{"code": c, "shares": None, "action": "STOP_LOSS", "reason": stop_loss_reason} for c in positions]
            pending_rebalance = None
            stop_loss_triggered = True
            stop_loss_cooldown = max(params.cooldown_days if params.cooldown_days else 2, 2)
            position_hold_counter = 0
            take_profit_level = 0
            take_profit_base_shares.clear()
            logger.warning(f"[{date}] 止损触发，次日开盘执行: {stop_loss_reason}")

        # 2f: 阶梯式均线止盈（可选） — NAV回落至均线上方阈值内时分批减仓
        if params.ma_take_profit_thresholds and params.ma_take_profit_ratios and not stop_loss_triggered and not stop_loss_reason and positions and min_hold_met and not params.trend_confirm:
            tp_window = min(len(nav_history), params.ma_take_profit_days) if params.ma_take_profit_days else 0
            if tp_window >= 10:
                tp_ma_val = sum(nav_history[-tp_window:]) / tp_window
                if tp_ma_val > 0 and equity > tp_ma_val:
                    deviation = (equity - tp_ma_val) / tp_ma_val
                    thresholds = params.ma_take_profit_thresholds
                    ratios = params.ma_take_profit_ratios
                    if take_profit_level == 0:
                        take_profit_base_shares = {c: p["shares"] for c, p in positions.items()}
                    if take_profit_level < len(thresholds) and deviation <= thresholds[take_profit_level]:
                        ratio = ratios[take_profit_level]
                        level_label = take_profit_level + 1
                        total_levels = len(thresholds)
                        orders = []
                        for code, pos in positions.items():
                            base_shares = take_profit_base_shares.get(code, 0.0)
                            if base_shares <= 0 or pos["shares"] <= 0:
                                continue
                            reduce_shares = min(base_shares * ratio, pos["shares"])
                            if reduce_shares <= 1e-9:
                                continue
                            orders.append({
                                "code": code,
                                "shares": reduce_shares,
                                "action": "TAKE_PROFIT",
                                "reason": (f"均线止盈{level_label}/{total_levels}: 偏离均线{deviation:.2%}<=阈值{thresholds[take_profit_level]:.0%}, "
                                           f"减仓{ratio:.0%}(基数{base_shares:.0f}份)"),
                            })
                        if orders:
                            pending_orders = orders
                            pending_rebalance = None
                            take_profit_level += 1
                            logger.info(f"[{date}] 均线止盈{level_label}/{total_levels}触发，次日开盘执行 {len(orders)}笔")

        # Step 3: 紧急退出检查（固定止损模式：单日跌幅超5%，次日开盘清仓）
        if positions and position_hold_counter > 0:
            if params.stop_loss_mode == "trend_break":
                # 趋势止损模式：持仓锁定期每日倒计时（不加紧急退出，避免与趋势止损重复触发）
                position_hold_counter -= 1
            else:
                emergency_exit = False
                trigger_sector = ""
                trigger_drop = 0.0
                for sector_code in positions:
                    info = next((s for s in raw_sectors if s.get("sector_code") == sector_code), None)
                    if info:
                        change = _safe_num(info.get("index_change_pct", 0))
                        if change <= -5.0:
                            emergency_exit = True
                            trigger_sector = info.get("sector_name", sector_code)
                            trigger_drop = change
                            break
                if emergency_exit:
                    reason = f"紧急退出: {trigger_sector}单日跌幅{trigger_drop:.2f}%>5%, 全部清仓"
                    pending_orders = [{"code": c, "shares": None, "action": "EMERGENCY_EXIT", "reason": reason} for c in positions]
                    pending_rebalance = None
                    take_profit_level = 0
                    take_profit_base_shares.clear()
                    position_hold_counter = 0
                    logger.warning(f"[{date}] {reason}，次日开盘执行")
                else:
                    position_hold_counter -= 1

        # Step 4: 更新止损冷静期
        if stop_loss_cooldown > 0:
            stop_loss_cooldown -= 1
            if stop_loss_cooldown <= 0:
                stop_loss_triggered = False

        # Step 5: 更新调仓冷却期
        if rebalance_cooldown > 0:
            rebalance_cooldown -= 1

        # Step 6: 收盘后计算市场状态 + 生成信号（T+1 开盘执行）
        day_signals = []
        market_regime = "NEUTRAL"
        _can_trade = (not stop_loss_triggered and not pending_orders
                      and (position_hold_counter <= 0 or take_profit_level > 0)
                      and stop_loss_cooldown <= 0 and rebalance_cooldown <= 0)
        if _can_trade:
            # 注入截至当日的板块历史（用局部副本，避免并发寻优时写入共享 daily_data）
            signal_sector_data = [dict(s) for s in raw_sectors]
            for s in signal_sector_data:
                code = s.get("sector_code")
                hd = hist_dates.get(code)
                if hd:
                    s["_history"] = sector_history_cache[code][:bisect_right(hd, date)]
            # 当前持仓权重（市值口径，随价格漂移）
            current_weights = {
                c: (p["shares"] * (last_close.get(c, 0) or p["avg_cost"])) / equity if equity > 0 else 0.0
                for c, p in positions.items()
            }
            quick_signals = scoring_model.calculate_daily_signals(
                sector_data=signal_sector_data,
                strategy_type=strategy_type,
                params=params,
                signal_date=date,
                current_positions=current_weights,
            )

            total_sectors = len(raw_sectors)
            up_count = sum(1 for s in raw_sectors if _safe_num(s.get("index_change_pct", 0)) > 0)
            up_ratio = up_count / max(total_sectors, 1)
            avg_change = sum(_safe_num(s.get("index_change_pct", 0)) for s in raw_sectors) / max(total_sectors, 1)

            bull_thr = params.market_bull_threshold if params.market_bull_threshold is not None else 0.5
            bear_thr = params.market_bear_threshold if params.market_bear_threshold is not None else 0.4

            if up_ratio >= bull_thr and avg_change > 0:
                market_regime = "BULL"
            elif up_ratio < bear_thr and avg_change < 0:
                market_regime = "BEAR"
            else:
                market_regime = "NEUTRAL"

            regime_history.append(market_regime)
            if len(regime_history) > 5:
                regime_history.pop(0)

            confirm_days = params.favorable_confirm_days if params.favorable_confirm_days is not None else 2
            confirmed_bear = len(regime_history) >= confirm_days and all(
                r == "BEAR" for r in regime_history[-confirm_days:]
            )
            confirmed_recover = (
                (len(regime_history) >= confirm_days and all(r != "BEAR" for r in regime_history[-confirm_days:]))
                or market_regime == "BULL"
            )

            max_empty = params.max_empty_days if params.max_empty_days is not None else 10
            force_entry = empty_days >= max_empty and market_regime != "BEAR"

            if confirmed_bear and not force_entry and params.allow_empty:
                if positions:
                    pending_orders = [{"code": c, "shares": None, "action": "BEAR_EXIT",
                                       "reason": f"市场BEAR空仓 上涨占比{up_ratio:.0%}"} for c in positions]
                    pending_rebalance = None
                    take_profit_level = 0
                    take_profit_base_shares.clear()
                    day_signals.append({"sector_code": "ALL", "sector_name": "全部", "direction": "SELL", "score": 0, "reason": f"市场BEAR空仓, 上涨占比{up_ratio:.0%}"})
                empty_days += 1
                bear_empty = True
            else:
                signals = quick_signals

                # ---- BEAR空仓回补门控：清仓后需连续N日非BEAR才允许重新建仓，
                #      避免弱反弹第一天即追高、在下跌中继被二次套牢（bear_reentry_days=0 维持原行为）
                reentry_days = getattr(params, "bear_reentry_days", 0) or 0
                if bear_empty and not force_entry and reentry_days > 0:
                    non_bear_days = 0
                    for _r in reversed(regime_history):
                        if _r == "BEAR":
                            break
                        non_bear_days += 1
                    if non_bear_days < reentry_days:
                        signals = []
                        day_signals.append({
                            "sector_code": "ALL", "sector_name": "全部", "direction": "SELL",
                            "score": 0,
                            "reason": f"BEAR空仓等待恢复确认: 当日{market_regime}, 连续非BEAR{non_bear_days}/{reentry_days}日",
                        })

                if force_entry and signals:
                    scaled = []
                    for sig in signals:
                        if sig.direction == SignalDirection.BUY:
                            scaled.append(TradeSignal(
                                signal_date=sig.signal_date, strategy_type=sig.strategy_type,
                                sector_code=sig.sector_code, sector_name=sig.sector_name,
                                direction=sig.direction, position_ratio=round(sig.position_ratio * 0.5, 4),
                                score=sig.score, reason=f"{sig.reason} [超时试探50%]",
                                rank=sig.rank, total_sectors=sig.total_sectors,
                            ))
                        else:
                            scaled.append(sig)
                    signals = scaled

                new_positions = {}
                buy_signals = [s for s in signals if s.direction.value == "BUY"]
                if buy_signals:
                    new_positions = {sig.sector_code: sig.position_ratio for sig in buy_signals}
                if new_positions:
                    bear_empty = False  # 成功生成新建仓信号，解除BEAR空仓状态

                signals_by_code = {}
                for sig in signals:
                    signals_by_code[sig.sector_code] = {"sector_name": sig.sector_name, "score": sig.score, "reason": sig.reason}

                for sig in signals:
                    day_signals.append({
                        "sector_code": sig.sector_code,
                        "sector_name": sig.sector_name,
                        "direction": sig.direction.value,
                        "score": round(sig.score, 2),
                        "reason": sig.reason,
                    })

                # T+1: 记录待执行调仓，次日开盘执行；同时保存信号日涨跌用于"继续持有"判断
                sell_codes = [s.sector_code for s in signals if s.direction.value == "SELL"]
                same_codes = set(new_positions.keys()) == set(positions.keys()) if new_positions and positions else False
                same_ratios = same_codes and all(
                    abs(new_positions.get(k, 0) - current_weights.get(k, 0)) < 0.01
                    for k in new_positions
                ) if same_codes else False
                if same_ratios and not sell_codes:
                    pass
                elif new_positions or sell_codes:
                    pending_rebalance = {
                        "new_positions": new_positions,
                        "signals_by_code": signals_by_code,
                        "signal_day_chg": {s.get("sector_code"): _safe_num(s.get("index_change_pct", 0)) / 100.0 for s in raw_sectors},
                        "signal_date": date,
                    }
                else:
                    if not positions:
                        empty_days += 1
                    else:
                        empty_days = 0

        # ========== 日终：记录持仓明细、快照与净值 ==========
        for code, pos in positions.items():
            price = (px.get(code) or {}).get("close", 0.0) or last_close.get(code, 0.0) or pos["avg_cost"]
            value = pos["shares"] * price
            _meta = sector_meta.get(code, {})
            day_position_detail[code] = {
                "weight": round(value / equity, 4) if equity > 0 else 0.0,
                "amount": round(value, 2),
                "sector_name": _meta.get("sector_name", "") or code,
                "etf_code": _meta.get("etf_code"),
                "etf_name": _meta.get("etf_name"),
            }

        daily_signals_out.append({
            "date": date,
            "signals": day_signals,
            # 当日状态：区分「空仓 / 持有不动 / 调仓」。
            # 无操作日 signals 为空，若前端不显示状态会误以为「信号不再生成」。
            "status": "EMPTY" if not positions else ("REBALANCE" if day_signals else "HOLD"),
            "strategy_return": round(strategy_daily_return * 100, 4),
            "benchmark_return": round(benchmark_return * 100, 4),
            "positions": day_position_detail,
            "total_position_value": round(sum(d["amount"] for d in day_position_detail.values()), 2),
            "cash": round(cash, 2),
            "total_asset": round(equity, 2),
        })

        if traded_today:
            _record_portfolio_snapshot(date)

        nav_curve.append({
            "date": date,
            "nav": round(equity, 2),
            "benchmark": round(float(bench_nav), 2),
            "stop_loss": stop_loss_triggered,
        })

        # 逐日回放是回测最耗时的环节，按每 5 个交易日汇报一次进度
        if on_progress is not None and (i % 5 == 0 or i == len(sorted_dates) - 1):
            on_progress(i + 1, len(sorted_dates))

    # ============ 计算回测指标 ============
    if initial_capital <= 0:
        return _empty_backtest_result(strategy_type, initial_capital, return_full)

    total_return = (equity / initial_capital) - 1
    trading_years = max(len(sorted_dates) / TRADING_DAYS_PER_YEAR, 0.01)
    annual_return = (1 + total_return) ** (1 / trading_years) - 1 if total_return > -1 else -1.0

    max_drawdown = 0.0
    if daily_nav:
        nav_array = np.array(daily_nav)
        peak = np.maximum.accumulate(nav_array)
        drawdown = (nav_array - peak) / np.where(peak > 0, peak, 1)
        max_drawdown = abs(float(drawdown.min())) if len(drawdown) > 0 else 0

    # 夏普：以无风险利率为基准计算超额收益（空仓日收益≈无风险利率，不会被零收益稀释波动）
    sharpe = 0.0
    daily_win_rate = 0.0
    max_consecutive_wins = 0
    max_consecutive_losses = 0
    if daily_returns:
        daily_arr = np.array(daily_returns)
        excess = daily_arr - rf_daily
        std = float(np.std(excess))
        # 波动低于 1e-6 视为无风险暴露（如全程空仓仅赚无风险利息），夏普不具备意义
        if std > 1e-6:
            sharpe = float((np.mean(excess) * TRADING_DAYS_PER_YEAR) / (std * np.sqrt(TRADING_DAYS_PER_YEAR)))
        daily_win_rate = float(np.mean(daily_arr > 0))
        cur_wins = cur_losses = 0
        for r in daily_arr:
            if r > 0:
                cur_wins += 1
                cur_losses = 0
            elif r < 0:
                cur_losses += 1
                cur_wins = 0
            else:
                cur_wins = cur_losses = 0
            max_consecutive_wins = max(max_consecutive_wins, cur_wins)
            max_consecutive_losses = max(max_consecutive_losses, cur_losses)

    # 交易级胜率与盈亏比（按每笔平仓的已实现盈亏，含交易成本）
    closed_trades = len(trade_pnls)
    win_rate = (sum(1 for p in trade_pnls if p > 0) / closed_trades) if closed_trades else 0.0
    gross_profit = sum(p for p in trade_pnls if p > 0)
    gross_loss = abs(sum(p for p in trade_pnls if p < 0))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (round(gross_profit, 2) if gross_profit > 0 else 0.0)

    # 年化双边换手率 = 累计成交额 / 平均资产规模 / 年数
    avg_equity = float(np.mean(daily_nav)) if daily_nav else initial_capital
    turnover_rate = round(traded_amount_total / avg_equity / trading_years, 4) if avg_equity > 0 else 0.0

    empty_days_count = sum(1 for d in daily_signals_out if not d.get("positions"))
    empty_days_pct = round(empty_days_count / max(len(daily_signals_out), 1), 4)

    # 统计买入/卖出信号数量
    buy_count = 0
    sell_count = 0
    for day in daily_signals_out:
        for sig in day.get("signals", []):
            if sig.get("direction") == "BUY":
                buy_count += 1
            elif sig.get("direction") == "SELL":
                sell_count += 1

    result = {
        "strategy_type": strategy_type.value,
        "start_date": sorted_dates[0] if sorted_dates else "",
        "end_date": sorted_dates[-1] if sorted_dates else "",
        "initial_capital": initial_capital,
        "final_capital": round(equity, 2),
        "total_return": round(float(total_return), 4),
        "annual_return": round(float(annual_return), 4),
        "max_drawdown": round(float(max_drawdown), 4),
        "sharpe_ratio": round(float(sharpe), 2),
        "win_rate": round(float(win_rate), 4),
        "daily_win_rate": round(float(daily_win_rate), 4),
        "trading_days": len(sorted_dates),
        "trade_count": max(1, trade_count_actual) if trade_count_actual > 0 else max(1, len(sorted_dates) // max(params.hold_days, 1)),
        "buy_count": buy_count,
        "sell_count": sell_count,
        "closed_trades": closed_trades,
        "total_commission": round(total_commission, 2),
        "total_stamp_tax": round(total_stamp_tax, 2),
        "total_slippage_cost": round(total_slippage_cost, 2),
        "total_trade_cost": round(total_commission + total_stamp_tax + total_slippage_cost, 2),
        "total_traded_amount": round(traded_amount_total, 2),
        "trade_count_actual": trade_count_actual,
        "turnover_rate": turnover_rate,
        "empty_days_pct": empty_days_pct,
        "profit_factor": profit_factor,
        "max_consecutive_wins": max_consecutive_wins,
        "max_consecutive_losses": max_consecutive_losses,
        "risk_free_rate": round(float(_safe_num(params.risk_free_rate)), 4),
        "params": {
            "top_n": params.top_n,
            "max_position": params.max_position,
            "hold_days": params.hold_days,
            "stop_loss": params.stop_loss,
            "capital_pct": params.capital_pct,
            "min_score_threshold": params.min_score_threshold,
            "score_gap_threshold": params.score_gap_threshold,
            "cooldown_days": params.cooldown_days,
            "cross_section_alpha": params.cross_section_alpha,
            "use_relative_score_gap": params.use_relative_score_gap,
            "relative_score_gap_ratio": params.relative_score_gap_ratio,
            "use_inverse_vol_weights": params.use_inverse_vol_weights,
            "risk_free_rate": params.risk_free_rate,
        },
    }

    if return_full:
        result["nav_curve"] = nav_curve
        result["daily_signals"] = daily_signals_out
        result["position_changes"] = position_changes
        result["portfolio_snapshots"] = portfolio_snapshots

    return result

