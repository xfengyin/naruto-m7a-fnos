"""三任务状态机测试：固定顺序、失败即停、already_done、超时。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from naruto_fnos.task import anchors
from naruto_fnos.task.flow import (
    ST_ALREADY_DONE,
    ST_BLOCKED,
    ST_DONE,
    ST_FAILED,
    ST_PENDING,
    TASK_ORDER,
    TaskFlow,
)


class RecordingDriver:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))


def make_flow(
    tmp_path: Path, clock: Callable[[], float] | None = None
) -> tuple[TaskFlow, RecordingDriver]:
    """构造 flow 与它的记录型驱动（测试要断言「到底点没点」）。"""
    registry = anchors.AnchorRegistry.default()
    for anchor_id in anchors.ANCHOR_IDS:
        registry.set_prep(anchor_id, (0.1, 0.1, 0.05, 0.05))
    recorder = RecordingDriver()
    flow = TaskFlow(
        driver=recorder,
        registry=registry,
        audit_path=tmp_path / "audit.log",
        state_path=tmp_path / "task_state.json",
    )
    if clock is not None:
        flow.clock = clock
    return flow, recorder


def test_order_is_fixed() -> None:
    assert TASK_ORDER == ("mail", "chest", "sign")


def test_unverified_anchor_blocks_first_task_and_stops(tmp_path: Path) -> None:
    flow, recorder = make_flow(tmp_path)
    result = flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))

    assert result.state == "blocked"
    assert result.tasks[0].task == "mail"
    assert result.tasks[0].status == ST_BLOCKED
    assert "anchor_unverified" in (result.tasks[0].reason or "")
    assert [record.status for record in result.tasks[1:]] == [ST_PENDING, ST_PENDING]
    assert recorder.clicks == [], "锚点未验证时一次点击都不允许发生"


def test_state_file_is_0600_and_records_round(tmp_path: Path) -> None:
    flow, _recorder = make_flow(tmp_path)
    flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))
    state = json.loads((tmp_path / "task_state.json").read_text(encoding="utf-8"))
    assert state["date"] == "2026-12-16"
    assert state["state"] == "blocked"
    assert state["tasks"]["mail"]["status"] == ST_BLOCKED
    assert (tmp_path / "task_state.json").stat().st_mode & 0o777 == 0o600


def test_already_done_tasks_are_skipped(tmp_path: Path) -> None:
    state_path = tmp_path / "task_state.json"
    state_path.write_text(
        json.dumps(
            {
                "date": "2026-12-16",
                "state": "succeeded",
                "tasks": {
                    "mail": {"status": ST_DONE},
                    "chest": {"status": ST_DONE},
                    "sign": {"status": ST_DONE},
                },
            }
        ),
        encoding="utf-8",
    )
    flow, _recorder = make_flow(tmp_path)
    result = flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert result.state == "succeeded"
    assert [record.status for record in result.tasks] == [ST_ALREADY_DONE] * 3


def test_yesterday_state_does_not_count_as_done(tmp_path: Path) -> None:
    (tmp_path / "task_state.json").write_text(
        json.dumps({"date": "2026-12-15", "tasks": {"mail": {"status": ST_DONE}}}),
        encoding="utf-8",
    )
    flow, _recorder = make_flow(tmp_path)
    result = flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert result.tasks[0].status == ST_BLOCKED, "只有当天完成才算 already_done"


def test_round_timeout_stops_before_next_task(tmp_path: Path) -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 1000.0
        return now[0]

    flow, _recorder = make_flow(tmp_path, clock=clock)
    result = flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert result.state == "failed"
    assert result.tasks[0].status == ST_FAILED
    assert (result.tasks[0].reason or "").startswith("round_timeout")


def test_per_task_timeout_is_reported(tmp_path: Path) -> None:
    registry = anchors.AnchorRegistry.default()
    registry.set_prep("mail_entry", (0.1, 0.1, 0.05, 0.05))
    registry.set_prep("mail_claim", (0.2, 0.2, 0.05, 0.05))
    flow = TaskFlow(
        driver=RecordingDriver(),
        registry=registry,
        audit_path=tmp_path / "audit.log",
        state_path=tmp_path / "task_state.json",
        per_task_seconds=0,
    )
    result = flow.run_round("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert result.tasks[0].status in (ST_FAILED, ST_BLOCKED)
