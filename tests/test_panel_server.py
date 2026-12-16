"""面板服务端测试：401 强认证、端口只读写、二维码 scan_pending、secret 0600。

全部通过真实 HTTP 请求打到一个临时端口上的服务实例，不依赖浏览器。
"""

from __future__ import annotations

import http.client
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import config, gateway
from naruto_fnos.panel.server import PanelContext, PanelServer, build_context, serve_in_thread


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[tuple[PanelContext, PanelServer]]:
    ctx = build_context(tmp_path / "data", tmp_path / "dest", version="0.1.0-test")
    server, _thread = serve_in_thread(ctx)
    try:
        yield ctx, server
    finally:
        server.shutdown()
        server.server_close()


def request(
    server: PanelServer,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    cookie: str | None = None,
) -> tuple[int, dict[str, Any] | Any, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", int(server.server_address[1]), timeout=5)
    headers = {"Content-Type": "application/json", "X-Naruto-Request": "1"}
    if cookie:
        headers["Cookie"] = cookie
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    conn.request(method, path, body=payload, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    reply_headers = {key.lower(): value for key, value in response.getheaders()}
    conn.close()
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = raw
    return response.status, parsed, reply_headers


def login(panel: tuple[PanelContext, PanelServer]) -> str:
    ctx, server = panel
    password = (ctx.data_dir / "initial_password.txt").read_text(encoding="utf-8").strip()
    status, _body, headers = request(server, "POST", "/api/auth/login", body={"password": password})
    assert status == 200
    cookie = headers["set-cookie"].split(";")[0]
    assert cookie.startswith("naruto_session=")
    return cookie


def test_initial_secrets_are_0600(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, _server = panel
    for name in ("initial_password.txt", "auth.json"):
        mode = (ctx.data_dir / name).stat().st_mode & 0o777
        assert mode == 0o600, f"{name} 必须是 0600"


def test_startup_hardens_preexisting_0700_secrets(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    secret = data / "initial_password.txt"
    secret.write_text("dummy\n", encoding="utf-8")
    os.chmod(secret, 0o700)
    auth = data / "auth.json"
    auth.write_text('{"salt": "00", "hash": "00", "initial_shown": true}\n', encoding="utf-8")
    os.chmod(auth, 0o700)

    build_context(data, tmp_path / "dest", version="0.1.0-test")

    assert secret.stat().st_mode & 0o777 == 0o600
    assert auth.stat().st_mode & 0o777 == 0o600
    assert secret.read_text(encoding="utf-8") == "dummy\n"


@pytest.mark.parametrize(
    "path",
    [
        "/api/status",
        "/api/config",
        "/api/session",
        "/api/tasks",
        "/api/qr",
        "/api/live",
        "/api/logs",
    ],
)
def test_api_requires_auth(panel: tuple[PanelContext, PanelServer], path: str) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    status, body, _headers = request(server, "GET", path)
    assert status == 401
    assert body["error"]["code"] == "unauthorized"


def test_wrong_password_is_rejected(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    status, body, headers = request(
        server, "POST", "/api/auth/login", body={"password": "wrong-pass"}
    )
    assert status == 401
    assert body["error"]["code"] == "invalid_credentials"
    assert "set-cookie" not in headers


def test_config_reports_port_contract(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    cookie = login(panel)
    status, body, _headers = request(server, "GET", "/api/config", cookie=cookie)

    assert status == 200
    panel_info = body["panel"]
    assert panel_info["port"] == config.DEFAULT_PORT
    assert panel_info["bind_host"] == "127.0.0.1"
    assert panel_info["port_editable"] is True
    assert panel_info["entry_mode"] == "socket"
    assert panel_info["min_port"] == config.MIN_PORT
    assert 8090 in panel_info["reserved_ports"]
    assert body["base_path"] == gateway.GATEWAY_PREFIX


def test_config_port_is_read_only_in_port_entry_mode(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    ctx, server = panel
    cookie = login(panel)
    config.ensure_entry_mode(ctx.data_dir, config.ENTRY_MODE_PORT)

    status, body, _headers = request(server, "GET", "/api/config", cookie=cookie)
    assert status == 200
    assert body["panel"]["port_editable"] is False
    assert body["panel"]["port_source"] == "appcenter"

    status, body, _headers = request(
        server, "PUT", "/api/config/panel", body={"port": 18767}, cookie=cookie
    )
    assert status == 403
    assert body["error"]["code"] == "port_read_only"


def test_put_port_rejects_reserved_and_in_use(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    cookie = login(panel)

    status, body, _headers = request(
        server, "PUT", "/api/config/panel", body={"port": 8080}, cookie=cookie
    )
    assert status == 400
    assert body["error"]["code"] == "port_reserved"

    status, body, _headers = request(
        server, "PUT", "/api/config/panel", body={"port": 70000}, cookie=cookie
    )
    assert status == 400
    assert body["error"]["code"] == "port_out_of_range"

    # 正在监听的端口必然被占用：不得静默换端口，也不得落盘
    status, body, _headers = request(
        server, "PUT", "/api/config/panel", body={"port": ctx.running_port}, cookie=cookie
    )
    assert status == 409
    assert body["error"]["code"] == "port_in_use"
    assert config.load_panel_config(ctx.data_dir).port == config.DEFAULT_PORT


def test_put_port_writes_settings_and_flags_restart(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    ctx, server = panel
    cookie = login(panel)

    status, body, _headers = request(
        server, "PUT", "/api/config/panel", body={"port": 18767}, cookie=cookie
    )
    assert status == 200
    assert body["needs_restart"] is True
    assert config.load_panel_config(ctx.data_dir).port == 18767


def test_qr_refresh_rejects_when_waiting_scan(panel: tuple[PanelContext, PanelServer]) -> None:
    """强制契约：已扫码待确认时换码必须 409 scan_pending（服务端判定）。"""
    ctx, server = panel
    cookie = login(panel)

    ctx.qr.start()
    ctx.qr.mark_scanned()

    status, body, _headers = request(server, "POST", "/api/qr/refresh", body={}, cookie=cookie)
    assert status == 409
    assert body["error"]["code"] == "scan_pending"


def test_qr_refresh_allowed_when_not_scanned(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    cookie = login(panel)
    ctx.qr.start()

    status, body, _headers = request(server, "POST", "/api/qr/refresh", body={}, cookie=cookie)
    assert status == 200
    assert body["state"] == "pending_scan"
    assert body["refresh_count"] == 1


def test_live_returns_not_ready(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    cookie = login(panel)
    status, body, _headers = request(server, "GET", "/api/live", cookie=cookie)
    assert status == 409
    assert body["error"]["code"] == "not_ready"


def test_password_change_invalidates_old_session(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    old_password = (ctx.data_dir / "initial_password.txt").read_text(encoding="utf-8").strip()
    cookie = login(panel)

    new_password = "test-pass-" + "word123"
    status, _body, _headers = request(
        server,
        "POST",
        "/api/auth/password",
        body={"old_password": old_password, "new_password": new_password},
        cookie=cookie,
    )
    assert status == 204

    status, body, _headers = request(server, "GET", "/api/status", cookie=cookie)
    assert status == 401
    assert body["error"]["code"] == "unauthorized"

    status, _body, headers = request(
        server, "POST", "/api/auth/login", body={"password": new_password}
    )
    assert status == 200
    assert "set-cookie" in headers
    assert not (ctx.data_dir / "initial_password.txt").exists(), "改密后初始密码文件应删除"


def test_initial_password_is_shown_once(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    status, body, _headers = request(server, "GET", "/")
    assert status == 401
    first = body.decode("utf-8") if isinstance(body, bytes) else body
    assert "首次启动初始密码" in first

    status, body, _headers = request(server, "GET", "/")
    assert status == 401
    second = body.decode("utf-8") if isinstance(body, bytes) else body
    assert "首次启动初始密码" not in second
    assert (ctx.data_dir / "initial_password.txt").exists(), "只隐藏展示，不删除文件"


def test_selfcheck_reports_secret_modes(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    cookie = login(panel)
    status, body, _headers = request(server, "GET", "/api/selfcheck", cookie=cookie)

    assert status == 200
    modes = {item["name"]: item for item in body["secret_files"]}
    assert modes["auth.json"]["mode"] == "600"
    assert modes["initial_password.txt"]["mode"] == "600"
    assert body["fnos_entry"]["reachable"] is None
