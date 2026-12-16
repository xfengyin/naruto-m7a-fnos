"""运行态与心跳探测：running 立即可见、探测只判态、失败只落状态。"""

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
from naruto_fnos.session import layers
from naruto_fnos.session.probe import SessionProbe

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
        raise AssertionError("不允许点击")

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def navigate(self, url: str) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        return None


class SlowFlow:
    """占住执行、模拟「正在跑某个任务」。"""

    clicks = 0

    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        self.started = started
        self.release = release

    def run_round(self, today: str, *, content_rect: tuple[int, int, int, int]) -> Any:
        from naruto_fnos.task.flow import ROUND_BLOCKED, RoundResult, TaskRecord

        self.started.set()
        self.release.wait(timeout=5)
        return RoundResult(
            state=ROUND_BLOCKED,
            started_at="2026-12-16T13:00:00+08:00",
            finished_at="2026-12-16T13:00:01+08:00",
            tasks=[TaskRecord(task="mail", status="blocked", reason="anchor_unverified")],
        )


class SlowExecutor:
    def __init__(self, flow: SlowFlow) -> None:
        self.flow = flow

    def run(self, today: str, *, content_rect: tuple[int, int, int, int]) -> Any:
        return "blocked", self.flow.run_round(today, content_rect=content_rect)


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


def post(port: int, path: str) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", path, body=b"{}", headers=CSRF)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, raw


def get(port: int, path: str) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, raw


def test_session_shows_running_while_round_is_in_flight(
    running: tuple[app_module.AppContext, int, Any],
) -> None:
    built, port, _server = running
    started = threading.Event()
    release = threading.Event()
    built.panel.round_executor = SlowExecutor(SlowFlow(started, release))

    thread = threading.Thread(target=lambda: post(port, "/api/run"), daemon=True)
    thread.start()
    assert started.wait(timeout=5), "本轮应已开始执行"

    status, payload = get(port, "/api/session")
    assert status == 200
    assert payload["run"]["state"] == "running", "执行中必须立即可见 running"

    # 并发第二个请求仍必须 409 busy
    status2, body2 = post(port, "/api/run")
    assert status2 == 409
    assert body2["error"]["code"] == "busy"

    release.set()
    thread.join(timeout=5)

    status3, payload3 = get(port, "/api/session")
    assert payload3["run"]["state"] == "blocked", "结束后落最终态"
    assert payload3["run"]["finished_at"]


def test_heartbeat_probe_updates_layers_without_clicking(tmp_path: Path) -> None:
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: ChromiumDriver(launcher=OkLauncher(), transport=OkTransport()),
    )
    built.panel.session_probe = SessionProbe(
        check_start=lambda: layers.ready(now="2026-12-16T13:00:00+08:00"),
        check_game=lambda: layers.expired(last_ok_at="2026-12-16T10:00:00+08:00"),
    )
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        status, body = post(port, "/api/heartbeat")
        assert status == 200
        assert body["layers"]["start_layer"] == "ready"
        assert body["layers"]["game_layer"] == "expired"
        assert built.session.game_layer.state == "expired"
        assert built.session.rescan_hint() == "火影层需要重新进入游戏登录"
    finally:
        server.shutdown()
        server.server_close()


def test_probe_failure_marks_blocked_without_retry(tmp_path: Path) -> None:
    built = app_module.build_app(tmp_path / "data", tmp_path / "dest", driver_factory=None)

    calls = {"n": 0}

    def boom() -> layers.LayerStatus:
        calls["n"] += 1
        raise RuntimeError("page gone")

    built.panel.session_probe = SessionProbe(check_start=boom, check_game=boom)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        status, body = post(port, "/api/heartbeat")
        assert status == 200
        assert body["layers"]["start_layer"] == "blocked"
        assert built.session.start_layer.reason == "state_ambiguous"
        assert calls["n"] == 2, "只探测一次，不重试"
    finally:
        server.shutdown()
        server.server_close()


def test_heartbeat_rejects_non_local(tmp_path: Path) -> None:
    built = app_module.build_app(tmp_path / "data", tmp_path / "dest", driver_factory=None)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/heartbeat",
            body=b"{}",
            headers={**CSRF, "X-Forwarded-For": "203.0.113.7"},
        )
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        assert response.status == 403
        assert body["error"]["code"] == "heartbeat_local_only"
    finally:
        server.shutdown()
        server.server_close()


def test_no_env_switch_can_bypass_anchor_red_line() -> None:
    """打包前自检：锚点红线不许有环境变量/调试开关可以绕过。"""
    root = Path(__file__).resolve().parents[1] / "src" / "naruto_fnos"
    anchors_src = (root / "task" / "anchors.py").read_text(encoding="utf-8")
    flow_src = (root / "task" / "flow.py").read_text(encoding="utf-8")
    for text in (anchors_src, flow_src):
        assert "environ" not in text, "锚点/流程不得读环境变量绕过校验"
        assert "NARUTO_" not in text, "不得存在 NARUTO_* 旁路开关"
        assert "getenv" not in text
    assert "if not anchor.verified:" in anchors_src, "红线必须是入口处的直接判断"
