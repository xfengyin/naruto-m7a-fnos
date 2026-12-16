"""锚点测试：8 个定稿 ID、阶段限制、以及**未验证不得点击**的代码级红线。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from naruto_fnos.task import anchors


class RecordingDriver:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))


def test_default_registry_has_eight_unverified_anchors() -> None:
    registry = anchors.AnchorRegistry.default()
    assert set(registry.anchors) == set(anchors.ANCHOR_IDS)
    assert len(anchors.ANCHOR_IDS) == 8
    for anchor in registry.anchors.values():
        assert anchor.verified is False
        assert anchor.state == anchors.STATE_UNSET
    assert registry.to_dict()["verified_count"] == 0


def test_notice_close_is_forbidden() -> None:
    registry = anchors.AnchorRegistry.default()
    with pytest.raises(anchors.AnchorError):
        registry.register(anchors.Anchor("notice_close"))


def test_phase23_cannot_mark_verified() -> None:
    registry = anchors.AnchorRegistry.default()
    registry.set_prep("mail_entry", (0.1, 0.2, 0.05, 0.05))
    with pytest.raises(anchors.AnchorError):
        registry.register(anchors.Anchor("mail_entry", state="prep", verified=True))
    with pytest.raises(anchors.AnchorError):
        registry.mark_verified("mail_entry", evidence="e.json", stage="stage3")


def test_stage5_verified_requires_evidence_and_roi() -> None:
    registry = anchors.AnchorRegistry.default()
    with pytest.raises(anchors.AnchorError):
        registry.mark_verified("mail_entry", evidence="", stage=anchors.STAGE5)
    registry.set_prep("mail_entry", (0.1, 0.2, 0.05, 0.05))
    anchor = registry.mark_verified("mail_entry", evidence="e.json", stage=anchors.STAGE5)
    assert anchor.verified is True
    assert registry.to_dict()["verified_count"] == 1


def test_roi_must_be_normalized() -> None:
    registry = anchors.AnchorRegistry.default()
    with pytest.raises(anchors.AnchorError):
        registry.set_prep("mail_entry", (12.0, 0.2, 0.05, 0.05))


def test_click_anchor_rejects_unverified_and_audits(tmp_path: Path) -> None:
    registry = anchors.AnchorRegistry.default()
    registry.set_prep("mail_entry", (0.1, 0.2, 0.05, 0.05))
    driver = RecordingDriver()
    audit = tmp_path / "anchor-audit.log"

    with pytest.raises(anchors.UnverifiedAnchor):
        anchors.click_anchor(
            registry, "mail_entry", driver, content_rect=(0, 60, 1280, 460), audit_path=audit
        )

    assert driver.clicks == [], "被拒绝时绝不发送点击"
    lines = audit.read_text(encoding="utf-8").strip().splitlines()
    assert lines, "拒绝也要留审计"
    record = json.loads(lines[-1])
    assert record["result"] == "blocked"
    assert record["reason"] == "anchor_unverified"
    assert audit.stat().st_mode & 0o777 == 0o600


def test_click_anchor_allows_verified_and_logs_coordinates(tmp_path: Path) -> None:
    registry = anchors.AnchorRegistry.default()
    registry.set_prep("mail_entry", (0.25, 0.5, 0.1, 0.1))
    registry.mark_verified("mail_entry", evidence="evidence.json", stage=anchors.STAGE5)
    driver = RecordingDriver()
    audit = tmp_path / "anchor-audit.log"

    x, y = anchors.click_anchor(
        registry, "mail_entry", driver, content_rect=(0, 60, 1000, 400), audit_path=audit
    )
    assert driver.clicks == [(x, y)]
    assert (x, y) == (0 + int((0.25 + 0.05) * 1000), 60 + int((0.5 + 0.05) * 400))
    assert json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])["result"] == "ok"


def test_unknown_anchor_id_is_rejected(tmp_path: Path) -> None:
    registry = anchors.AnchorRegistry.default()
    with pytest.raises(anchors.AnchorError):
        registry.get("not_defined")
