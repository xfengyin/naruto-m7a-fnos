"""调度器测试：到点触发、同日去重、错过不补跑、失败注入、保留策略。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from naruto_fnos.scheduler import runner


def configure(data_dir: Path, **schedule: object) -> None:
    payload = {"enabled": True, "daily_at": "20:00", "simulate_fail": False}
    payload.update(schedule)
    (data_dir / "schedule.json").write_text(json.dumps(payload), encoding="utf-8")


def at(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 16, hour, minute, 30).astimezone()


def test_idle_without_schedule(tmp_path: Path) -> None:
    assert runner.run_once(tmp_path, now=at(20, 0)) == runner.OUTCOME_IDLE
    assert (tmp_path / "logs" / "scheduler-heartbeat.log").is_file(), "每次调用都要写心跳"


def test_not_time_does_not_run(tmp_path: Path) -> None:
    configure(tmp_path)
    assert runner.run_once(tmp_path, now=at(19, 59)) == runner.OUTCOME_NOT_TIME
    assert not (tmp_path / "completions.json").exists()


def test_runs_at_daily_at_and_records_completion(tmp_path: Path) -> None:
    configure(tmp_path)
    assert runner.run_once(tmp_path, now=at(20, 0)) == runner.OUTCOME_DONE

    completions = json.loads((tmp_path / "completions.json").read_text(encoding="utf-8"))
    assert len(completions) == 1
    assert completions[0]["date"] == "2026-12-16"
    assert completions[0]["real_tasks"] is False

    state = json.loads((tmp_path / "schedule_state.json").read_text(encoding="utf-8"))
    assert state["last_run_date"] == "2026-12-16"
    assert state["last_status"] == "done"


def test_second_run_same_day_is_skipped(tmp_path: Path) -> None:
    configure(tmp_path)
    assert runner.run_once(tmp_path, now=at(20, 0)) == runner.OUTCOME_DONE
    assert runner.run_once(tmp_path, now=at(20, 0)) == runner.OUTCOME_ALREADY_RAN

    completions = json.loads((tmp_path / "completions.json").read_text(encoding="utf-8"))
    assert len(completions) == 1
    run_log = (tmp_path / "logs" / "scheduler.log").read_text(encoding="utf-8")
    assert "already_ran_today" in run_log


def test_missed_schedule_is_not_caught_up(tmp_path: Path) -> None:
    """错过不补跑：20:05 才跑到（例如机器休眠后恢复）不得执行。"""
    configure(tmp_path, daily_at="20:00")
    assert runner.run_once(tmp_path, now=at(20, 5)) == runner.OUTCOME_NOT_TIME
    assert not (tmp_path / "completions.json").exists()


def test_simulate_fail_records_blocked_without_completion(tmp_path: Path) -> None:
    configure(tmp_path, simulate_fail=True)
    assert runner.run_once(tmp_path, now=at(20, 0)) == runner.OUTCOME_BLOCKED

    task_state = json.loads((tmp_path / "task_state.json").read_text(encoding="utf-8"))
    assert task_state["spike_task"]["status"] == "blocked"
    assert not (tmp_path / "completions.json").exists(), "失败注入不得写完成记录"


def test_retention_prunes_old_logs(tmp_path: Path) -> None:
    configure(tmp_path, enabled=False)
    logs = tmp_path / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stale = logs / "old-run.log"
    stale.write_text("old\n", encoding="utf-8")
    old = time.time() - (runner.LOG_RETENTION_DAYS + 1) * 86400
    os.utime(stale, (old, old))

    fresh = logs / "scheduler.log"
    fresh.write_text("fresh\n", encoding="utf-8")

    runner.run_once(tmp_path, now=at(20, 0))

    assert not stale.exists(), "超过 30 天的日志应被清理"
    assert fresh.exists(), "新鲜日志不得被清理"


def test_state_and_completion_files_are_0600(tmp_path: Path) -> None:
    configure(tmp_path)
    runner.run_once(tmp_path, now=at(20, 0))
    for name in ("schedule_state.json", "completions.json", "task_state.json"):
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o600, name


def test_capacity_pruning_deletes_screenshots_before_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超限先删旧截图、再删旧日志（群目标里的清理顺序）。"""
    paths = runner.Paths(tmp_path)
    runner.ensure_dirs(paths)
    shot = paths.screenshots / "old-shot.png"
    shot.write_bytes(b"x" * 1000)
    log = paths.logs / "scheduler.log"
    log.write_text("y" * 1000, encoding="utf-8")

    monkeypatch.setattr(runner, "TOTAL_LIMIT_BYTES", 1200)
    removed = runner.prune_retention(paths, now_ts=time.time())

    assert "old-shot.png" in removed, "先删截图"
    assert log.exists(), "删完截图已回到上限内，日志应保留"


def test_capacity_pruning_falls_back_to_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = runner.Paths(tmp_path)
    runner.ensure_dirs(paths)
    old_log = paths.logs / "very-old.log"
    old_log.write_text("z" * 5000, encoding="utf-8")
    fresh = paths.logs / "scheduler.log"
    fresh.write_text("ok\n", encoding="utf-8")

    monkeypatch.setattr(runner, "TOTAL_LIMIT_BYTES", 3000)
    removed = runner.prune_retention(paths, now_ts=time.time())

    assert "very-old.log" in removed, "截图删完仍超限时才动日志，且从最旧开始"
    assert fresh.exists()
