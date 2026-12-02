"""
共享库 - 提供统一的基础设施连接和工具函数

使用方法:
    from shared import rabbitmq, redis_client, ApiResponse
"""

from .rabbitmq import RabbitMQManager
from .redis_client import RedisManager
from .response import ApiResponse, success_response, error_response
from .auth import (
    ADMIN_USER_ID,
    AuthError,
    CurrentUser,
    SystemActor,
    decode_token,
    get_current_user,
    resolve_actor,
    set_jwt_secret,
    try_get_current_user,
    user_scope,
    verify_internal_token,
)
from .akshare_gate import akshare_lock, akshare_sync_lock, run_akshare
from .errors import install_exception_handlers
from .url_guard import UnsafeURLError, validate_outbound_url

def __getattr__(name):
    """惰性导入 signal_store：它依赖 psycopg2，不是所有服务都需要。

    避免 scheduler / mcp-agent 等无 psycopg2 的服务因导入共享库而启动失败。
    """
    if name == "signal_store":
        import importlib
        signal_store = importlib.import_module(".signal_store", __name__)
        globals()["signal_store"] = signal_store
        return signal_store
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "akshare_lock",
    "akshare_sync_lock",
    "run_akshare",
    "install_exception_handlers",
    "UnsafeURLError",
    "validate_outbound_url",
    "RabbitMQManager",
    "RedisManager",
    "ApiResponse",
    "success_response",
    "error_response",
    "ADMIN_USER_ID",
    "AuthError",
    "CurrentUser",
    "SystemActor",
    "decode_token",
    "get_current_user",
    "resolve_actor",
    "set_jwt_secret",
    "try_get_current_user",
    "user_scope",
    "verify_internal_token",
    "signal_store",
]
