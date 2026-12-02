"""本轮安全加固的回归测试（fail-closed / SSRF / 历史重算守卫 / 密钥掩码）。"""
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "services"))
sys.path.insert(0, str(_ROOT))

from shared import AuthError, resolve_actor, validate_outbound_url, UnsafeURLError
from shared.auth import verify_internal_token


class TestAuthFailClosed:
    """认证 fail-closed（S1/S2）"""

    def test_no_credentials_raises(self):
        with pytest.raises(AuthError):
            resolve_actor(None, None, "some-token")

    def test_empty_configured_token_never_authorizes(self):
        # 缺配令牌时即使用空令牌也不放行（杜绝匿名管理员）
        assert verify_internal_token(None, "") is False
        assert verify_internal_token("", "") is False
        with pytest.raises(AuthError):
            resolve_actor(None, "", "")

    def test_wrong_internal_token_rejected(self):
        with pytest.raises(AuthError):
            resolve_actor(None, "wrong", "right")

    def test_correct_internal_token_grants_system(self):
        actor = resolve_actor(None, "right", "right")
        assert actor.user_id == 1
        assert actor.role == "ADMIN"


class TestSSRF:
    """出站 URL 校验（S4）"""

    @pytest.mark.parametrize("url", [
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/admin",
        "http://localhost/",
        "http://192.168.1.1/",
        "http://2130706433/",          # 127.0.0.1 整数形式
        "http://0x7f000001/",          # 十六进制形式
        "file:///etc/passwd",
        "http://user:pass@example.com/",
    ])
    def test_unsafe_urls_rejected(self, url):
        with pytest.raises(UnsafeURLError):
            validate_outbound_url(url)

    def test_public_url_allowed(self):
        assert validate_outbound_url("https://oapi.dingtalk.com/robot/send") == \
               "https://oapi.dingtalk.com/robot/send"


class TestHistoricalCalculateGuard:
    """禁止用生产计算回填历史（H6）"""

    def test_rejects_non_today(self, monkeypatch):
        from services.strategy.app import main as strategy_main
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d")
        # 通过直接调用守卫函数验证（模块级函数未被 patch 时）
        assert strategy_main._reject_historical_calculate(today) is None
        with pytest.raises(Exception):
            strategy_main._reject_historical_calculate("2020-01-01")
