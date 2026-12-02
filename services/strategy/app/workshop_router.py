"""策略工坊 CRUD 路由（阶段2抽离，apply 端点留守 main.py）。

apply 依赖回测/信号计算与快照加载，待这些依赖完全抽出后再迁移。
通过工厂注入 _require_user 解析函数，其余依赖 workshop 模块可直接 import。
路径 /workshop/* 保持不变，函数体为原文精确搬移。
"""
from fastapi import APIRouter, HTTPException, Header

from .config import settings
from . import workshop


def _workshop_strategy(user_id: int, strategy_id: int) -> dict:
    strategy = workshop.get_strategy(user_id, strategy_id)
    if not strategy:
        raise HTTPException(status_code=404, detail="策略不存在")
    return strategy


def create_workshop_router(*, require_user) -> APIRouter:
    router = APIRouter()
    _require_user = require_user

    @router.post("/workshop/strategies")
    async def workshop_create_strategy(
        payload: workshop.StrategyPayload,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        try:
            return {"code": 200, "data": workshop.create_strategy(user.user_id, payload)}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))


    @router.get("/workshop/strategies")
    async def workshop_list_strategies(
        scope: str = "mine",
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        if scope not in {"mine", "public"}:
            raise HTTPException(status_code=400, detail="scope 仅支持 mine/public")
        return {"code": 200, "data": workshop.list_strategies(user.user_id, scope)}


    @router.get("/workshop/strategies/{strategy_id}")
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


    @router.put("/workshop/strategies/{strategy_id}")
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


    @router.delete("/workshop/strategies/{strategy_id}")
    async def workshop_delete_strategy(
        strategy_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        if not workshop.delete_strategy(user.user_id, strategy_id):
            raise HTTPException(status_code=404, detail="策略不存在")
        return {"code": 200, "message": "策略已删除"}


    @router.get("/workshop/strategies/{strategy_id}/versions")
    async def workshop_versions(
        strategy_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        _workshop_strategy(user.user_id, strategy_id)
        return {"code": 200, "data": workshop.list_versions(user.user_id, strategy_id)}


    @router.post("/workshop/strategies/{strategy_id}/fork")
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


    @router.get("/workshop/runs")
    async def workshop_list_runs(
        strategy_id: int | None = None,
        limit: int = 50,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        return {"code": 200, "data": workshop.list_runs(user.user_id, strategy_id, min(limit, 100))}


    @router.get("/workshop/runs/{run_id}")
    async def workshop_get_run(
        run_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        run = workshop.get_run(user.user_id, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="运行记录不存在")
        return {"code": 200, "data": run}


    @router.post("/workshop/strategies/{strategy_id}/like")
    async def workshop_like_strategy(
        strategy_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        """点赞公开策略：同一账号只计一次（数据库唯一约束兜底）"""
        user = _require_user(authorization)
        if not workshop.get_strategy(user.user_id, strategy_id, public_only=True):
            raise HTTPException(status_code=404, detail="公开策略不存在")
        return {"code": 200, "data": workshop.like_strategy(user.user_id, strategy_id)}


    @router.delete("/workshop/strategies/{strategy_id}/like")
    async def workshop_unlike_strategy(
        strategy_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        if not workshop.get_strategy(user.user_id, strategy_id, public_only=True):
            raise HTTPException(status_code=404, detail="公开策略不存在")
        return {"code": 200, "data": workshop.unlike_strategy(user.user_id, strategy_id)}


    @router.get("/workshop/algorithms/builtin")
    async def workshop_builtin_algorithms(
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        """系统内置算法：一键插入触发条件，字段与后端白名单保持一致"""
        _require_user(authorization)
        return {"code": 200, "data": workshop.BUILTIN_ALGORITHMS}


    @router.get("/workshop/algorithms")
    async def workshop_list_algorithms(
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        return {"code": 200, "data": workshop.list_algorithms(user.user_id)}


    @router.post("/workshop/algorithms")
    async def workshop_create_algorithm(
        payload: workshop.AlgorithmPayload,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        try:
            return {"code": 200, "data": workshop.create_algorithm(user.user_id, payload)}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))


    @router.put("/workshop/algorithms/{algorithm_id}")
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


    @router.delete("/workshop/algorithms/{algorithm_id}")
    async def workshop_delete_algorithm(
        algorithm_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
    ):
        user = _require_user(authorization)
        if not workshop.delete_algorithm(user.user_id, algorithm_id):
            raise HTTPException(status_code=404, detail="算法不存在")
        return {"code": 200, "message": "算法已删除"}



    return router
