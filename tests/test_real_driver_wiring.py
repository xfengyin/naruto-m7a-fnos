"""0.1.5 真实驱动/扫码接线测试：产码注入、画面出帧、会话变真实、未装配语义。

CI 无真实浏览器：真实 CDP 用假传输覆盖逻辑与接线；websocket 帧协议用回环 socket 验证。
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import app as app_module
from naruto_fnos.driver import real as real_driver
from naruto_fnos.driver.chromium import ChromiumDriver
from naruto_fnos.driver.flags import VERIFIED_FLAGS
from naruto_fnos.driver.start import StartLoginManager
from naruto_fnos.panel.qr import STATE_PENDING_SCAN, QrTracker
from naruto_fnos.panel.server import serve_in_thread
from naruto_fnos.session import layers
from naruto_fnos.session.probe import SessionProbe

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16

CSRF = {"Content-Type": "application/json", "X-Naruto-Request": "1"}


class OkLauncher:
    def __init__(self) -> None:
        self.argv: list[str] = []
        self.stopped = False

    def start(self, argv: list[str]) -> None:
        self.argv = argv

    def stop(self) -> None:
        self.stopped = True


class FakeCdp:
    """带 evaluate 队列的假传输：按序返回页面探测结果。"""

    def __init__(self, eval_values: list[object] | None = None) -> None:
        self.eval_values = list(eval_values or [])
        self.clicks: list[tuple[int, int]] = []
        self.navigated: list[str] = []
        self.clipped: list[tuple[int, int, int, int]] = []

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        return PNG, (1280, 520), (0, 60, 1280, 460)

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        self.clipped.append((x, y, width, height))
        return PNG

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def navigate(self, url: str) -> None:
        self.navigated.append(url)

    def evaluate(self, expression: str) -> object:
        if self.eval_values:
            return self.eval_values.pop(0)
        return None


def fake_driver(transport: FakeCdp) -> ChromiumDriver:
    return ChromiumDriver(launcher=OkLauncher(), transport=transport)


def serve_panel(ctx: Any) -> tuple[Any, int]:
    server, _thread = serve_in_thread(ctx, host="127.0.0.1", port=0)
    return server, int(server.server_address[1])


def get(port: int, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, raw


def post(port: int, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=json.dumps(body or {}).encode(), headers=CSRF)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw) if raw else {}
    except ValueError:
        return response.status, raw


def test_websocket_framing_roundtrip() -> None:
    """最小 websocket 客户端：握手、掩码发送、服务端帧接收（回环验证帧协议）。"""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    result: dict[str, str] = {}

    def serve() -> None:
        conn, _ = server.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
        conn.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: x\r\n\r\n"
        )
        head = conn.recv(2)
        length = head[1] & 0x7F
        mask = conn.recv(4)
        body = conn.recv(length)
        result["payload"] = bytes(b ^ mask[i % 4] for i, b in enumerate(body)).decode()
        conn.sendall(bytes([0x81, 0x04]) + b"pong")  # 服务端 unmasked 文本帧
        conn.close()
        server.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    ws = real_driver._WebSocket("127.0.0.1", port, "/devtools/page/1")
    ws.send("hello")
    assert ws.recv() == b"pong"
    ws.close()
    thread.join(timeout=5)
    assert result["payload"] == "hello"


def test_chrome_launcher_builds_safe_argv(tmp_path: Path) -> None:
    import sys

    launcher = real_driver.ChromeLauncher(sys.executable, tmp_path / "profile", port=9223)
    launcher.start(list(VERIFIED_FLAGS))
    argv = launcher.argv
    for flag in VERIFIED_FLAGS:
        assert flag in argv
    assert f"--user-data-dir={tmp_path / 'profile'}" in argv
    assert "--remote-debugging-port=9223" in argv
    assert "--no-sandbox" not in argv, "默认不加 --no-sandbox（正式包非 root）"
    assert launcher.profile_dir.stat().st_mode & 0o777 == 0o700
    launcher.stop()


def test_resolve_browser_uses_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("NARUTO_BROWSER", str(fake))
    assert real_driver.resolve_browser() == str(fake)


def test_resolve_browser_none_without_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NARUTO_BROWSER", raising=False)
    # 覆盖系统查找：临时 PATH 为空目录
    monkeypatch.setenv("PATH", "")
    assert real_driver.resolve_browser() is None


def test_start_login_manager_injects_qr_into_tracker() -> None:
    transport = FakeCdp(eval_values=[None, [10, 10, 100, 40], [0, 0, 200, 200]])
    qr = QrTracker()
    manager = StartLoginManager(
        driver=fake_driver(transport), qr=qr, target_url="https://start.qq.com/"
    )
    ok = manager.sync("signed_out")
    assert ok is True
    assert qr.snapshot().state == STATE_PENDING_SCAN
    assert qr.image() == PNG, "真实码已注入（内存态，不落盘）"
    assert transport.navigated, "无登录按钮时应先导航到 START"


def test_qr_image_endpoint_returns_injected_png(tmp_path: Path) -> None:
    transport = FakeCdp(eval_values=[None, [10, 10, 100, 40], [0, 0, 200, 200]])
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: fake_driver(transport),
    )
    assert built.qr_manager is not None, "驱动可用时必须挂扫码管理器"
    server, port = serve_panel(built.panel)
    try:
        status, _body = post(port, "/api/qr/refresh")
        assert status == 200, "换码请求应触发产码并返回 200"
        status, raw = get(port, "/api/qr/image")
        assert status == 200
        assert raw.startswith(b"\x89PNG"), "二维码必须是可解码 PNG"
    finally:
        server.shutdown()
        server.server_close()


def test_live_returns_frame_when_driver_wired(tmp_path: Path) -> None:
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: fake_driver(FakeCdp()),
    )
    server, port = serve_panel(built.panel)
    try:
        status, _body = post(port, "/api/heartbeat")  # 采一帧
        assert status == 200
        status, raw = get(port, "/api/live")
        assert status == 200
        assert raw.startswith(b"\x89PNG"), "驱动装配后 /api/live 必须出帧"
    finally:
        server.shutdown()
        server.server_close()


def test_session_unknown_to_real_via_probe_factory(tmp_path: Path) -> None:
    def probe_factory(driver: ChromiumDriver) -> SessionProbe:
        return SessionProbe(
            check_start=lambda: layers.ready(now="2026-12-16T13:00:00+08:00"),
            check_game=lambda: layers.unknown(),
        )

    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: fake_driver(FakeCdp()),
        probe_factory=probe_factory,
    )
    assert built.session_probe is not None
    server, port = serve_panel(built.panel)
    try:
        status, body = post(port, "/api/heartbeat")
        assert status == 200
        assert body["layers"]["start_layer"] == "ready"
        assert built.session.start_layer.state == "ready"
    finally:
        server.shutdown()
        server.server_close()


def test_unwired_semantics_still_409(tmp_path: Path) -> None:
    """驱动未装配时：/api/live 与 /api/qr/image 保持 409 语义（0.1.4 行为不变）。"""
    built = app_module.build_app(tmp_path / "data", tmp_path / "dest", driver_factory=None)
    assert built.qr_manager is None
    server, port = serve_panel(built.panel)
    try:
        status, raw = get(port, "/api/live")
        assert status == 409
        assert b"driver_not_configured" in raw or b"not_ready" in raw
        status, _raw = get(port, "/api/qr/image")
        assert status == 409
    finally:
        server.shutdown()
        server.server_close()


def test_qr_start_then_set_image_keeps_image() -> None:
    qr = QrTracker()
    qr.start()
    qr.set_image(PNG)
    assert qr.image() == PNG, "先 start 再 set_image 不得被清空"
