"""锚点注册表与**点击红线**。

阶段 2/3 只允许 `unset` / `prep`，`verified` 只能由阶段 5 实机采集回填（带 evidence）。
红线是**代码级**的：`click_anchor()` 在入口就拒绝 `verified != true` 的锚点并写审计日志，
不依赖调用方自觉。`notice_close` 不入库（S9 公告一律停止、零点击）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

ANCHOR_IDS: tuple[str, ...] = (
    "mail_entry",
    "mail_claim",
    "chest_entry",
    "chest_claim",
    "sign_entry",
    "sign_claim",
    "ramen_entry",
    "ramen_claim",
)

FORBIDDEN_ANCHOR_IDS: tuple[str, ...] = ("notice_close",)

STATE_UNSET = "unset"
STATE_PREP = "prep"
STATE_VERIFIED = "verified"
STATE_REJECTED = "rejected"

ALLOWED_STATES_PHASE23: tuple[str, ...] = (STATE_UNSET, STATE_PREP)
ALL_STATES: tuple[str, ...] = (STATE_UNSET, STATE_PREP, STATE_VERIFIED, STATE_REJECTED)

STAGE5 = "stage5"


class AnchorError(ValueError):
    """锚点定义/状态非法。"""


class UnverifiedAnchor(RuntimeError):
    """锚点未通过阶段 5 验证，禁止用于点击。"""


class ClickTarget(Protocol):
    """最小点击能力（由驱动层实现）。"""

    def click(self, x: int, y: int) -> None: ...


@dataclass
class Anchor:
    """一个锚点：normalized ROI（相对 content_rect 的 0-1 四元组）。"""

    anchor_id: str
    state: str = STATE_UNSET
    roi: tuple[float, float, float, float] | None = None
    roi_kind: str = "content"
    verified: bool = False
    verified_at: str | None = None
    evidence: str | None = None

    def as_dict(self) -> dict[str, object]:
        """注册表落盘/接口结构。"""
        return {
            "id": self.anchor_id,
            "state": self.state,
            "roi_kind": self.roi_kind,
            "roi": list(self.roi) if self.roi else None,
            "verified": self.verified,
            "verified_at": self.verified_at,
            "evidence": self.evidence,
        }

    def center(self, content_rect: tuple[int, int, int, int]) -> tuple[int, int]:
        """按当次内容区换算成像素中心点（ROI 是相对值，禁止整图坐标）。"""
        if self.roi is None:
            raise AnchorError(f"{self.anchor_id} 没有 ROI，无法换算坐标")
        origin_x, origin_y, width, height = content_rect
        u, v, w, h = self.roi
        x = origin_x + int((u + w / 2) * width)
        y = origin_y + int((v + h / 2) * height)
        return x, y


@dataclass
class AnchorRegistry:
    """锚点集合；写入受阶段规则约束。"""

    anchors: dict[str, Anchor] = field(default_factory=dict)

    @classmethod
    def default(cls) -> AnchorRegistry:
        """8 个定稿 ID，全部 `unset`、`verified=false`。"""
        return cls({anchor_id: Anchor(anchor_id) for anchor_id in ANCHOR_IDS})

    def get(self, anchor_id: str) -> Anchor:
        """取锚点；未知 ID 直接报错。"""
        try:
            return self.anchors[anchor_id]
        except KeyError as exc:
            raise AnchorError(f"未注册的锚点：{anchor_id}") from exc

    def register(self, anchor: Anchor) -> None:
        """注册锚点：禁止 `notice_close`，阶段 2/3 禁止 verified。"""
        if anchor.anchor_id in FORBIDDEN_ANCHOR_IDS:
            raise AnchorError(f"{anchor.anchor_id} 不得进入锚点注册表")
        if anchor.anchor_id not in ANCHOR_IDS:
            raise AnchorError(f"未定稿的锚点 ID：{anchor.anchor_id}")
        if anchor.state not in ALL_STATES:
            raise AnchorError(f"未知锚点状态：{anchor.state}")
        if anchor.state in ALLOWED_STATES_PHASE23 and anchor.verified:
            raise AnchorError("阶段 2/3 不允许 verified=true")
        self.anchors[anchor.anchor_id] = anchor

    def set_prep(
        self, anchor_id: str, roi: tuple[float, float, float, float]
    ) -> Anchor:
        """标成 prep 候选（仍未验证，不得用于点击）。"""
        anchor = self.get(anchor_id)
        self._validate_roi(roi)
        anchor.state = STATE_PREP
        anchor.roi = roi
        anchor.verified = False
        return anchor

    def mark_verified(self, anchor_id: str, *, evidence: str, stage: str) -> Anchor:
        """只有阶段 5 采集回填才能置 verified；必须带 evidence 路径。"""
        if stage != STAGE5:
            raise AnchorError("verified 只能由阶段 5 实机采集回填")
        if not evidence:
            raise AnchorError("verified 必须带 evidence 路径")
        anchor = self.get(anchor_id)
        if anchor.roi is None:
            raise AnchorError("没有 ROI 的锚点不能被标记为 verified")
        anchor.state = STATE_VERIFIED
        anchor.verified = True
        anchor.verified_at = datetime.now().astimezone().isoformat(timespec="seconds")
        anchor.evidence = evidence
        return anchor

    def to_dict(self) -> dict[str, object]:
        """落盘结构（schema_version=1）。"""
        anchors = [anchor.as_dict() for anchor in self.anchors.values()]
        return {
            "schema_version": 1,
            "verified_count": sum(1 for a in self.anchors.values() if a.verified),
            "anchors": anchors,
        }

    @staticmethod
    def _validate_roi(roi: tuple[float, float, float, float]) -> None:
        if len(roi) != 4:
            raise AnchorError("ROI 必须是 [u,v,w,h] 四元组")
        for value in roi:
            if not 0.0 <= float(value) <= 1.0:
                raise AnchorError(f"ROI 必须归一化到 0-1：{roi}")


def append_audit(path: Path, payload: dict[str, object]) -> None:
    """审计日志（0600，只记锚点 id 与结果，不记画面/账号）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def click_anchor(
    registry: AnchorRegistry,
    anchor_id: str,
    driver: ClickTarget,
    *,
    content_rect: tuple[int, int, int, int],
    audit_path: Path,
) -> tuple[int, int]:
    """点击一个锚点：未验证直接在入口拒绝，并写审计日志。"""
    anchor = registry.get(anchor_id)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    if not anchor.verified:
        append_audit(
            audit_path,
            {
                "ts": stamp,
                "anchor": anchor_id,
                "action": "click",
                "result": "blocked",
                "reason": "anchor_unverified",
                "state": anchor.state,
            },
        )
        raise UnverifiedAnchor(f"锚点 {anchor_id} 未通过阶段 5 验证，禁止点击")
    x, y = anchor.center(content_rect)
    driver.click(x, y)
    append_audit(
        audit_path,
        {"ts": stamp, "anchor": anchor_id, "action": "click", "result": "ok", "x": x, "y": y},
    )
    return x, y
