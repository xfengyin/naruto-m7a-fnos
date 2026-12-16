"""执行器测试：层不可用不跑、失败即停、单实例与 already_done 语义。"""

from __future__ import annotations

import json
from pathlib import Path

from naruto_fnos.scheduler.executor import EXEC_BLOCKED, EXEC_RAN, RoundExecutor
from naruto_fnos.session import layers
from naruto_fnos.task import anchors
from naruto_fnos.task.flow import ST_ALREADY_DONE, ST_BLOCKED, ST_DONE, TaskFlow


class ClickRecorder:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))


def build(tmp_path: Path) -> tuple[RoundExecutor, ClickRecorder, TaskFlow]:
    registry = anchors.AnchorRegistry.default()
    for anchor_id in anchors.ANCHOR_IDS:
        registry.set_prep(anchor_id, (0.1, 0.1, 0.05, 0.05))
    recorder = ClickRecorder()
    flow = TaskFlow(
        driver=recorder,
        registry=registry,
        audit_path=tmp_path / "anchor-audit.log",
        state_path=tmp_path / "task_state.json",
    )
    session = layers.SessionManager()
    session.set_start(layers.ready(now="2026-12-16T12:00:00+08:00"))
    session.set_game(layers.ready(now="2026-12-16T12:00:00+08:00"))
    return RoundExecutor(session=session, flow=flow), recorder, flow


def test_blocked_layer_prevents_round(tmp_path: Path) -> None:
    executor, recorder, _flow = build(tmp_path)
    executor.session.set_game(layers.blocked(layers.REASON_SECURITY_EVENT))

    verdict, result = executor.run("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert verdict == EXEC_BLOCKED
    assert result is None, "层 blocked 时连任务流程都不进"
    assert recorder.clicks == []


def test_expired_layer_prevents_round(tmp_path: Path) -> None:
    executor, recorder, _flow = build(tmp_path)
    executor.session.set_start(layers.expired())

    verdict, result = executor.run("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert verdict == EXEC_BLOCKED
    assert result is None
    assert recorder.clicks == [], "过期要用户重扫，绝不代点"


def test_ready_layers_run_flow_but_anchor_red_line_blocks(tmp_path: Path) -> None:
    executor, recorder, _flow = build(tmp_path)
    verdict, result = executor.run("2026-12-16", content_rect=(0, 60, 1280, 460))

    assert result is not None
    assert result.tasks[0].status == ST_BLOCKED
    assert verdict == EXEC_BLOCKED, "锚点未验证导致 blocked，按结论如实上报"
    assert recorder.clicks == []


def test_already_done_round_is_succeeded_without_clicks(tmp_path: Path) -> None:
    executor, recorder, _flow = build(tmp_path)
    (tmp_path / "task_state.json").write_text(
        json.dumps(
            {
                "date": "2026-12-16",
                "tasks": {
                    "mail": {"status": ST_DONE},
                    "chest": {"status": ST_DONE},
                    "sign": {"status": ST_DONE},
                },
            }
        ),
        encoding="utf-8",
    )
    verdict, result = executor.run("2026-12-16", content_rect=(0, 60, 1280, 460))
    assert result is not None
    assert [record.status for record in result.tasks] == [ST_ALREADY_DONE] * 3
    assert verdict == EXEC_RAN
    assert recorder.clicks == []
