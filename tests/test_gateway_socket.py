"""网关 unix socket：路径/权限/清理、双路服务、且**一律判为非本机直连**。"""

from __future__ import annotations

import json
import socket
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import config, gateway
from naruto_fnos.panel import admin
from naruto_fnos.panel.server import (
    PanelContext,
    UnixPanelServer,
    build_context,
    build_unix_server,
    serve_in_thread,
    serve_unix_in_thread,
)

CSRF = "X-Naruto-Request: 1"
Fixture = tuple[PanelContext, Path, Any, UnixPanelServer]


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[Fixture]:
    ctx = build_context(tmp_path / "data", tmp_path / "dest", version="0.1.2-test")
    tcp, _thread = serve_in_thread(ctx, host="127.0.0.1", port=0)
    unix, _unix_thread = serve_unix_in_thread(ctx)
    path = gateway.socket_path(tmp_path / "dest")
    try:
        yield ctx, path, tcp, unix
    finally:
        tcp.shutdown()
        tcp.server_close()
        unix.shutdown()
        unix.server_close()
        path.unlink(missing_ok=True)


def request_over_unix(
    path: Path,
    method: str,
    target: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    """通过 unix socket 发一条原始 HTTP/1.0 请求。"""
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect(str(path))
    payload = json.dumps(body).encode() if body is not None else b""
    lines = [
        f"{method} {target} HTTP/1.0",
        "Host: 127.0.0.1",
        CSRF,
        f"Content-Length: {len(payload)}",
    ]
    for key, value in (headers or {}).items():
        lines.append(f"{key}: {value}")
    conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + payload)
    data = b""
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    conn.close()
    head, _, raw_body = data.partition(b"\r\n\r\n")
    status = int(head.split()[1])
    try:
        return status, json.loads(raw_body) if raw_body else {}
    except ValueError:
        return status, raw_body


def request_over_tcp(port: int, method: str, target: str) -> tuple[int, Any]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, target, headers={"X-Naruto-Request": "1"})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw) if raw else {}
    except ValueError:
        return response.status, raw


def test_socket_created_with_gateway_path_and_mode(panel: Fixture) -> None:
    ctx, path, _tcp, _unix = panel
    assert path == ctx.app_dest / gateway.GATEWAY_SOCKET_NAME
    info = path.lstat()
    assert stat.S_ISSOCK(info.st_mode), "必须是 unix socket 文件"
    # CI 上没有 www-data 组时会自动退回 0666（有日志），两种形态都合法
    assert info.st_mode & 0o777 in (gateway.SOCKET_MODE, gateway.FALLBACK_SOCKET_MODE)


def test_both_tcp_and_unix_serve_same_interface(panel: Fixture) -> None:
    _ctx, path, tcp, _unix = panel
    port = int(tcp.server_address[1])
    assert request_over_tcp(port, "GET", "/api/status")[0] == 200
    assert request_over_unix(path, "GET", "/api/status")[0] == 200
    # 两条路径拿到的是同一份版本信息
    _s1, tcp_body = request_over_tcp(port, "GET", "/api/config")
    _s2, unix_body = request_over_unix(path, "GET", "/api/config")
    assert tcp_body["version"] == unix_body["version"]


def test_unix_transport_is_never_local_direct(panel: Fixture) -> None:
    """网关转发进来的请求不得享受「本机直连」待遇（心跳接口只对直连开放）。"""
    _ctx, path, _tcp, _unix = panel
    status, _body = request_over_unix(path, "POST", "/api/heartbeat")
    assert status == 403, "unix 传输必须判为非本机直连"


def test_local_only_mode_requires_auth_over_unix(panel: Fixture) -> None:
    ctx, path, _tcp, _unix = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_LOCAL_ONLY)

    status, _body = request_over_unix(path, "GET", "/api/config")
    assert status == 401, "local_only 只放行回环直连，网关 socket 不算"

    status, body = request_over_tcp(int(_tcp.server_address[1]), "GET", "/api/config")
    assert status == 200, "同一时刻 TCP 回环直连仍免密"


def test_tighten_action_over_unix_requires_confirm_code(panel: Fixture) -> None:
    """改认证模式这类「加严类」动作，经网关进来必须带确认码，不能借入口绕过。"""
    ctx, path, _tcp, _unix = panel
    status, body = request_over_unix(
        path, "POST", "/api/auth/mode", {"Content-Type": "application/json"}, {"mode": "always"}
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_REQUIRED

    code = admin.confirm_path(ctx.data_dir).read_text(encoding="utf-8").strip()
    status, _body = request_over_unix(
        path,
        "POST",
        "/api/auth/mode",
        {"Content-Type": "application/json", "X-Naruto-Confirm": code},
        {"mode": "always"},
    )
    assert status == 200, "带正确确认码时经网关也可提级"
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_ALWAYS


def test_stale_socket_is_replaced(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    path = gateway.socket_path(dest)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()  # 留下一个没人监听的 socket 文件
    assert path.exists()

    ctx = build_context(tmp_path / "data", dest, version="test")
    server = build_unix_server(ctx, dest)
    try:
        assert path.lstat().st_mode & 0o777 in (
            gateway.SOCKET_MODE,
            gateway.FALLBACK_SOCKET_MODE,
        )
    finally:
        server.server_close()
        path.unlink(missing_ok=True)


def test_non_socket_path_is_refused(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    path = gateway.socket_path(dest)
    path.write_text("not a socket", encoding="utf-8")
    ctx = build_context(tmp_path / "data", dest, version="test")
    with pytest.raises(gateway.GatewayPathError):
        build_unix_server(ctx, dest)
    assert path.read_text(encoding="utf-8") == "not a socket", "不得误删非 socket 文件"


def test_packaged_ui_config_matches_gateway_constants() -> None:
    """配置里声明的 socket 名/前缀必须与代码常量一致（防「配置写了、代码没建」）。"""
    ui_config = Path(__file__).resolve().parents[1] / "packaging" / "fpk" / "ui" / "config"
    raw = json.loads(ui_config.read_text(encoding="utf-8"))
    entry = raw[".url"]["com.naruto.fnos.Application"]
    assert entry["gatewaySocket"] == gateway.GATEWAY_SOCKET_NAME
    assert entry["gatewayPrefix"] == gateway.GATEWAY_PREFIX
    assert entry["url"] == gateway.GATEWAY_PREFIX + "/", "url 带尾斜杠（仿 tgpa，入口直接可用）"
