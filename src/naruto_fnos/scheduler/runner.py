"""调度器：每分钟由应用用户 crontab 触发一次（从 spike 已验证实现迁移）。

行为契约（与 spike 一致）：

- 单实例：`run/scheduler.lock` 上的 flock，抢不到就记 busy 并退出 0。
- 同日去重：`schedule_state.json` 的 `last_run_date`。
- **错过不补跑**：只有 `HH:MM` 与 `daily_at` 严格相等时才执行。
- 失败注入：`simulate_fail=true` 记 blocked，且**不写** completions。
- 保留策略：日志 30 天、截图 14 天、日志+截图合计 ≤500MB。
- 心跳：每次被 cron 调用都写一行，便于区分「cron 没跑」与「跑了但没到点」。

真实三任务（邮箱 → 活跃宝箱 → 月签到/一乐拉面）由 task 层接入，本模块只负责
时序、去重、锁、保留与记录；阶段 3 的占位执行体明确标注 `real_tasks: False`。
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

APPNAME = "com.naruto.fnos"

LOG_RETENTION_DAYS = 30
SCREENSHOT_RETENTION_DAYS = 14
TOTAL_LIMIT_BYTES = 500 * 1024 * 1024

# 清理时必须跳过的文件：审计日志与状态文件不是「可丢的日志」，删了就无法复核。
PROTECTED_NAMES: frozenset[str] = frozenset(
    {
        "anchor-audit.log",
        "run-audit.log",
        "task_state.json",
        "schedule_state.json",
        "completions.json",
        "install_state.json",
        "auth.json",
        "initial_password.txt",
        "admin_confirm.txt",
    }
)


def is_protected(path: Path) -> bool:
    """审计日志、状态文件与 secret 永不参与清理。"""
    return (
        path.name in PROTECTED_NAMES
        or path.name.startswith("anchor-audit")
        or path.name.startswith("run-audit")
    )


OUTCOME_SKIPPED_BUSY = "busy"
OUTCOME_IDLE = "idle"
OUTCOME_NOT_TIME = "not_time"
OUTCOME_ALREADY_RAN = "already_ran_today"
OUTCOME_DONE = "done"
OUTCOME_BLOCKED = "blocked"


def default_data_dir() -> Path:
    """数据目录：优先环境变量，便于测试与 FPK 环境注入。"""
    return Path(
        os.environ.get("NARUTO_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or f"/vol1/@appdata/{APPNAME}"
    )


@dataclass(frozen=True)
class Paths:
    """调度器用到的全部路径（集中定义，避免生产/读取路径对不上）。"""

    data: Path

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    @property
    def run(self) -> Path:
        return self.data / "run"

    @property
    def screenshots(self) -> Path:
        return self.data / "screenshots"

    @property
    def schedule(self) -> Path:
        return self.data / "schedule.json"

    @property
    def state(self) -> Path:
        return self.data / "schedule_state.json"

    @property
    def task_state(self) -> Path:
        return self.data / "task_state.json"

    @property
    def completions(self) -> Path:
        return self.data / "completions.json"

    @property
    def heartbeat(self) -> Path:
        return self.logs / "scheduler-heartbeat.log"

    @property
    def run_log(self) -> Path:
        return self.logs / "scheduler.log"

    @property
    def lock(self) -> Path:
        return self.run / "scheduler.lock"


def ensure_dirs(paths: Paths) -> None:
    """建目录并收紧为 0700。"""
    for path in (paths.data, paths.logs, paths.run, paths.screenshots):
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def append_line(path: Path, line: str) -> None:
    """追加一行日志（0600）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def read_json(path: Path, default: Any) -> Any:
    """读 JSON；缺失或坏掉返回默认值。"""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(path: Path, payload: Any) -> None:
    """原子写 JSON（0600）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def prune_retention(paths: Paths, *, now_ts: float | None = None) -> list[str]:
    """日志 30 天、截图 14 天、合计 ≤500MB。返回被删除的文件名。"""
    removed: list[str] = []
    current = now_ts if now_ts is not None else datetime.now().timestamp()
    rules = [(paths.logs, LOG_RETENTION_DAYS), (paths.screenshots, SCREENSHOT_RETENTION_DAYS)]

    for base, days in rules:
        if not base.is_dir():
            continue
        for path in base.iterdir():
            if not path.is_file() or is_protected(path):
                continue
            try:
                if current - path.stat().st_mtime > days * 86400:
                    path.unlink()
                    removed.append(path.name)
            except OSError:
                continue

    files: list[tuple[float, int, Path]] = []
    for base in (paths.screenshots, paths.logs):
        if not base.is_dir():
            continue
        for path in base.iterdir():
            if not path.is_file() or is_protected(path):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append((stat.st_mtime, stat.st_size, path))

    total = sum(item[1] for item in files)
    if total > TOTAL_LIMIT_BYTES:
        # 超限时先删旧截图、再删旧日志（同一目录内按 mtime 从旧到新）。
        for base in (paths.screenshots, paths.logs):
            candidates = sorted(
                (item for item in files if item[2].parent == base), key=lambda item: item[0]
            )
            for _mtime, size, path in candidates:
                if total <= TOTAL_LIMIT_BYTES:
                    break
                try:
                    path.unlink()
                    removed.append(path.name)
                    total -= size
                except OSError:
                    continue
    return removed


def run_once(
    data_dir: Path | None = None,
    *,
    now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    heartbeat_hook: Callable[[], str] | None = None,
) -> str:
    """执行一次调度 tick，返回结果枚举字符串。"""
    paths = Paths(data_dir or default_data_dir())
    ensure_dirs(paths)

    moment = (
        now if now is not None else (clock() if clock is not None else datetime.now().astimezone())
    )
    stamp = moment.isoformat(timespec="seconds")
    append_line(paths.heartbeat, f"{stamp} tick")
    if heartbeat_hook is not None:
        # 心跳只做「检查状态 + 必要时采一帧」这类轻量动作；失败记一行，不重试风暴。
        try:
            observed = heartbeat_hook()
        except Exception as exc:  # noqa: BLE001 - 心跳异常不得影响调度主流程
            observed = f"error:{type(exc).__name__}"
        append_line(paths.run_log, f"{stamp} heartbeat hook={observed}")

    lock_fd = os.open(paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            append_line(paths.run_log, f"{stamp} skip busy (another scheduler instance)")
            return OUTCOME_SKIPPED_BUSY

        removed = prune_retention(paths, now_ts=moment.timestamp())
        if removed:
            append_line(paths.run_log, f"{stamp} retention removed={','.join(removed)}")

        schedule = read_json(paths.schedule, None)
        if not isinstance(schedule, dict) or not schedule.get("enabled"):
            return OUTCOME_IDLE

        target = schedule.get("daily_at")
        if not isinstance(target, str) or moment.strftime("%H:%M") != target:
            # 错过不补跑：只在到点的那一分钟触发。
            return OUTCOME_NOT_TIME

        today = moment.strftime("%Y-%m-%d")
        state = read_json(paths.state, None)
        if not isinstance(state, dict):
            state = {}
        if state.get("last_run_date") == today:
            append_line(paths.run_log, f"{stamp} skip already_ran_today date={today}")
            return OUTCOME_ALREADY_RAN

        task_state = read_json(paths.task_state, None)
        if not isinstance(task_state, dict):
            task_state = {}

        if bool(schedule.get("simulate_fail")):
            task_state["spike_task"] = {
                "date": today,
                "spike": True,
                "started_at": stamp,
                "status": "blocked",
                "finished_at": stamp,
                "reason": "simulate_fail (failure injection; no completion record)",
            }
            write_json(paths.task_state, task_state)
            state.update(
                {"last_run_date": today, "last_status": OUTCOME_BLOCKED, "last_finished_at": stamp}
            )
            write_json(paths.state, state)
            append_line(
                paths.run_log,
                f"{stamp} run date={today} result=blocked reason=simulate_fail completed=no",
            )
            return OUTCOME_BLOCKED

        task_state["spike_task"] = {
            "date": today,
            "spike": True,
            "started_at": stamp,
            "status": "done",
            "finished_at": stamp,
            "tasks": ["spike_placeholder"],
            "real_tasks": False,
        }
        write_json(paths.task_state, task_state)

        completions = read_json(paths.completions, None)
        if not isinstance(completions, list):
            completions = []
        completions.append(
            {
                "date": today,
                "finished_at": stamp,
                "tasks": ["spike_placeholder"],
                "real_tasks": False,
            }
        )
        write_json(paths.completions, completions)

        state.update(
            {"last_run_date": today, "last_status": OUTCOME_DONE, "last_finished_at": stamp}
        )
        write_json(paths.state, state)
        append_line(
            paths.run_log,
            f"{stamp} run date={today} result=done tasks=spike_placeholder completed=yes",
        )
        return OUTCOME_DONE
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def main() -> int:
    """cron 入口：退出码永远 0，异常不外抛（避免 cron 邮件风暴）。"""
    from naruto_fnos.scheduler import heartbeat_client

    try:
        run_once(heartbeat_hook=lambda: heartbeat_client.ping())
    except Exception as exc:  # noqa: BLE001 - cron 入口必须吞掉异常，但记录原因
        paths = Paths(default_data_dir())
        append_line(paths.run_log, f"scheduler error: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
