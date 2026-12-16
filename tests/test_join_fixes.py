"""联调修复回归：确认码错误码分档、/api/run 不用 busy 表达「未就绪」、生产入口装配执行器。"""

from __future__ import annotations

import http.client
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import app as app_module
from naruto_fnos import config
from naruto_fnos.driver.chromium import ChromiumDriver
from naruto_fnos.panel import admin
from naruto_fnos.panel.server import (
    PanelContext,
    build_context,
    build_runtime,
    serve_in_thread,
)

CSRF = {"Content-Type": "application/json", "X-Naruto-Request": "1"}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


class OkLauncher:
    def start(self, argv: list[str]) -> None:
        pass

    def stop(self) -> None:
        pass


class OkTransport:
    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        return PNG, (1280, 520), (0, 60, 1280, 460)

    def click(self, x: int, y: int) -> None:
        raise AssertionError("不允许点击")

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def navigate(self, url: str) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        return None


@pytest.fixture()
def panel(tmp_path: Path) -> Iterator[tuple[PanelContext, int, Any]]:
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: ChromiumDriver(launcher=OkLauncher(), transport=OkTransport()),
    )
    app_module.capture_once(built)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    try:
        yield built.panel, int(server.server_address[1]), server
    finally:
        server.shutdown()
        server.server_close()


def post(
    port: int,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = json.dumps(body).encode() if body is not None else b""
    conn.request("POST", path, body=payload, headers={**CSRF, **(headers or {})})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, raw


def confirm_code(ctx: PanelContext) -> str:
    return admin.confirm_path(ctx.data_dir).read_text(encoding="utf-8").strip()


# ---------------- 1) 确认码三档错误码 ----------------


def test_tighten_without_code_returns_required(panel: tuple[PanelContext, int, Any]) -> None:
    ctx, port, _server = panel
    status, body = post(
        port, "/api/auth/mode", {"mode": "always"}, {"X-Forwarded-For": "203.0.113.7"}
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_REQUIRED
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_OFF


def test_tighten_with_wrong_code_returns_invalid(panel: tuple[PanelContext, int, Any]) -> None:
    ctx, port, _server = panel
    status, body = post(
        port,
        "/api/auth/mode",
        {"mode": "always"},
        {"X-Forwarded-For": "203.0.113.7", "X-Naruto-Confirm": "wrong-code"},
    )
    assert status == 403
    assert body["error"]["code"] == admin.E_CONFIRM_INVALID, "错码必须与「需要码」区分开"
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_OFF


def test_tighten_locked_returns_locked(panel: tuple[PanelContext, int, Any]) -> None:
    _ctx, port, _server = panel
    remote = {"X-Forwarded-For": "203.0.113.7", "X-Naruto-Confirm": "wrong-code"}
    for _ in range(admin.MAX_FAILURES):
        post(port, "/api/auth/mode", {"mode": "always"}, remote)
    status, body = post(port, "/api/auth/mode", {"mode": "always"}, remote)
    assert status == 429
    assert body["error"]["code"] == admin.E_CONFIRM_LOCKED


def test_tighten_with_correct_code_succeeds(panel: tuple[PanelContext, int, Any]) -> None:
    ctx, port, _server = panel
    status, _body = post(
        port,
        "/api/auth/mode",
        {"mode": "always"},
        {"X-Forwarded-For": "203.0.113.7", "X-Naruto-Confirm": confirm_code(ctx)},
    )
    assert status == 200
    assert config.auth_mode(ctx.data_dir) == config.AUTH_MODE_ALWAYS


# ---------------- 2) /api/run：未就绪用 503，busy 只留真并发 ----------------


def test_run_without_executor_is_503_not_busy() -> None:
    import tempfile

    tmp = Path(tempfile.mkdtemp())
    ctx = build_context(tmp / "data", tmp / "dest", version="test")
    assert ctx.round_executor is None
    server, _thread = serve_in_thread(ctx, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        status, body = post(port, "/api/run")
        assert status == 503
        assert body["error"]["code"] == "executor_unavailable", "busy 不能用来表达「没实现」"
    finally:
        server.shutdown()
        server.server_close()


def test_first_run_never_returns_busy(panel: tuple[PanelContext, int, Any]) -> None:
    _ctx, port, _server = panel
    status, body = post(port, "/api/run")
    assert status == 200, "首次调用必须真正执行并返回结果"
    assert "error" not in body
    assert body["state"] in ("blocked", "failed", "succeeded")
    assert body["state"] != "running"


def test_run_blocked_reports_anchor_reason(panel: tuple[PanelContext, int, Any]) -> None:
    _ctx, port, _server = panel
    status, body = post(port, "/api/run")
    assert status == 200
    assert body["state"] == "blocked"
    assert "anchor_unverified" in (body["reason"] or "")
    assert body["clicks"] == 0


# ---------------- 3) 生产入口必须装配执行器 ----------------


def test_build_runtime_attaches_executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NARUTO_APP_DEST", str(tmp_path / "dest"))
    runtime = build_runtime()
    assert runtime.panel.round_executor is not None, "python -m naruto_fnos.panel 必须带执行器"
    assert runtime.panel.round_executor.flow is not None
    assert runtime.flow is not None
    assert os.path.isdir(tmp_path / "data")
