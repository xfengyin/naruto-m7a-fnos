"""心跳测试：轻量动作只观察/采集，绝不点击；失败只记一行。"""

from __future__ import annotations

import http.client
import json
from datetime import datetime
from pathlib import Path

from naruto_fnos import app as app_module
from naruto_fnos.driver.chromium import ChromiumDriver
from naruto_fnos.panel.server import serve_in_thread
from naruto_fnos.scheduler import runner

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


class CountingLauncher:
    def start(self, argv: list[str]) -> None:
        pass

    def stop(self) -> None:
        pass


class CountingTransport:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.clicks = 0
        self.captures = 0

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        self.captures += 1
        if self.fail:
            raise RuntimeError("capture blew up")
        return PNG, (1280, 520), (0, 60, 1280, 460)

    def click(self, x: int, y: int) -> None:
        self.clicks += 1

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def navigate(self, url: str) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        return None


def build(tmp_path: Path, *, fail: bool = False) -> tuple[app_module.AppContext, CountingTransport]:
    transport = CountingTransport(fail=fail)
    built = app_module.build_app(
        tmp_path / "data",
        tmp_path / "dest",
        driver_factory=lambda: ChromiumDriver(launcher=CountingLauncher(), transport=transport),
    )
    return built, transport


def test_heartbeat_captures_without_clicking(tmp_path: Path) -> None:
    built, transport = build(tmp_path)
    moment = datetime(2026, 12, 16, 20, 0, 30).astimezone()

    outcome = runner.run_once(
        tmp_path / "data",
        now=moment,
        heartbeat_hook=lambda: app_module.capture_once(built),
    )

    assert outcome == runner.OUTCOME_IDLE, "未启用计划时只做心跳"
    assert transport.captures >= 1, "心跳应采一帧"
    assert transport.clicks == 0, "心跳绝不允许触发点击（锚点红线之外再加一层）"
    log = (tmp_path / "data" / "logs" / "scheduler.log").read_text(encoding="utf-8")
    assert "heartbeat hook=ok" in log


def test_heartbeat_failure_is_recorded_once_without_retry(tmp_path: Path) -> None:
    built, transport = build(tmp_path, fail=True)
    moment = datetime(2026, 12, 16, 20, 0, 30).astimezone()

    outcome = runner.run_once(
        tmp_path / "data",
        now=moment,
        heartbeat_hook=lambda: app_module.capture_once(built),
    )

    assert outcome == runner.OUTCOME_IDLE
    assert transport.captures == 1, "失败不重试风暴：一次心跳只采集一次"
    log = (tmp_path / "data" / "logs" / "scheduler.log").read_text(encoding="utf-8")
    assert "heartbeat hook=capture_unusable" in log


def test_heartbeat_hook_exception_does_not_break_scheduler(tmp_path: Path) -> None:
    def boom() -> str:
        raise RuntimeError("hook bug")

    outcome = runner.run_once(
        tmp_path / "data",
        now=datetime(2026, 12, 16, 20, 0, 30).astimezone(),
        heartbeat_hook=boom,
    )
    assert outcome == runner.OUTCOME_IDLE
    log = (tmp_path / "data" / "logs" / "scheduler.log").read_text(encoding="utf-8")
    assert "heartbeat hook=error:RuntimeError" in log


def test_task_state_shows_already_done_and_blocked_reason(tmp_path: Path) -> None:
    """面板任务页取的字段：already_done 只认当天，blocked 必须带 reason。"""
    state_path = tmp_path / "data" / "task_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "date": "2026-12-16",
                "state": "blocked",
                "tasks": {
                    "mail": {"status": "already_done", "finished_at": "2026-12-16T06:30:00+08:00"},
                    "chest": {"status": "blocked", "reason": "anchor_unverified: mail_entry"},
                    "sign": {"status": "pending"},
                },
            }
        ),
        encoding="utf-8",
    )
    built = app_module.build_app(tmp_path / "data", tmp_path / "dest", driver_factory=None)
    server, _thread = serve_in_thread(built.panel, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/tasks")
        body = json.loads(conn.getresponse().read())
        conn.close()
        tasks = {item["id"]: item for item in body["tasks"]}
        assert tasks["mail"]["status"] == "already_done"
        assert tasks["chest"]["status"] == "blocked"
        assert "anchor_unverified" in tasks["chest"]["reason"]
    finally:
        server.shutdown()
        server.server_close()
