"""auth.mode 三态测试 + manifest 端口声明（用户 2026-12-16 要求取消登录密码）。

口径：出厂默认 `off`（免登录），但认证代码路径与 secret 0600 一律保留；
`local_only` 只对「回环直连且未经反代」的请求免密；`always` 一律要密码。
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import config
from naruto_fnos.panel import guards
from naruto_fnos.panel.server import (
    PanelContext,
    PanelServer,
    auth_warning,
    build_context,
    serve_in_thread,
)

MANIFEST = Path(__file__).resolve().parents[1] / "packaging" / "fpk" / "manifest"


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[tuple[PanelContext, PanelServer]]:
    ctx = build_context(tmp_path / "data", tmp_path / "dest", version="0.1.0-test")
    server, _thread = serve_in_thread(ctx)
    try:
        yield ctx, server
    finally:
        server.shutdown()
        server.server_close()


def get(server: PanelServer, path: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", int(server.server_address[1]), timeout=5)
    conn.request("GET", path, headers=headers or {})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        return response.status, raw


@pytest.mark.parametrize(
    ("client_ip", "headers", "host", "expected"),
    [
        ("127.0.0.1", {}, "127.0.0.1:18765", True),
        ("::ffff:127.0.0.1", {}, "127.0.0.1:18765", True),
        ("127.0.0.1", {"x-forwarded-for": "203.0.113.7"}, "127.0.0.1:18765", False),
        ("127.0.0.1", {}, "192.168.31.101:18765", False),
        ("127.0.0.1", {}, "127.0.0.1:18766", False),
        ("192.168.31.9", {}, "127.0.0.1:18765", False),
        ("127.0.0.1", {"origin": "https://evil.example"}, "127.0.0.1:18765", False),
        ("127.0.0.1", {"origin": "http://127.0.0.1:18765"}, "127.0.0.1:18765", True),
    ],
)
def test_is_local_direct_matrix(
    client_ip: str, headers: dict[str, str], host: str, expected: bool
) -> None:
    assert (
        guards.is_local_direct(
            client_ip=client_ip,
            headers=headers,
            host_header=host,
            running_port=18765,
        )
        is expected
    )


def test_default_mode_is_off(tmp_path: Path) -> None:
    assert config.auth_mode(tmp_path) == config.AUTH_MODE_OFF
    assert config.load_panel_config(tmp_path).auth_mode == config.AUTH_MODE_OFF


def test_invalid_mode_falls_back_to_off(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text('{"auth": {"mode": "nonsense"}}', encoding="utf-8")
    assert config.auth_mode(tmp_path) == config.AUTH_MODE_OFF
    with pytest.raises(config.ConfigError):
        config.set_auth_mode(tmp_path, "nonsense")


def test_warning_text_for_dangerous_modes() -> None:
    assert auth_warning(config.AUTH_MODE_OFF) is not None
    assert "任何能打开该入口的人" in str(auth_warning(config.AUTH_MODE_OFF))
    assert auth_warning(config.AUTH_MODE_LOCAL_ONLY) is not None
    assert auth_warning(config.AUTH_MODE_ALWAYS) is None


def test_off_mode_has_no_401(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    for path in ("/api/status", "/api/config", "/api/session", "/api/qr"):
        status, body = get(server, path)
        assert status == 200, path
        assert "error" not in body, path


def test_always_mode_requires_auth(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    for path in ("/api/status", "/api/config", "/api/session"):
        status, body = get(server, path)
        assert status == 401, path
        assert body["error"]["code"] == "unauthorized"


def test_local_only_allows_direct_loopback(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_LOCAL_ONLY)

    status, _body = get(server, "/api/status")
    assert status == 200, "回环直连应免密"

    status, body = get(server, "/api/status", headers={"X-Forwarded-For": "203.0.113.7"})
    assert status == 401, "经反代（带 X-Forwarded-For）必须仍要密码"
    assert body["error"]["code"] == "unauthorized"


def test_config_reports_auth_mode(panel: tuple[PanelContext, PanelServer]) -> None:
    ctx, server = panel
    status, body = get(server, "/api/config")
    assert status == 200
    assert body["panel"]["auth_mode"] == config.AUTH_MODE_OFF

    # 切到 always 后没有会话就应当 401，而不是还能读到配置
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_ALWAYS)
    status, _body = get(server, "/api/config")
    assert status == 401

    # local_only 下回环直连仍可读到配置，并如实回报当前模式
    config.set_auth_mode(ctx.data_dir, config.AUTH_MODE_LOCAL_ONLY)
    status, body = get(server, "/api/config")
    assert status == 200
    assert body["panel"]["auth_mode"] == config.AUTH_MODE_LOCAL_ONLY


def test_selfcheck_exposes_auth_warning_when_off(panel: tuple[PanelContext, PanelServer]) -> None:
    _ctx, server = panel
    status, body = get(server, "/api/selfcheck")
    assert status == 200
    assert body["auth_mode"] == config.AUTH_MODE_OFF
    assert body["auth_warning"], "免密状态必须显式告知风险"
    assert all(item["ok"] for item in body["secret_files"] if item["exists"])


def test_manifest_declares_no_service_port() -> None:
    """端口可自选：manifest 不得写死 service_port，且 checkport 必须为 false。"""
    keys: dict[str, str] = {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        keys[key.strip()] = value.strip()
    assert "service_port" not in keys, "端口可自选时 manifest 不能声明固定 service_port"
    assert keys.get("checkport") == "false", "端口可用性由应用自检，平台不预检"
