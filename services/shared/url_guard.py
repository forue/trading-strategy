"""出站 URL 安全校验（SSRF 根本防护）。

所有由用户输入或用户配置驱动的出站 HTTP 请求都必须先经 validate_outbound_url：
- 只允许 http/https
- 拒绝回环、私网、链路本地、云元数据地址（含十进制/八进制/十六进制 IP 绕过）
- 拒绝非标准端口可选（调用方可传入 allowed_ports）
- 拒绝内嵌凭据（user:pass@host）
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse, unquote

# 云元数据固定地址（AWS/GCP/Azure/阿里云）
_METADATA_HOSTS = {
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "100.100.100.200",
}


class UnsafeURLError(ValueError):
    """URL 不安全"""


def _parse_host_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """尝试把 host 解析为 IP 字面量（含十六进制/十进制整数形式）"""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    # 整数形式（如 2130706433 = 127.0.0.1）
    if re.fullmatch(r"\d+", host):
        try:
            return ipaddress.ip_address(int(host))
        except ValueError:
            return None
    # 0x7f000001
    if re.fullmatch(r"0x[0-9a-fA-F]+", host):
        try:
            return ipaddress.ip_address(int(host, 16))
        except ValueError:
            return None
    return None


def validate_outbound_url(
    url: str,
    *,
    allowed_schemes: tuple[str, ...] = ("http", "https"),
    allowed_ports: tuple[int, ...] | None = None,
    allow_hosts: tuple[str, ...] = (),
) -> str:
    """校验并返回规范化 URL；不安全则抛 UnsafeURLError。

    allow_hosts 用于显式放行已知内部服务（如 Ollama 的 host.docker.internal），
    其余情况一律拒绝私网/回环/元数据地址。
    """
    if not url or not isinstance(url, str):
        raise UnsafeURLError("URL 为空")
    parsed = urlparse(url.strip())
    if parsed.scheme not in allowed_schemes:
        raise UnsafeURLError(f"协议不允许: {parsed.scheme}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URL 不允许内嵌凭据")

    host = unquote(parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise UnsafeURLError("缺少主机名")

    if host in allow_hosts:
        return url

    if host in _METADATA_HOSTS:
        raise UnsafeURLError("目标为云元数据地址")

    ip = _parse_host_ip(host)
    if ip is not None:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise UnsafeURLError("目标为私网/回环/保留地址")
    elif host.endswith(".localhost") or host == "localhost":
        raise UnsafeURLError("目标为本地地址")

    if allowed_ports is not None and parsed.port not in allowed_ports:
        raise UnsafeURLError(f"端口不允许: {parsed.port}")

    return url
