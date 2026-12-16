"""保留策略测试：清理不得误删审计日志与状态文件。"""

from __future__ import annotations

import os
import time
from pathlib import Path

from naruto_fnos.scheduler import runner


def aged(path: Path, days: int) -> None:
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def test_audit_and_state_files_survive_age_pruning(tmp_path: Path) -> None:
    paths = runner.Paths(tmp_path)
    runner.ensure_dirs(paths)
    audit = paths.logs / "anchor-audit.log"
    audit.write_text('{"anchor":"mail_entry"}\n', encoding="utf-8")
    state = paths.logs / "task_state.json"
    state.write_text("{}\n", encoding="utf-8")
    stale = paths.logs / "old-scheduler.log"
    stale.write_text("old\n", encoding="utf-8")
    for item in (audit, state, stale):
        aged(item, runner.LOG_RETENTION_DAYS + 5)

    removed = runner.prune_retention(paths, now_ts=time.time())

    assert "old-scheduler.log" in removed, "普通旧日志应被清理"
    assert audit.exists(), "审计日志不得被清理（要能复核锚点拒绝记录）"
    assert state.exists(), "状态文件不得被清理（already_done 依赖它）"


def test_protected_names_cover_secrets(tmp_path: Path) -> None:
    for name in ("auth.json", "initial_password.txt", "admin_confirm.txt", "install_state.json"):
        assert runner.is_protected(Path("/x") / name) is True
    assert runner.is_protected(Path("/x") / "scheduler.log") is False
    assert runner.is_protected(Path("/x") / "anchor-audit-20261216.log") is True


def test_screenshots_still_pruned_by_age(tmp_path: Path) -> None:
    paths = runner.Paths(tmp_path)
    runner.ensure_dirs(paths)
    shot = paths.screenshots / "run.png"
    shot.write_bytes(b"png")
    aged(shot, runner.SCREENSHOT_RETENTION_DAYS + 1)

    removed = runner.prune_retention(paths, now_ts=time.time())
    assert "run.png" in removed
