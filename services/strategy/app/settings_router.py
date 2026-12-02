"""系统设置与个人偏好路由，从 main.py 抽出。

历史设置迁移独立导出为 migrate_legacy_user_settings(redis_mgr)，供 lifespan 调用；
端点通过 create_settings_router() 工厂注入依赖，避免循环 import。
函数体为原文精确搬移。
"""
import json

from fastapi import APIRouter, Header, HTTPException
from loguru import logger
from shared import ADMIN_USER_ID, user_scope

from .defaults import (
    SETTINGS_DEFAULTS, USER_SETTINGS_KEYS, SYSTEM_SETTINGS_KEYS, ALLOWED_SETTINGS_KEYS,
)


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


def _read_setting(redis_mgr, redis_key: str):
    raw = redis_mgr.get(redis_key)
    return None if raw is None else _parse_setting(raw)


def migrate_legacy_user_settings(redis_mgr) -> None:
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


def create_settings_router(*, redis_mgr, require_user, logger=logger) -> APIRouter:
    router = APIRouter()

    @router.get("/settings")
    def get_system_settings(authorization: str | None = Header(None, alias="Authorization")):
        """获取设置：个人偏好取自当前用户，系统级参数全局共享"""
        user = require_user(authorization)
        try:
            settings_map = dict(SETTINGS_DEFAULTS)
            for key in SYSTEM_SETTINGS_KEYS:
                value = _read_setting(redis_mgr, f"settings:{key}")
                if value is not None:
                    settings_map[key] = value
            for key in USER_SETTINGS_KEYS:
                value = _read_setting(redis_mgr, _user_settings_key(user.user_id, key))
                if value is not None:
                    settings_map[key] = value
            return {"code": 200, "data": settings_map}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"获取设置失败: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.put("/settings")
    def update_system_settings(settings_body: dict, authorization: str | None = Header(None, alias="Authorization")):
        """更新设置：个人偏好写入当前用户，系统级参数仅管理员可改"""
        user = require_user(authorization)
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

    return router
