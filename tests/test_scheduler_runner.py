"""调度器测试：到点触发、同日去重、错过不补跑、失败注入、保留策略。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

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
