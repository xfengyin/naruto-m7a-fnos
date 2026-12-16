"""POST /api/run：真实执行一轮、409 busy 互斥、审计、blocked 如实返回。"""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from naruto_fnos import app as app_module
from naruto_fnos.driver.chromium import ChromiumDriver
from naruto_fnos.panel.server import serve_in_thread

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
CSRF = {"Content-Type": "application/json", "X-Naruto-Request": "1"}


class OkLauncher:
    def start(self, argv: list[str]) -> None:
        pass

    def stop(self) -> None:
        pass


class OkTransport:
    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        return PNG, (1280, 520), (0, 60, 1280, 460)

    def click(self, x: int, y: int) -> None:
        raise AssertionError("未验证锚点绝不允许点击")

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def navigate(self, url: str) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        return None


@pytest.fixture()
def running(tmp_path: Path) -> Iterator[tuple[app_module.AppContext, int, Any]]:
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: ChromiumDriver(launcher=OkLauncher(), transport=OkTransport()),
    )
    app_module.capture_once(built)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    try:
        yield built, int(server.server_address[1]), server
    finally:
        server.shutdown()
        server.server_close()


def post(port: int, path: str, *, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", path, body=b"{}", headers={**CSRF, **(headers or {})})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, raw


def audit_lines(ctx: app_module.AppContext) -> list[dict[str, Any]]:
    path = ctx.panel.data_dir / "run-audit.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_run_returns_blocked_with_anchor_reason(running: tuple[Any, int, Any]) -> None:
    _built, port, _server = running
    status, body = post(port, "/api/run")

    assert status == 200
    assert body["state"] == "blocked", "锚点未验证时必须如实返回 blocked"
    assert "anchor_unverified" in (body["reason"] or "")
    assert body["clicks"] == 0
    assert body["tasks"]["mail"]["status"] == "blocked"
    assert body["tasks"]["chest"]["status"] == "pending"
    assert "未执行任何点击" in body["message"]


def test_run_writes_audit_with_ip_and_mode(running: tuple[Any, int, Any]) -> None:
    built, port, _server = running
    post(port, "/api/run")
    records = audit_lines(built)
    assert records, "免密下执行必须留审计"
    record = records[-1]
    assert record["action"] == "run_round"
    assert record["result"] == "blocked"
    assert record["ip"] == "127.0.0.1"
    assert record["auth_mode"] in ("off", "local_only", "always")
    assert record["clicks"] == 0
    audit = built.panel.data_dir / "run-audit.log"
    assert audit.stat().st_mode & 0o777 == 0o600, "审计日志必须 0600"


def test_run_is_409_when_already_running(
    running: tuple[Any, int, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    built, port, _server = running
    started = threading.Event()
    release = threading.Event()

    class SlowExecutor:
        flow = type("F", (), {"clicks": 0})()

        def run(self, today: str, *, content_rect: tuple[int, int, int, int]) -> Any:
            started.set()
            release.wait(timeout=5)
            raise AssertionError("本轮只用于占住锁")

    built.panel.round_executor = SlowExecutor()
    first: list[int] = []

    def first_call() -> None:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("POST", "/api/run", body=b"{}", headers=CSRF)
            first.append(conn.getresponse().status)
            conn.close()
        except Exception:  # noqa: BLE001 - 首个请求会因为假执行器抛错而断开，这里只关心锁
            first.append(-1)

    thread = threading.Thread(target=first_call, daemon=True)
    thread.start()
    assert started.wait(timeout=5), "第一轮必须已进入执行"

    status, body = post(port, "/api/run")
    assert status == 409
    assert body["error"]["code"] == "busy"
    assert any(record["result"] == "busy" for record in audit_lines(built))

    release.set()
    thread.join(timeout=5)


def test_run_without_frame_does_not_click(tmp_path: Path) -> None:
    built = app_module.build_app(tmp_path / "data", tmp_path / "dest", driver_factory=None)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        status, body = post(port, "/api/run")
        assert status == 200
        assert body["state"] == "blocked"
        assert body["reason"] == "no_frame"
        assert body["clicks"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_run_requires_csrf_header(running: tuple[Any, int, Any]) -> None:
    _built, port, _server = running
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", "/api/run", body=b"{}", headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 403
    assert body["error"]["code"] == "missing_request_header"
