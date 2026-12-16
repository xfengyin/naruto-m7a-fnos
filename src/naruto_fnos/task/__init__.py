"""任务层：锚点注册表与三任务顺序执行器。"""

from __future__ import annotations

from naruto_fnos.task.anchors import (
    ANCHOR_IDS,
    Anchor,
    AnchorError,
    AnchorRegistry,
    UnverifiedAnchor,
    click_anchor,
)
from naruto_fnos.task.flow import TASK_ORDER, RoundResult, TaskFlow

__all__ = [
    "ANCHOR_IDS",
    "Anchor",
    "AnchorError",
    "AnchorRegistry",
    "RoundResult",
    "TASK_ORDER",
    "TaskFlow",
    "UnverifiedAnchor",
    "click_anchor",
]
