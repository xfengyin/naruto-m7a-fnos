"""把三任务状态机接到调度执行：层不可用就不跑，跑一轮失败即停。

职责边界：

- 调度器（`runner.run_once`）负责「到点、去重、锁、保留」；
- 本模块负责「能不能跑 + 跑完记什么」：会话层 `blocked` 直接不跑并记原因；
- 真正的点击由 `TaskFlow` 负责，未验证锚点会被红线拒绝（预期 blocked）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from naruto_fnos.session.layers import SessionManager
from naruto_fnos.task.flow import ST_BLOCKED, RoundResult, TaskFlow

EXEC_BLOCKED = "blocked"
EXEC_RAN = "ran"


@dataclass
class RoundExecutor:
    """一轮执行的入口。"""

    session: SessionManager
    flow: TaskFlow
    now: Callable[[], str] = lambda: datetime.now().astimezone().isoformat(timespec="seconds")

    def run(
        self, today: str, *, content_rect: tuple[int, int, int, int]
    ) -> tuple[str, RoundResult | None]:
        """返回 (结论, 轮结果)；层 blocked 时结论为 blocked 且不进入任务流程。"""
        if self.session.any_blocked():
            return EXEC_BLOCKED, None
        hint = self.session.rescan_hint()
        if hint is not None:
            # 任一层过期/登出：不跑，等用户重新登录（不补跑、不代点）。
            return EXEC_BLOCKED, None
        result = self.flow.run_round(today, content_rect=content_rect)
        if result.state == ST_BLOCKED:
            return EXEC_BLOCKED, result
        return EXEC_RAN, result
