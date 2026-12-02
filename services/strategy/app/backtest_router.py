"""回测路由与异步任务调度，从 main.py 抽出。

通过 init_backtest_deps() 注入 main.py 的全局依赖（对象引用在 lifespan 中 connect），
保持函数体原文不变并避免循环 import。main.py 仍 re-export _merge_backtest_params /
_execute_backtest 供策略工坊 apply 使用。
"""
import asyncio
import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from fastapi import APIRouter, Header, HTTPException
from loguru import logger

from shared import user_scope

from .backtest_engine import _run_backtest_core
from .models import StrategyType, StrategyParams, BacktestRequest

redis_mgr = None
influx_query = None
user_configs = None
resolve_actor = None


def init_backtest_deps(*, redis_mgr_, influx_query_, user_configs_, resolve_actor_):
    """由 main.py 注入全局依赖，保持对象引用（lifespan 中才建立连接）"""
    global redis_mgr, influx_query, user_configs, resolve_actor
    redis_mgr = redis_mgr_
    influx_query = influx_query_
    user_configs = user_configs_
    resolve_actor = resolve_actor_


_BACKTEST_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="backtest-task")
_BACKTEST_TASK_TTL = 1800   # 任务状态保留 30 分钟，够前端轮询与刷新后查询
_BACKTEST_LOCK_TTL = 900    # 同参数任务锁，任务结束立即释放


def _merge_backtest_params(user_id: int, request: BacktestRequest) -> StrategyParams:
    """回测参数采用“当前策略配置 + 请求覆盖字段”合并：
    前端仅提交表单可见字段，未提交字段必须保留配置中的止损模式/评分门槛/冷却期等，
    否则会退化为 StrategyParams 模型默认值（fixed 止损、高买入门槛），与页面展示的配置严重不一致。
    """
    config = user_configs(user_id).get(request.strategy_type)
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


def create_backtest_router() -> APIRouter:
    router = APIRouter()

    @router.post("/backtest/async")
    async def submit_backtest(
        request: BacktestRequest,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """提交回测任务（异步执行，用 GET /backtest/task/{task_id} 轮询）

        相同参数在任务结束前重复提交会复用同一个 task_id，避免网络重发产生重复记录。
        """
        actor = resolve_actor(authorization, x_internal_token)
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

    @router.get("/backtest/task/{task_id}")
    def get_backtest_task(
        task_id: str,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """查询回测任务状态（账号隔离，他人 task_id 不可见）"""
        actor = resolve_actor(authorization, x_internal_token)
        raw = redis_mgr.get(f"{user_scope(actor.user_id)}:backtest_task:{task_id}")
        if not raw:
            raise HTTPException(status_code=404, detail="回测任务不存在或已过期")
        return {"code": 200, "data": json.loads(raw)}

    @router.post("/backtest")
    async def run_backtest(
        request: BacktestRequest,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """运行策略回测 - 基于真实历史数据逐日回放（结果仅归当前账号）

        同步接口，供 scheduler / mcp-agent / ai-decision 等内部服务调用；
        浏览器侧走 /backtest/async + 轮询，避免长连接被手机网络切换中断。
        """
        actor = resolve_actor(authorization, x_internal_token)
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

    @router.get("/backtest/history")
    def get_backtest_history(
        strategy_type: StrategyType = None,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """获取当前账号的回测历史记录"""
        actor = resolve_actor(authorization, x_internal_token)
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

    @router.get("/backtest/{bt_id}")
    def get_backtest_detail(
        bt_id: str,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """获取当前账号的回测详情（他人 bt_id 不可见）"""
        actor = resolve_actor(authorization, x_internal_token)
        raw = redis_mgr.get(f"{user_scope(actor.user_id)}:backtest:{bt_id}")
        if raw:
            return {"code": 200, "data": json.loads(raw)}
        raise HTTPException(status_code=404, detail="回测记录不存在")

    return router
