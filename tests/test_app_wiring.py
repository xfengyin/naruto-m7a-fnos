"""装配与面板接口测试：驱动失败面板仍可用、无帧/失败状态码、帧头如实。"""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import app as app_module
from naruto_fnos.driver import flags
from naruto_fnos.driver.chromium import ChromiumDriver
from naruto_fnos.driver.frame import STATUS_CAPTURE_UNUSABLE, FrameStore
from naruto_fnos.panel.server import serve_in_thread
from naruto_fnos.session import layers

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


class OkLauncher:
    def __init__(self) -> None:
        self.argv: list[str] = []

    def start(self, argv: list[str]) -> None:
        self.argv = argv

    def stop(self) -> None:
        pass


class OkTransport:
    def __init__(self, viewport: tuple[int, int] = (1280, 520)) -> None:
        self.viewport = viewport

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        width, height = self.viewport
        return PNG, (width, height), (0, 60, width, height - 60)

    def click(self, x: int, y: int) -> None:
        pass

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def navigate(self, url: str) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        return None


class CrashTransport(OkTransport):
    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        raise RuntimeError("renderer crashed")


def serve(app: app_module.AppContext) -> tuple[Any, int]:
    """起一个后台服务线程（0 号端口避免冲突）；返回 server 与端口。"""
    server, _thread = serve_in_thread(app.panel, host="127.0.0.1", port=0)
    return server, int(server.server_address[1])


def get(port: int, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    headers = {key.lower(): value for key, value in response.getheaders()}
    conn.close()
    return response.status, headers, raw


@pytest.fixture()
def make_app(tmp_path: Path) -> Iterator[Any]:
    """返回一个装配工厂（每次调用用独立子目录，避免端口/文件互相影响）。"""
    counter = {"n": 0}

    def factory(
        *, driver_factory: Any = None, target: str = "https://start.qq.com/"
    ) -> app_module.AppContext:
        counter["n"] += 1
        suffix = counter["n"]
        return app_module.build_app(
            tmp_path / f"data{suffix}",
            tmp_path / f"dest{suffix}",
            driver_factory=driver_factory,
            target=target,
        )

    yield factory


def test_driver_factory_failure_keeps_panel_reachable(make_app: Any) -> None:
    def boom() -> ChromiumDriver:
        raise RuntimeError("chromium missing")

    app = make_app(driver_factory=boom)
    server, port = serve(app)
    try:
        status, _headers, raw = get(port, "/api/status")
        assert status == 200, "驱动坏了面板也必须能打开"
        assert json.loads(raw)["version"]
        status, _headers, raw = get(port, "/api/live")
        assert status == 409
        assert json.loads(raw)["error"]["code"] == "not_ready"
        _status, _headers, raw = get(port, "/api/selfcheck")
        driver = json.loads(raw)["driver"]
        assert driver["status"] != "ok"
        assert "factory_failed" in (driver["reason"] or "")
    finally:
        server.shutdown()
        server.server_close()


def test_live_returns_frame_with_truthful_headers(make_app: Any) -> None:
    def factory() -> ChromiumDriver:
        return ChromiumDriver(launcher=OkLauncher(), transport=OkTransport())

    app = make_app(driver_factory=factory)
    app_module.capture_once(app)
    server, port = serve(app)
    try:
        status, headers, raw = get(port, "/api/live")
        assert status == 200
        assert headers["content-type"] == "image/png"
        assert headers["x-viewport"] == "1280x520", "窗口 520 就报 520"
        assert headers["x-frame-rect"] == "0,60,1280,460"
        assert int(headers["x-frame-id"]) >= 1
        assert raw.startswith(b"\x89PNG")
    finally:
        server.shutdown()
        server.server_close()


def test_live_reports_capture_unusable(make_app: Any) -> None:
    def factory() -> ChromiumDriver:
        return ChromiumDriver(launcher=OkLauncher(), transport=CrashTransport())

    app = make_app(driver_factory=factory)
    app_module.capture_once(app)
    assert app.frames.status()[0] == STATUS_CAPTURE_UNUSABLE
    server, port = serve(app)
    try:
        status, _headers, raw = get(port, "/api/live")
        assert status == 409
        assert json.loads(raw)["error"]["code"] == "capture_unusable"
    finally:
        server.shutdown()
        server.server_close()


def test_session_endpoint_uses_two_independent_layers(make_app: Any) -> None:
    app = make_app(driver_factory=None)
    app.session.set_start(layers.ready(now="2026-12-16T12:00:00+08:00"))
    app.session.set_game(layers.expired(last_ok_at="2026-12-16T10:00:00+08:00"))
    server, port = serve(app)
    try:
        status, _headers, raw = get(port, "/api/session")
        assert status == 200
        payload = json.loads(raw)
        assert payload["start_layer"]["state"] == "ready"
        assert payload["game_layer"]["state"] == "expired"
        assert "state" not in payload, "不得有合并状态字段"
    finally:
        server.shutdown()
        server.server_close()


def test_launch_uses_whitelisted_flags(make_app: Any) -> None:
    launcher = OkLauncher()
    app = make_app(
        driver_factory=lambda: ChromiumDriver(launcher=launcher, transport=OkTransport())
    )
    assert app.driver_status == "ok"
    assert launcher.argv == list(flags.VERIFIED_FLAGS)


def test_frames_injected_into_panel_context(make_app: Any) -> None:
    store = FrameStore()
    app = make_app(driver_factory=None)
    app.frames = store
    app_module._attach(app.panel, app)  # noqa: SLF001 - 测试装配注入
    assert app.panel.frames is store
