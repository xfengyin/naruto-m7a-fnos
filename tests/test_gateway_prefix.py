"""网关前缀与 socket 属组：短横线主前缀/不带前缀都必须可用，base_path 正确。

平台约定（2026-12-16 真机事故）：网关 `/app/` 对带点 appname 用**短横线**（tgpa 先例），
点号前缀不会被 trim_http_cgi 注册；架构裁定统一只认短横线、不保留点号兼容。
"""

from __future__ import annotations

import http.client
import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import gateway
from naruto_fnos.panel.server import (
    PanelContext,
    build_context,
    serve_in_thread,
    serve_unix_in_thread,
)

CSRF = {"Content-Type": "application/json", "X-Naruto-Request": "1"}
PREFIX = gateway.GATEWAY_PREFIX


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[tuple[PanelContext, int, Path, Any, Any]]:
    web = tmp_path / "dest" / "panel" / "web"
    web.mkdir(parents=True, exist_ok=True)
    (web / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    ctx = build_context(tmp_path / "data", tmp_path / "dest", version="0.1.3-test")
    tcp, _thread = serve_in_thread(ctx, host="127.0.0.1", port=0)
    unix, _unix_thread = serve_unix_in_thread(ctx)
    try:
        yield ctx, int(tcp.server_address[1]), gateway.socket_path(tmp_path / "dest"), tcp, unix
    finally:
        tcp.shutdown()
        tcp.server_close()
        unix.shutdown()
        unix.server_close()
        gateway.socket_path(tmp_path / "dest").unlink(missing_ok=True)


def get(port: int, path: str) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw) if raw else {}
    except ValueError:
        return response.status, raw


def post(
    port: int,
    path: str,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=json.dumps(body).encode(), headers={**CSRF, **(headers or {})})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw) if raw else {}
    except ValueError:
        return response.status, raw


def test_platform_prefix_convention() -> None:
    """代码常量必须是平台短横线形态；点号前缀不被网关注册（0.1.3 事故）。"""
    assert PREFIX == "/app/com-naruto-fnos", "平台只注册短横线前缀（tgpa/cn.scnet.client 实证）"
    assert gateway.APPNAME == "com.naruto.fnos", "appname 不变，只改网关路径形态"
    assert not hasattr(gateway, "LEGACY_GATEWAY_PREFIX"), "架构裁定：不保留点号兼容"


@pytest.mark.parametrize("suffix", ["/", "/index.html"])
def test_root_works_with_and_without_prefix(
    panel: tuple[PanelContext, int, Path, Any, Any], suffix: str
) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    assert get(port, "/" + suffix.lstrip("/"))[0] in (200, 401)
    assert get(port, PREFIX + suffix)[0] in (200, 401)


def test_exact_prefix_without_slash_redirects_301(
    panel: tuple[PanelContext, int, Path, Any, Any],
) -> None:
    """入口不带结尾斜杠必须 301 补斜杠（相对资源基准；0.1.3 Not Found 的另一半）。"""
    _ctx, port, _path, _tcp, _unix = panel
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", PREFIX)
    response = conn.getresponse()
    location = response.getheader("Location")
    body = response.read()
    conn.close()
    assert response.status == 301, "无尾斜杠入口必须 301"
    assert location == PREFIX + "/", "Location 必须是带尾斜杠的入口"
    assert body == b""


def test_exact_prefix_redirect_preserves_query(
    panel: tuple[PanelContext, int, Path, Any, Any],
) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", PREFIX + "?lang=zh")
    response = conn.getresponse()
    assert response.status == 301
    assert response.getheader("Location") == PREFIX + "/?lang=zh", "query 必须保留"
    conn.close()


def test_other_paths_not_redirected(
    panel: tuple[PanelContext, int, Path, Any, Any],
) -> None:
    """非精确入口不动：带尾斜杠、静态资源、API 均不 301。"""
    _ctx, port, _path, _tcp, _unix = panel
    for path in (PREFIX + "/", PREFIX + "/index.html", PREFIX + "/api/config", "/", "/api/status"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", path)
        response = conn.getresponse()
        status = response.status
        response.read()
        conn.close()
        assert status in (200, 401), f"{path} 不应被 301（实际 {status}）"


def test_assets_work_with_prefix(panel: tuple[PanelContext, int, Path, Any, Any]) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    status, _body = get(port, f"{PREFIX}/index.html")
    assert status == 200, "带前缀的静态资源必须能取到"


@pytest.mark.parametrize("path", ["/api/config", "/api/status"])
def test_api_works_with_and_without_prefix(
    panel: tuple[PanelContext, int, Path, Any, Any], path: str
) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    plain_status, plain = get(port, path)
    prefixed_status, prefixed = get(port, PREFIX + path)
    assert plain_status == 200
    assert prefixed_status == 200, "网关带前缀转发时必须 200"
    assert plain["version"] == prefixed["version"]


def test_config_reports_base_path(panel: tuple[PanelContext, int, Path, Any, Any]) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    _status, body = get(port, f"{PREFIX}/api/config")
    assert body["base_path"] == PREFIX, "前端按 base_path 拼接口，必须回填短横线前缀"
    _status, plain = get(port, "/api/config")
    assert plain["base_path"] == PREFIX, "TCP 直连也返回同一个 base_path（前缀同样可用）"


def test_dot_prefix_not_served(panel: tuple[PanelContext, int, Path, Any, Any]) -> None:
    """架构裁定：不保留点号兼容——点号前缀直连应 404，不留双前缀攻击面。"""
    _ctx, port, _path, _tcp, _unix = panel
    dot = "/app/com.naruto.fnos"
    assert dot != PREFIX
    for path in (dot, dot + "/", dot + "/api/config", dot + "/index.html"):
        status, _body = get(port, path)
        assert status == 404, f"点号前缀 {path} 应 404（{status}）"


def test_csrf_still_enforced_with_prefix(panel: tuple[PanelContext, int, Path, Any, Any]) -> None:
    _ctx, port, _path, _tcp, _unix = panel
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", f"{PREFIX}/api/auth/mode", body=b'{"mode": "off"}')
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 403
    assert body["error"]["code"] == "missing_request_header", "剥前缀不能顺手放宽 CSRF"


def test_prefixed_unix_request_is_not_local_direct(
    panel: tuple[PanelContext, int, Path, Any, Any],
) -> None:
    _ctx, _port, path, _tcp, _unix = panel
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect(str(path))
    request = (
        f"POST {PREFIX}/api/heartbeat HTTP/1.0\r\nHost: 127.0.0.1\r\n"
        "X-Naruto-Request: 1\r\nContent-Length: 0\r\n\r\n"
    )
    conn.sendall(request.encode())
    data = b""
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    conn.close()
    assert data.split()[1] == b"403", "经网关（unix）即使带前缀也不是本机直连"


def test_socket_group_is_www_data_or_0666_fallback(
    panel: tuple[PanelContext, int, Path, Any, Any],
) -> None:
    import grp
    import os

    _ctx, _port, path, _tcp, _unix = panel
    info = path.lstat()
    mode = info.st_mode & 0o777
    try:
        expected_gid = grp.getgrnam(gateway.SOCKET_GROUP).gr_gid
    except KeyError:
        expected_gid = None
    if expected_gid is not None and info.st_gid == expected_gid:
        assert mode == gateway.SOCKET_MODE == 0o660
    else:
        assert mode == gateway.FALLBACK_SOCKET_MODE, "改组失败时必须退回 0666"
    assert os.access(path, os.F_OK)
