"""Network helpers shared by the transfer backends and the web server."""

from __future__ import annotations

import ipaddress
import socket


def validate_ipv4(value: str, field_name: str = "IP") -> str:
    text = (value or "").strip()
    try:
        return str(ipaddress.IPv4Address(text))
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"{field_name} 格式不正确：{text or '(空)'}") from exc


def validate_port(value: int | str, field_name: str = "端口") -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须是数字") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{field_name} 必须在 1-65535 之间")
    return port


def get_lan_ip() -> str:
    """Return the IPv4 address of the interface used for the default route.

    Connecting a UDP socket does not send any packet; it only asks the OS which
    local interface would be used, avoiding VMware/VPN/loopback addresses when
    a real default route exists.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        candidate = sock.getsockname()[0]
        ipaddress.IPv4Address(candidate)
        if not candidate.startswith("127."):
            return candidate
    except OSError:
        pass
    finally:
        sock.close()

    try:
        candidate = socket.gethostbyname(socket.gethostname())
        if not candidate.startswith("127."):
            return candidate
    except OSError:
        pass
    return "127.0.0.1"


def describe_bind_error(exc: OSError, port: int) -> str:
    err_no = getattr(exc, "winerror", None) or exc.errno
    if err_no in (48, 98, 10048):
        return f"端口 {port} 已被其他程序占用，或上一次服务尚未完全释放，请更换端口或稍后重试"
    if err_no in (13, 10013):
        # Windows returns WSAEACCES when another process bound the port without
        # SO_REUSEADDR, as well as when a port range is reserved/filtered.
        return f"端口 {port} 被其他程序占用，或被防火墙/系统保留端口段拦截，请更换端口后重试"
    return f"无法绑定端口 {port}：{exc}"
