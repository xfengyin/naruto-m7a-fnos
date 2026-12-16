"""本机直连判定与 CSRF 护栏（架构 §8 口径）。

`is_local_direct` 只认「真的从本机直接打开」这一种情况：

- 传输层是 unix socket（FNOS 应用入口经网关转发）→ **一律算远端**；
- `::ffff:127.0.0.1` 归一成 `127.0.0.1`；
- 出现任何反代头（X-Forwarded-* / X-Real-IP / Forwarded / Via）→ 不信；
- `Host` 必须是回环名且端口等于当前运行端口；
- `Origin` 有值时必须也是回环且端口一致；
- 任何解析失败 → 当作远端（要求密码/确认码）。

CSRF：所有非 GET/HEAD 请求必须带 `X-Naruto-Request: 1`；带 `Origin` 且不是允许来源
一律拒绝；响应永不返回 `Access-Control-Allow-Origin`。
"""

from __future__ import annotations

from collections.abc import Mapping

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

PROXY_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-server",
    "x-real-ip",
    "forwarded",
    "via",
)

REQUEST_HEADER = "x-naruto-request"
CONFIRM_HEADER = "x-naruto-confirm"

E_MISSING_REQUEST_HEADER = "missing_request_header"
E_ORIGIN_REJECTED = "origin_rejected"


def normalize_ip(value: str) -> str:
    """归一化客户端地址：去掉方括号与端口，IPv4-mapped IPv6 转 IPv4。"""
    text = (value or "").strip()
    if not text:
        return ""
    if text.startswith("["):
        end = text.find("]")
        if end > 0:
            text = text[1:end]
    elif text.count(":") == 1:
        host, _, port = text.partition(":")
        if port.isdigit():
            text = host
    lowered = text.lower()
    if lowered.startswith("::ffff:"):
        lowered = lowered[len("::ffff:") :]
    return lowered


def parse_host_port(host_header: str | None) -> tuple[str, int | None] | None:
    """解析 Host/Origin 的 host 与 port；无法解析返回 None。"""
    if not host_header:
        return None
    text = host_header.strip()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0]
    if not text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return None
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":"):
            port = rest[1:]
            return (host.lower(), int(port)) if port.isdigit() else None
        return (host.lower(), None)
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        if not port.isdigit():
            return None
        return (host.lower(), int(port))
    if text.count(":") > 1:
        # 裸 IPv6（没有方括号）：不猜端口
        return (text.lower(), None)
    return (text.lower(), None)


def is_local_direct(
    *,
    client_ip: str,
    headers: Mapping[str, str],
    host_header: str | None,
    running_port: int | None,
    transport_is_unix: bool = False,
) -> bool:
    """判断这次请求是否真的是「本机直连」。任何不确定都返回 False。"""
    if transport_is_unix:
        return False
    lowered = {str(key).lower(): value for key, value in headers.items()}
    # 只判「头部是否存在」：`X-Forwarded-For:`（空值）同样是反代留下的痕迹，
    # 不能因为值为空就当成直连（测试工程师抓到过这条漏判）。
    if any(name in lowered for name in PROXY_HEADERS):
        return False
    if normalize_ip(client_ip) not in LOOPBACK_HOSTS:
        return False
    if running_port is None:
        return False

    host = parse_host_port(host_header)
    if host is None:
        return False
    host_name, host_port = host
    if host_name not in LOOPBACK_HOSTS or host_port != running_port:
        return False

    origin = lowered.get("origin")
    if origin:
        parsed = parse_host_port(origin)
        if parsed is None:
            return False
        origin_name, origin_port = parsed
        if origin_name not in LOOPBACK_HOSTS or origin_port != running_port:
            return False
    return True


def csrf_error(
    method: str,
    *,
    headers: Mapping[str, str],
    running_port: int | None,
) -> str | None:
    """非 GET/HEAD 请求的 CSRF 校验；返回错误码或 None（通过）。"""
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return None
    lowered = {str(key).lower(): value for key, value in headers.items()}
    if lowered.get(REQUEST_HEADER, "").strip() != "1":
        return E_MISSING_REQUEST_HEADER
    origin = lowered.get("origin")
    if origin:
        parsed = parse_host_port(origin)
        if parsed is None:
            return E_ORIGIN_REJECTED
        name, port = parsed
        if name not in LOOPBACK_HOSTS or port != running_port:
            return E_ORIGIN_REJECTED
    return None
