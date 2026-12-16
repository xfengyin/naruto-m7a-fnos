"""三任务固定顺序状态机：邮箱 → 活跃宝箱 → 月签到/一乐拉面。

规则（群目标 + 契约）：

- 顺序固定，不并发、不跳步；
- 失败即停：任一任务 failed/blocked，本轮立即结束，**不重试、不进入下一个任务**；
- `already_done`：当日已完成的任务跳过（记 already_done，不重复点）；
- 单任务 ≤10 分钟、整轮 ≤30 分钟（超时记 failed/blocked 并停）；
- 因为锚点尚未 verified，点击会被 `click_anchor()` 红线拒绝 → 记 blocked，
  这是**预期行为**，不允许为了「跑通」去改 verified。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from naruto_fnos.driver.chromium import CaptureUnusable
from naruto_fnos.task.anchors import (
    AnchorRegistry,
    ClickTarget,
    UnverifiedAnchor,
    click_anchor,
)

TASK_ORDER: tuple[str, ...] = ("mail", "chest", "sign")
TASK_TITLES: dict[str, str] = {
    "mail": "邮箱",
    "chest": "活跃宝箱",
    "sign": "月签到/一乐拉面",
}

# 每个任务依次点击的锚点（随阶段 5 采集回填后才可能真正点下去）。
TASK_ANCHORS: dict[str, tuple[str, ...]] = {
    "mail": ("mail_entry", "mail_claim"),
    "chest": ("chest_entry", "chest_claim"),
    "sign": ("sign_entry", "sign_claim", "ramen_entry", "ramen_claim"),
}

ST_PENDING = "pending"
ST_RUNNING = "running"
ST_DONE = "done"
ST_ALREADY_DONE = "already_done"
ST_FAILED = "failed"
ST_BLOCKED = "blocked"

PER_TASK_SECONDS = 600
ROUND_SECONDS = 1800

ROUND_IDLE = "idle"
ROUND_RUNNING = "running"
ROUND_SUCCEEDED = "succeeded"
ROUND_FAILED = "failed"
ROUND_BLOCKED = "blocked"


@dataclass
class TaskRecord:
    """单个任务的执行结果。"""

    task: str
    status: str = ST_PENDING
    reason: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        """面板/状态文件结构。"""
        return {
            "status": self.status,
            "reason": self.reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass
class RoundResult:
    """一轮的结果。"""

    state: str
    started_at: str
    finished_at: str
    tasks: list[TaskRecord] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """落盘结构。"""
        return {
            "state": self.state,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "tasks": {record.task: record.as_dict() for record in self.tasks},
        }


@dataclass
class TaskFlow:
    """三任务顺序执行器（驱动、锚点、审计日志都可注入，便于测试）。"""

    driver: ClickTarget
    registry: AnchorRegistry
    audit_path: Path
    state_path: Path
    clock: Callable[[], float] = time.time
    now: Callable[[], str] = lambda: datetime.now().astimezone().isoformat(timespec="seconds")
    per_task_seconds: int = PER_TASK_SECONDS
    round_seconds: int = ROUND_SECONDS
    clicks: int = 0
    # 任务开始时回调（task id），结束时回调 None —— 面板据此显示 running/current_task。
    progress: Callable[[str | None], None] | None = None

    def load_state(self) -> dict[str, object]:
        """读状态文件；坏掉按空处理。"""
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def already_done(self, task: str, today: str) -> bool:
        """当日该任务是否已完成（只认 done / already_done）。"""
        state = self.load_state()
        tasks = state.get("tasks")
        if not isinstance(tasks, dict):
            return False
        record = tasks.get(task)
        if not isinstance(record, dict):
            return False
        return state.get("date") == today and record.get("status") in (ST_DONE, ST_ALREADY_DONE)

    def run_round(self, today: str, *, content_rect: tuple[int, int, int, int]) -> RoundResult:
        """执行一轮；失败/阻塞立即停止，不重试、不跳步。"""
        started_ts = self.clock()
        started_at = self.now()
        self.clicks = 0
        # 先按固定顺序建好三条记录：中途停下时，后面的任务保持 pending 便于面板展示。
        records = [TaskRecord(task=task) for task in TASK_ORDER]
        round_state = ROUND_SUCCEEDED

        for record in records:
            task = record.task
            if self.clock() - started_ts > self.round_seconds:
                record.status = ST_FAILED
                record.reason = "round_timeout"
                record.finished_at = self.now()
                round_state = ROUND_FAILED
                break
            if self.already_done(task, today):
                record.status = ST_ALREADY_DONE
                record.reason = "already_ran_today"
                record.finished_at = self.now()
                continue

            record.status = ST_RUNNING
            record.started_at = self.now()
            if self.progress is not None:
                self.progress(task)
            try:
                self._run_task(task, today, content_rect, started_ts)
            except UnverifiedAnchor as exc:
                record.status = ST_BLOCKED
                record.reason = f"anchor_unverified: {exc}"
                record.finished_at = self.now()
                round_state = ROUND_BLOCKED
                break
            except CaptureUnusable as exc:
                record.status = ST_BLOCKED
                record.reason = f"capture_unusable: {exc}"
                record.finished_at = self.now()
                round_state = ROUND_BLOCKED
                break
            except RoundTimeout as exc:
                record.status = ST_FAILED
                record.reason = f"round_timeout: {exc}"
                record.finished_at = self.now()
                round_state = ROUND_FAILED
                break
            except TaskTimeout as exc:
                record.status = ST_FAILED
                record.reason = f"task_timeout: {exc}"
                record.finished_at = self.now()
                round_state = ROUND_FAILED
                break
            except Exception as exc:  # noqa: BLE001 - 失败即停，且要如实记原因
                record.status = ST_FAILED
                record.reason = f"{type(exc).__name__}: {exc}"
                record.finished_at = self.now()
                round_state = ROUND_FAILED
                break
            record.status = ST_DONE
            record.finished_at = self.now()

        if self.progress is not None:
            self.progress(None)
        result = RoundResult(
            state=round_state,
            started_at=started_at,
            finished_at=self.now(),
            tasks=records,
        )
        self._persist(today, result)
        return result

    def _run_task(
        self,
        task: str,
        today: str,
        content_rect: tuple[int, int, int, int],
        round_started: float,
    ) -> None:
        task_started = self.clock()
        for anchor_id in TASK_ANCHORS[task]:
            if self.clock() - round_started > self.round_seconds:
                raise RoundTimeout("本轮超过整轮上限")
            if self.clock() - task_started > self.per_task_seconds:
                raise TaskTimeout(f"{task} 超过 {self.per_task_seconds} 秒")
            click_anchor(
                self.registry,
                anchor_id,
                self.driver,
                content_rect=content_rect,
                audit_path=self.audit_path,
            )
            self.clicks += 1
        del today  # 任务完成标记由 _persist 统一写

    def _persist(self, today: str, result: RoundResult) -> None:
        """写入状态文件（0600，原子替换）。"""
        payload = {"date": today, **result.as_dict()}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f".{self.state_path.name}.{__import__('os').getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.state_path)


class TaskTimeout(RuntimeError):
    """单任务超时（>10 分钟）。"""


class RoundTimeout(RuntimeError):
    """整轮超时（>30 分钟）。"""
