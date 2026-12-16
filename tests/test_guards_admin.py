"""护栏层测试：本机直连判定、CSRF、管理确认码、方向性动作与二维码出图。

口径（Chief 2026-12-16 按架构 §8 拍板）：

- 放行类（看状态/日志/画面/二维码、执行一轮）：免密下不需要任何认证；
- 加严类（`off → local_only/always`、改端口、开 LAN）：远端必须带一次性管理确认码；
  本机直连可免码；连续 5 次失败锁 60 秒；
- 降级类（回到 `off`、关 LAN）：必须已认证；
- 非 GET 请求必须带 `X-Naruto-Request: 1`，否则 403 `missing_request_header`。
"""

from __future__ import annotations

import http.client
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import config
from naruto_fnos.panel import admin, auth, guards
from naruto_fnos.panel.server import PanelContext, PanelServer, build_context, serve_in_thread

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63fcffff3f0300050001f6f8d4b00000000049454e44ae426082"
)


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[tuple[PanelContext, PanelServer]]:
    ctx = build_context(tmp_path / "data", tmp_path / "dest", version="0.1.0-test")
    server, _thread = serve_in_thread(ctx)
    try:
        yield ctx, server
    finally:
        server.shutdown()
        server.server_close()


def call(
    server: PanelServer,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    csrf: bool = True,
    cookie: str | None = None,
) -> tuple[int, Any, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", int(server.server_address[1]), timeout=5)
    send: dict[str, str] = {"Content-Type": "application/json"}
    if csrf:
        send[guards.REQUEST_HEADER] = "1"
    if cookie:
        send["Cookie"] = cookie
    send.update(headers or {})
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    conn.request(method, path, body=payload, headers=send)
    response = conn.getresponse()
    raw = response.read()
    reply = {k.lower(): v for k, v in response.getheaders()}
    conn.close()
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = raw
    return response.status, parsed, reply


def confirm_code(ctx: PanelContext) -> str:
    return admin.confirm_path(ctx.data_dir).read_text(encoding="utf-8").strip()


def login(ctx: PanelContext, server: PanelServer) -> str:
    password = (ctx.data_dir / "initial_password.txt").read_text(encoding="utf-8").strip()
    status, _body, headers = call(
        server, "POST", "/api/auth/login", body={"password": password}, csrf=True
    )
    assert status == 200
    return headers["set-cookie"].split(";")[0]


# ---------------- 本机直连判定 ----------------


def local_direct(
    *,
    client_ip: str = "127.0.0.1",
    headers: dict[str, str] | None = None,
    host_header: str | None = "127.0.0.1:18765",
    running_port: int | None = 18765,
    transport_is_unix: bool = False,
) -> bool:
    """带默认值的测试包装，避免 `**dict` 展开触发 mypy 的 arg-type 报错。"""
    return guards.is_local_direct(
        client_ip=client_ip,
        headers=headers or {},
        host_header=host_header,
        running_port=running_port,
        transport_is_unix=transport_is_unix,
    )


def test_is_local_direct_requires_loopback_host_and_port() -> None:
    assert local_direct() is True
    assert local_direct(host_header="localhost:18765") is True
    assert local_direct(host_header="127.0.0.1:18766") is False
    assert local_direct(host_header="192.168.31.101:18765") is False
    assert local_direct(host_header=None) is False


def test_is_local_direct_rejects_proxy_headers_and_unix() -> None:
    for header in ("x-forwarded-for", "x-real-ip", "forwarded", "via", "x-forwarded-proto"):
        assert local_direct(headers={header: "203.0.113.7"}) is False
    assert local_direct(transport_is_unix=True) is False


@pytest.mark.parametrize(
    "header",
    ["x-forwarded-for", "x-real-ip", "forwarded", "via", "x-forwarded-host"],
)
def test_is_local_direct_rejects_empty_proxy_header(header: str) -> None:
    """头部存在但值为空，同样是反代痕迹：必须按「远端」处理（DEFECT-local-only-empty-forwarded-for）。"""
    assert local_direct(headers={header: ""}) is False


def test_is_local_direct_header_name_is_case_insensitive() -> None:
    assert local_direct(headers={"X-Forwarded-For": ""}) is False
    assert local_direct(headers={"X-Forwarded-For": "203.0.113.7"}) is False


def test_local_only_returns_401_for_empty_forwarded_header(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    """回归：local_only 下空值 X-Forwarded-For 也必须 401（曾实测 200）。"""
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_LOCAL_ONLY)

    status, _body, _headers = call(server, "GET", "/api/config")
    assert status == 200, "没有反代头时本机直连应免密"

    status, body, _headers = call(
        server, "GET", "/api/config", headers={"X-Forwarded-For": ""}
    )
    assert status == 401, "空值反代头不得当成直连"
    assert body["error"]["code"] == "unauthorized"


def test_is_local_direct_normalizes_mapped_ipv6() -> None:
    assert guards.normalize_ip("::ffff:127.0.0.1") == "127.0.0.1"
    assert local_direct(client_ip="::ffff:127.0.0.1") is True


def test_is_local_direct_rejects_bad_origin() -> None:
    assert local_direct(headers={"origin": "https://evil.example"}) is False
    assert local_direct(headers={"origin": "http://127.0.0.1:18765"}) is True


# ---------------- CSRF ----------------


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_csrf_ignores_read_only_methods(method: str) -> None:
    assert guards.csrf_error(method, headers={}, running_port=18765) is None


def test_csrf_requires_request_header_on_writes() -> None:
    assert (
        guards.csrf_error("POST", headers={}, running_port=18765) == guards.E_MISSING_REQUEST_HEADER
    )
    assert (
        guards.csrf_error("POST", headers={guards.REQUEST_HEADER: "1"}, running_port=18765) is None
    )


def test_csrf_rejects_foreign_origin() -> None:
    headers = {guards.REQUEST_HEADER: "1", "origin": "https://evil.example"}
    assert guards.csrf_error("PUT", headers=headers, running_port=18765) == (
        guards.E_ORIGIN_REJECTED
    )


def test_post_without_request_header_is_403(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    status, body, _headers = call(
        server, "POST", "/api/auth/mode", body={"mode": "off"}, csrf=False
    )
    assert status == 403
    assert body["error"]["code"] == "missing_request_header"


def test_post_with_foreign_origin_is_403(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    status, body, _headers = call(
        server,
        "POST",
        "/api/auth/mode",
        body={"mode": "off"},
        headers={"Origin": "https://evil.example"},
    )
    assert status == 403
    assert body["error"]["code"] == "origin_rejected"


def test_no_cors_headers_are_ever_returned(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    _status, _body, headers = call(server, "GET", "/api/config")
    assert "access-control-allow-origin" not in headers


# ---------------- 管理确认码 ----------------


def test_confirm_code_file_is_0600_and_not_logged(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, _server = panel
    path = admin.confirm_path(ctx.data_dir)
    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    code = confirm_code(ctx)
    assert len(code) == admin.CONFIRM_BYTES * 2
    events = (ctx.data_dir / "logs" / "panel-events.log").read_text(encoding="utf-8")
    assert code not in events, "确认码值不得进日志"
    assert "admin_confirm_generated" in events


def test_confirm_code_verification() -> None:
    import tempfile

    data = Path(tempfile.mkdtemp())
    assert admin.ensure_confirm_code(data) is True
    code = admin.confirm_path(data).read_text(encoding="utf-8").strip()
    assert admin.verify_confirm_code(data, code) is True
    assert admin.verify_confirm_code(data, code.upper()) is False
    assert admin.verify_confirm_code(data, None) is False


def test_limiter_locks_after_five_failures() -> None:
    now = [1000.0]
    limiter = admin.ConfirmLimiter(clock=lambda: now[0])
    for _ in range(admin.MAX_FAILURES - 1):
        limiter.record_failure()
    assert limiter.locked() is False
    limiter.record_failure()
    assert limiter.locked() is True
    assert limiter.retry_after() == admin.LOCK_SECONDS
    now[0] += admin.LOCK_SECONDS + 1
    assert limiter.locked() is False


def test_tighten_requires_confirm_when_not_local_direct(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    """模拟远端（带 X-Forwarded-For）：切到 always 必须带确认码。"""
    ctx, server = panel
    remote = {"X-Forwarded-For": "203.0.113.7"}

    status, body, _headers = call(
        server, "POST", "/api/auth/mode", body={"mode": "always"}, headers=remote
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_REQUIRED
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_OFF

    status, _body, _headers = call(
        server,
        "POST",
        "/api/auth/mode",
        body={"mode": "always"},
        headers={**remote, "X-Naruto-Confirm": confirm_code(ctx)},
    )
    assert status == 200
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_ALWAYS


def test_tighten_allowed_without_confirm_for_local_direct(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    ctx, server = panel
    status, body, _headers = call(server, "POST", "/api/auth/mode", body={"mode": "local_only"})
    assert status == 200
    assert body["mode"] == "local_only"
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_LOCAL_ONLY


def test_confirm_lockout_returns_429(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    remote = {"X-Forwarded-For": "203.0.113.7", "X-Naruto-Confirm": "wrong-code"}
    for _ in range(admin.MAX_FAILURES):
        status, _body, _headers = call(
            server, "POST", "/api/auth/mode", body={"mode": "always"}, headers=remote
        )
        assert status == 403
    status, body, _headers = call(
        server, "POST", "/api/auth/mode", body={"mode": "always"}, headers=remote
    )
    assert status == 429
    assert body["error"]["code"] == admin.E_CONFIRM_LOCKED


def test_downgrade_to_off_requires_session(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)

    status, body, _headers = call(server, "POST", "/api/auth/mode", body={"mode": "off"})
    assert status == 401
    assert body["error"]["code"] == "unauthorized"

    cookie = login(ctx, server)
    status, body, _headers = call(
        server, "POST", "/api/auth/mode", body={"mode": "off"}, cookie=cookie
    )
    assert status == 200
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_OFF


def test_tighten_rejects_unknown_mode(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    status, body, _headers = call(server, "POST", "/api/auth/mode", body={"mode": "nonsense"})
    assert status == 400
    assert body["error"]["code"] == config.E_AUTH_MODE_INVALID


def test_put_port_requires_confirm_when_remote(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    remote = {"X-Forwarded-For": "203.0.113.7"}

    status, body, _headers = call(
        server, "PUT", "/api/config/panel", body={"port": 18767}, headers=remote
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_REQUIRED
    assert config.load_panel_config(ctx.data_dir).port == config.DEFAULT_PORT

    status, _body, _headers = call(
        server,
        "PUT",
        "/api/config/panel",
        body={"port": 18767},
        headers={**remote, "X-Naruto-Confirm": confirm_code(ctx)},
    )
    assert status == 200
    assert config.load_panel_config(ctx.data_dir).port == 18767


def test_lan_enable_requires_confirm_and_disable_requires_session(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    ctx, server = panel
    password = (ctx.data_dir / "initial_password.txt").read_text(encoding="utf-8").strip()
    remote = {"X-Forwarded-For": "203.0.113.7"}

    status, body, _headers = call(
        server,
        "POST",
        "/api/config/lan",
        body={"enabled": True, "accept_risk": True, "password": password},
        headers=remote,
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_REQUIRED

    status, _body, _headers = call(
        server,
        "POST",
        "/api/config/lan",
        body={"enabled": False, "password": password},
        headers=remote,
    )
    assert status == 401, "关 LAN 属于降级类，必须已认证"


# ---------------- 二维码出图 ----------------


def test_qr_image_served_when_available(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    ctx.qr.start()
    status, body, _headers = call(server, "GET", "/api/qr/image")
    assert status == 409
    assert body["error"]["code"] == "not_ready"

    ctx.qr.set_image(PNG_1PX)
    status, body, headers = call(server, "GET", "/api/qr/image")
    assert status == 200
    assert headers["content-type"] == "image/png"
    assert headers["cache-control"] == "no-store"
    assert isinstance(body, bytes) and body.startswith(b"\x89PNG")


def test_qr_image_consumed_after_release(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    ctx.qr.start()
    ctx.qr.set_image(PNG_1PX)
    ctx.qr.release()
    status, body, _headers = call(server, "GET", "/api/qr/image")
    assert status == 409
    assert body["error"]["code"] == "qr_consumed"
    assert ctx.qr.image() is None, "释放后内存里的二维码图片要清掉"


def test_selfcheck_reports_confirm_code_path_without_value(
    panel: tuple[PanelContext, PanelServer],
) -> None:
    ctx, server = panel
    status, body, _headers = call(server, "GET", "/api/selfcheck")
    assert status == 200
    info = body["admin_confirm"]
    assert info["available"] is True
    assert info["path"].endswith("admin_confirm.txt")
    assert confirm_code(ctx) not in json.dumps(body)


def test_confirm_file_survives_restart_without_rewrite(tmp_path: Path) -> None:
    data = tmp_path / "data"
    ctx = build_context(data, tmp_path / "dest", version="0.1.0-test")
    first = confirm_code(ctx)
    mtime = admin.confirm_path(data).stat().st_mtime_ns
    build_context(data, tmp_path / "dest", version="0.1.0-test")
    assert confirm_code(ctx) == first
    assert admin.confirm_path(data).stat().st_mtime_ns == mtime
    assert os.stat(admin.confirm_path(data)).st_mode & 0o777 == 0o600
    assert auth.auth_path(data).stat().st_mode & 0o777 == 0o600
