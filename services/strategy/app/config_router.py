"""策略配置路由（阶段1从 main.py 抽出）。

通过工厂注入 main.py 的配置私有状态与解析函数，避免循环 import。
路径 /configs* 保持不变，函数体为原文精确搬移。
"""
from fastapi import APIRouter, Header, HTTPException

from .models import StrategyConfig


def create_config_router(*, resolve_actor, user_configs, configs_lock,
                         default_templates, save_configs):
    router = APIRouter()
    _resolve_actor = resolve_actor
    _user_configs = user_configs
    _CONFIGS_LOCK = configs_lock
    DEFAULT_CONFIG_TEMPLATES = default_templates
    _save_configs_to_redis = save_configs

    @router.get("/configs")
    def get_configs(
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """获取当前账号的策略配置"""
        actor = _resolve_actor(authorization, x_internal_token)
        configs = []
        for cfg in _user_configs(actor.user_id).values():
            c = cfg.model_dump()
            c["params"] = cfg.params.model_dump()
            configs.append(c)
        return {"code": 200, "data": configs}


    @router.put("/configs/{config_id}")
    def update_config(
        config_id: int,
        config: StrategyConfig,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """更新当前账号的策略配置

        注意: 前端仅提交部分参数（如 top_n/hold_days/stop_loss 等），
        未提交的参数必须保留原值，否则会退化为 StrategyParams 的默认值，
        导致调仓阈值/止损模式/仓位比例等关键参数被意外重置。
        """
        actor = _resolve_actor(authorization, x_internal_token)
        # M9：修改与持久化在锁内原子完成，避免并发改不同策略时整键覆盖
        with _CONFIGS_LOCK:
            configs = _user_configs(actor.user_id)
            for st, cfg in configs.items():
                if cfg.id == config_id:
                    if config.model_fields_set:
                        if "name" in config.model_fields_set and config.name:
                            cfg.name = config.name
                        if "is_active" in config.model_fields_set:
                            cfg.is_active = config.is_active
                    if config.params is not None:
                        incoming = config.params.model_dump(exclude_unset=True)
                        if incoming:
                            cfg.params = cfg.params.model_copy(update=incoming)
                    _save_configs_to_redis(actor.user_id, configs)
                    return {"code": 200, "message": "配置更新成功", "data": cfg.model_dump()}
        raise HTTPException(status_code=404, detail="配置不存在")


    @router.post("/configs/{config_id}/reset")
    def reset_config(
        config_id: int,
        authorization: str | None = Header(None, alias="Authorization"),
        x_internal_token: str | None = Header(None, alias="X-Internal-Token"),
    ):
        """将指定策略恢复为出厂默认值（仅影响当前账号）"""
        actor = _resolve_actor(authorization, x_internal_token)
        with _CONFIGS_LOCK:
            configs = _user_configs(actor.user_id)
            for st, tmpl in DEFAULT_CONFIG_TEMPLATES.items():
                if tmpl.id == config_id:
                    cfg = configs[st]
                    cfg.name = tmpl.name
                    cfg.is_active = tmpl.is_active
                    cfg.params = tmpl.params.model_copy(deep=True)
                    _save_configs_to_redis(actor.user_id, configs)
                    data = cfg.model_dump()
                    data["params"] = cfg.params.model_dump()
                    return {"code": 200, "message": "配置已恢复默认", "data": data}
        raise HTTPException(status_code=404, detail="配置不存在")



    return router
