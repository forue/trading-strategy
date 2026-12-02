"""策略寻优与叠加回测路由（阶段4从 main.py 整体搬移）。

共享的 _optimization_* / _overlay_* 进度状态随本模块一起搬迁，保持单一所有权。
_resolve_actor / _user_configs 由工厂注入（main.py 私有函数），避免循环 import。
路径 /data/replay/strategy-optimize/* 与 /strategy-overlay/* 不变。
"""
import asyncio
import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException, Header
from loguru import logger

from .models import StrategyType, StrategyParams
from .influx_query import influx_query
from .backtest_engine import _run_backtest_core
from .backtest_utils import (
    _load_sector_history_cache, _summarize_nav_curve,
)


def create_optimize_router(*, resolve_actor, user_configs) -> APIRouter:
    _resolve_actor = resolve_actor
    _user_configs = user_configs
    router = APIRouter()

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


    @router.get("/data/replay/strategy-optimize/history")
    def get_optimize_history():
        """获取历史寻优记录（最新在前，按完成时间倒序）"""
        return {"code": 200, "data": list(_optimization_history)}


    @router.get("/data/replay/strategy-optimize/history/{opt_id}")
    def get_optimize_history_detail(opt_id: str):
        """获取某次历史寻优的完整结果，供点击历史记录查看详情"""
        result = _optimization_archive.get(opt_id)
        if not result:
            raise HTTPException(status_code=404, detail="该寻优记录已过期或不存在")
        return {"code": 200, "data": result}


    @router.get("/data/replay/optimize-progress")
    def get_optimize_progress():
        """获取当前寻优进度"""
        return {"code": 200, "data": dict(_optimization_progress)}


    @router.get("/data/replay/strategy-optimize/result")
    def get_optimize_result():
        """获取最近一次完成的寻优结果"""
        global _optimization_result
        if _optimization_progress["active"]:
            return {"code": 200, "data": {"status": "running", "result": None}}
        return {"code": 200, "data": {"status": "done", "result": _optimization_result}}


    @router.post("/data/replay/strategy-optimize")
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


    @router.get("/data/replay/strategy-overlay/progress")
    def get_overlay_progress():
        """叠加回测进度（后台任务模式）"""
        return {"code": 200, "data": dict(_overlay_progress)}


    @router.get("/data/replay/strategy-overlay/result")
    def get_overlay_result():
        """最近一次完成的叠加回测完整结果"""
        if _overlay_progress["active"]:
            return {"code": 200, "data": {"status": "running", "result": None, "error": None}}
        if _overlay_progress.get("error"):
            return {"code": 200, "data": {"status": "failed", "result": None, "error": _overlay_progress["error"]}}
        return {"code": 200, "data": {"status": "done", "result": _overlay_result, "error": None}}


    @router.post("/data/replay/strategy-overlay")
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



    return router
