"""锚点回填工具：命中率/冷启动偏差/伪造证据的判定，以及默认 dry-run。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from naruto_fnos.task import anchors, backfill

RECT = (0, 60, 1280, 460)
ROI = (0.10, 0.10, 0.08, 0.08)
# ROI 在像素空间的中心附近（content_rect 原点 0,60）：u=0.1 → x≈128, v=0.1 → y≈60+46
CENTER = (128, 106)


def make_session(
    tmp_path: Path,
    *,
    cold_starts: int = 3,
    frames_per_cold: int = 4,
    center: tuple[int, int] = CENTER,
    hits: int | None = None,
    drift: tuple[int, int] = (0, 0),
) -> tuple[Path, Path]:
    """构造一个采集会话；`hits` 可把前若干帧的检测挪出 ROI 以压低命中率。"""
    session = tmp_path / "session"
    session.mkdir(parents=True, exist_ok=True)
    frames = []
    index = 0
    total = cold_starts * frames_per_cold
    for cold in range(1, cold_starts + 1):
        for _ in range(frames_per_cold):
            index += 1
            rel = f"c{cold}/{index:03d}.bin"
            path = session / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"frame-{index}".encode())
            cx = center[0] + drift[0]
            cy = center[1] + drift[1]
            if hits is not None and index > hits:
                cx, cy = cx + 400, cy + 200  # 移出 ROI
            frames.append(
                {
                    "path": rel,
                    "sha256": backfill.sha256_file(path),
                    "cold_start": cold,
                    "detections": {"mail_entry": [cx - 10, cy - 10, 20, 20]},
                }
            )
    assert index == total
    (session / "session.json").write_text(
        json.dumps({"content_rect": list(RECT), "frames": frames}), encoding="utf-8"
    )
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({"mail_entry": list(ROI)}), encoding="utf-8")
    return session, candidates


def run_cli(session: Path, candidates: Path, *extra: str) -> int:
    return backfill.main(
        ["--session", str(session), "--candidates", str(candidates), "--json", *extra]
    )


def test_good_session_all_accepted_and_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session, candidates = make_session(tmp_path)
    code = run_cli(session, candidates)

    assert code == 0
    out = capsys.readouterr()
    payload = json.loads(out.out.strip().splitlines()[0])
    entry = payload["anchors"][0]
    assert entry["anchor_id"] == "mail_entry"
    assert entry["accepted"] is True
    assert entry["hit_rate"] >= 0.8
    assert entry["cold_starts"] == 3
    assert not (session / backfill.DEFAULT_EVIDENCE).exists(), "默认 dry-run 不得写盘"


def test_low_hit_rate_is_rejected(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path, hits=5)  # 5/12 < 80%
    assert run_cli(session, candidates) == 1
    content_rect, frames = backfill.load_session(session)
    measurements = backfill.measure(content_rect, frames, backfill.load_candidates(candidates))
    entry = measurements["mail_entry"]
    assert entry.accepted is False
    assert (entry.reason or "").startswith("hit_rate_low")


def test_drift_beyond_two_pixels_is_rejected(tmp_path: Path) -> None:
    """整段会话统一平移不算漂移；只有**跨冷启动**不一致才算。"""
    session, candidates = make_session(tmp_path, drift=(3, 0))
    rect, frames = backfill.load_session(session)
    same = backfill.measure(rect, frames, backfill.load_candidates(candidates))
    assert same["mail_entry"].max_deviation_px == 0, "同一会话内统一平移，不应判为漂移"

    # 真正跨冷启动的漂移：把 3 次冷启动分别平移 0/1/3 px
    session2 = tmp_path / "session2"
    session2.mkdir()
    rows: list[dict[str, object]] = []
    for cold, shift in ((1, 0), (2, 1), (3, 3)):
        for frame in range(4):
            rel = f"c{cold}/{frame}.bin"
            path = session2 / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"x{cold}-{frame}".encode())
            rows.append(
                {
                    "path": rel,
                    "sha256": backfill.sha256_file(path),
                    "cold_start": cold,
                    "detections": {
                        "mail_entry": [CENTER[0] + shift - 10, CENTER[1] - 10, 20, 20]
                    },
                }
            )
    (session2 / "session.json").write_text(
        json.dumps({"content_rect": list(RECT), "frames": rows}), encoding="utf-8"
    )
    assert run_cli(session2, candidates) == 1
    rect, loaded = backfill.load_session(session2)
    measured = backfill.measure(rect, loaded, backfill.load_candidates(candidates))
    assert (measured["mail_entry"].reason or "").startswith("deviation_too_large")


def test_tampered_frame_hash_is_rejected(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path)
    frame = session / "c1" / "001.bin"
    frame.write_bytes(b"tampered")  # 改内容不改记录
    assert run_cli(session, candidates) == 2


def test_frames_below_minimum_are_rejected(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path, cold_starts=2, frames_per_cold=3)
    content_rect, frames = backfill.load_session(session)
    measured = backfill.measure(content_rect, frames, backfill.load_candidates(candidates))
    assert measured["mail_entry"].accepted is False
    assert (measured["mail_entry"].reason or "").startswith("frames_insufficient")


def test_missing_cold_start_is_rejected(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path, cold_starts=2, frames_per_cold=10)
    content_rect, frames = backfill.load_session(session)
    measured = backfill.measure(content_rect, frames, backfill.load_candidates(candidates))
    assert (measured["mail_entry"].reason or "").startswith("cold_starts_insufficient")


def test_apply_writes_evidence_and_marks_verified(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path, frames_per_cold=10)
    registry_path = tmp_path / "anchors.json"
    evidence = tmp_path / "evidence" / "anchors.json"
    code = backfill.main(
        [
            "--session",
            str(session),
            "--candidates",
            str(candidates),
            "--registry",
            str(registry_path),
            "--evidence",
            str(evidence),
            "--apply",
        ]
    )
    assert code == 0
    assert evidence.is_file()
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    assert payload["rules"]["max_deviation_px"] == 2
    assert payload["frames"], "证据必须带帧 sha256 列表"

    registry = anchors.AnchorRegistry.default()
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    for item in raw["anchors"]:
        if item["id"] == "mail_entry":
            assert item["verified"] is True
            assert item["state"] == "verified"
            assert "evidence" in str(item.get("evidence"))
    assert registry.to_dict()["verified_count"] == 0, "新建的空注册表不应被意外写入"


def test_apply_refuses_when_nothing_passes(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path, hits=2)
    evidence = tmp_path / "evidence" / "anchors.json"
    code = backfill.main(
        [
            "--session",
            str(session),
            "--candidates",
            str(candidates),
            "--evidence",
            str(evidence),
            "--apply",
        ]
    )
    assert code == 1
    assert not evidence.exists()


def test_bad_candidates_are_rejected(tmp_path: Path) -> None:
    session, candidates = make_session(tmp_path)
    candidates.write_text(json.dumps({"notice_close": [0.1, 0.1, 0.1, 0.1]}), encoding="utf-8")
    assert run_cli(session, candidates) == 2


def test_tool_has_no_env_switch_to_skip_validation() -> None:
    """源码（去掉文档字符串）里不得有任何环境变量/开关可跳过校验。"""
    source = Path(backfill.__file__).read_text(encoding="utf-8")
    code = source.split('"""', 2)[-1]
    assert "environ" not in code, "回填工具不得读环境变量"
    assert "getenv" not in code
    assert "NARUTO_" not in code, "不得存在 NARUTO_* 跳过校验的开关"
    assert "MIN_HIT_RATE = 0.8" in code, "判据常量必须是写死的默认值"
