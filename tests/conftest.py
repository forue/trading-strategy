"""pytest 全局配置。

`services/*/app/main.py` 以 `from shared import ...` 导入共享库，需要把
`services/` 目录加入 `sys.path`；同时以 `services.<svc>.app` 形式导入服务模块
需要仓库根目录在 `sys.path` 中。

此前这些路径依赖各测试文件自行插入，导致单独运行某个文件时会因找不到
`shared` 而导入失败（隐性顺序依赖）。在此统一注入，保证任一测试文件均可独立运行。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SERVICES = os.path.join(_ROOT, "services")

for _path in (_SERVICES, _ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import pytest


@pytest.fixture(autouse=True)
def _test_identity(request, monkeypatch):
    """测试环境默认以系统身份运行业务用例。

    生产代码已改为 fail-closed（无凭证一律 401），历史用例直接用 TestClient
    匿名调用业务接口。这里仅在测试进程把统一解析函数替换为系统身份，
    让业务用例继续专注业务逻辑；认证/越权行为由专门的安全测试覆盖
    （test_security_hardening.py 不应用此补丁）。
    """
    if "security_hardening" in request.module.__name__:
        return
    import shared
    from shared.auth import SystemActor

    def _fake_resolve(authorization, internal_token, configured_token):
        return SystemActor()

    monkeypatch.setattr(shared, "resolve_actor", _fake_resolve)
    # 各服务 main.py 在导入时已 from shared import resolve_actor，需一并替换
    for _mod_name in (
        "services.strategy.app.main",
        "services.signal-notification.app.main",
    ):
        _mod = sys.modules.get(_mod_name)
        if _mod is not None and hasattr(_mod, "resolve_actor"):
            monkeypatch.setattr(_mod, "resolve_actor", _fake_resolve)
        # 业务测试常用固定历史日期验证计算逻辑；生产的历史重算守卫由专门安全测试覆盖
        if _mod is not None and hasattr(_mod, "_reject_historical_calculate"):
            monkeypatch.setattr(_mod, "_reject_historical_calculate", lambda signal_date: None)
