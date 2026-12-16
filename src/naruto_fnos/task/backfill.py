"""锚点回填工具：把阶段 5 真机采集的证据变成 `verified`，并拒绝不达标/伪造证据。

用法（**默认 dry-run，不写盘**）：

    python -m naruto_fnos.task.backfill --session <dir> --candidates <candidates.json> \
        [--registry anchors.json] [--evidence evidence/anchors.json] [--apply] [--json]

判定规则：

- 每个锚点至少 10 帧；
- 命中率 ≥8/10；
- 3 次冷启动之间的位置偏差每边 ≤2 px；
- 证据必须带帧 sha256，重算不一致即拒绝（伪造证据）；
- `verified` 只能由本工具在 `--apply` 且全部通过时置位，必须带 evidence 与归一化 ROI。

本工具不读任何 `NARUTO_*` 环境变量，也没有跳过校验的开关。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from naruto_fnos.task.anchors import ANCHOR_IDS, STAGE5, AnchorRegistry

MIN_HIT_RATE = 0.8
MAX_DEVIATION_PX = 2
MIN_FRAMES_PER_ANCHOR = 10
REQUIRED_COLD_STARTS = 3
DEFAULT_EVIDENCE = "evidence/anchors.json"

Roi = tuple[float, float, float, float]
Rect = tuple[int, int, int, int]
Box = tuple[int, int, int, int]


class BackfillError(RuntimeError):
    """采集/证据不可用（缺失、JSON 非法、sha256 不符等）。"""


@dataclass(frozen=True)
class FrameRecord:
    """一帧：路径、记录的 sha256、冷启动序号、检测到的锚点框（像素）。"""

    path: Path
    sha256: str
    cold_start: int
    detections: dict[str, Box]


@dataclass
class AnchorMeasurement:
    """单个锚点的统计结果。"""

    anchor_id: str
    frames: int
    hits: int
    cold_starts: int
    max_deviation_px: int
    accepted: bool
    reason: str | None
    center: tuple[int, int] | None
    roi: Roi | None

    @property
    def hit_rate(self) -> float:
        return self.hits / self.frames if self.frames else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "anchor_id": self.anchor_id,
            "frames": self.frames,
            "hits": self.hits,
            "hit_rate": round(self.hit_rate, 4),
            "cold_starts": self.cold_starts,
            "max_deviation_px": self.max_deviation_px,
            "accepted": self.accepted,
            "reason": self.reason,
            "center": list(self.center) if self.center else None,
            "roi": list(self.roi) if self.roi else None,
        }


def sha256_file(path: Path) -> str:
    """整文件 sha256。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_candidates(path: Path) -> dict[str, Roi]:
    """候选 ROI（content_rect 归一化 [u,v,w,h]）。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackfillError(f"候选文件不可读：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise BackfillError("候选文件必须是 {anchor_id: [u,v,w,h]}")
    candidates: dict[str, Roi] = {}
    for anchor_id, value in raw.items():
        if anchor_id not in ANCHOR_IDS:
            raise BackfillError(f"未定稿的锚点 ID：{anchor_id}")
        if not isinstance(value, list) or len(value) != 4:
            raise BackfillError(f"{anchor_id} 的 ROI 必须是四元组")
        roi = tuple(float(item) for item in value)
        if any(not 0.0 <= item <= 1.0 for item in roi):
            raise BackfillError(f"{anchor_id} 的 ROI 必须归一化到 0-1")
        candidates[str(anchor_id)] = (roi[0], roi[1], roi[2], roi[3])
    return candidates


def _parse_box(value: Any, where: str) -> Box:
    if not isinstance(value, list) or len(value) != 4:
        raise BackfillError(f"{where} 的框必须是四元组")
    return (int(value[0]), int(value[1]), int(value[2]), int(value[3]))


def load_session(session_dir: Path) -> tuple[Rect, list[FrameRecord]]:
    """读取 session.json，并重算每帧 sha256（不一致即视为伪造证据）。"""
    manifest_path = session_dir / "session.json"
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackfillError(f"session.json 不可读：{manifest_path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise BackfillError("session.json 必须是对象")

    rect_raw = raw.get("content_rect")
    if not isinstance(rect_raw, list) or len(rect_raw) != 4:
        raise BackfillError("session.json 缺 content_rect 四元组")
    content_rect: Rect = (
        int(rect_raw[0]),
        int(rect_raw[1]),
        int(rect_raw[2]),
        int(rect_raw[3]),
    )

    frames_raw = raw.get("frames")
    if not isinstance(frames_raw, list) or not frames_raw:
        raise BackfillError("session.json 里没有 frames")

    frames: list[FrameRecord] = []
    for index, item in enumerate(frames_raw):
        if not isinstance(item, dict):
            raise BackfillError(f"frames[{index}] 不是对象")
        rel = item.get("path")
        recorded = item.get("sha256")
        cold_start = item.get("cold_start")
        detections = item.get("detections")
        if not isinstance(rel, str) or not isinstance(recorded, str):
            raise BackfillError(f"frames[{index}] 缺 path/sha256")
        if not isinstance(cold_start, int) or not isinstance(detections, dict):
            raise BackfillError(f"frames[{index}] 缺 cold_start/detections")

        path = session_dir / rel
        if not path.is_file():
            raise BackfillError(f"帧文件不存在：{path}")
        actual = sha256_file(path)
        if actual != recorded:
            message = (
                f"帧 sha256 与记录不符（疑似伪造证据）：{rel} "
                f"记录={recorded[:12]}… 实际={actual[:12]}…"
            )
            raise BackfillError(message)

        parsed: dict[str, Box] = {}
        for anchor_id, box in detections.items():
            if anchor_id not in ANCHOR_IDS:
                raise BackfillError(f"{rel} 里出现未定稿锚点：{anchor_id}")
            parsed[str(anchor_id)] = _parse_box(box, f"{rel} 的 {anchor_id}")
        frames.append(
            FrameRecord(path=path, sha256=actual, cold_start=cold_start, detections=parsed)
        )
    return content_rect, frames


def _center(box: Box) -> tuple[int, int]:
    x, y, width, height = box
    return x + width // 2, y + height // 2


def _inside(center: tuple[int, int], roi: Roi, rect: Rect) -> bool:
    origin_x, origin_y, width, height = rect
    cx, cy = center
    left = origin_x + roi[0] * width
    top = origin_y + roi[1] * height
    right = origin_x + (roi[0] + roi[2]) * width
    bottom = origin_y + (roi[1] + roi[3]) * height
    return left <= cx <= right and top <= cy <= bottom


def measure(
    content_rect: Rect,
    frames: Sequence[FrameRecord],
    candidates: dict[str, Roi],
) -> dict[str, AnchorMeasurement]:
    """按候选 ROI 统计命中率、冷启动偏差与最终 ROI。"""
    results: dict[str, AnchorMeasurement] = {}
    for anchor_id in ANCHOR_IDS:
        roi = candidates.get(anchor_id)
        if roi is None:
            continue
        observed: list[tuple[int, tuple[int, int]]] = []
        for frame in frames:
            box = frame.detections.get(anchor_id)
            if box is None:
                continue
            observed.append((frame.cold_start, _center(box)))
        hits = [item for item in observed if _inside(item[1], roi, content_rect)]
        cold_starts = sorted({cold for cold, _ in observed})

        per_cold: dict[int, list[tuple[int, int]]] = {}
        for cold, center in observed:
            per_cold.setdefault(cold, []).append(center)
        means = {
            cold: (
                sum(x for x, _ in centers) // len(centers),
                sum(y for _, y in centers) // len(centers),
            )
            for cold, centers in per_cold.items()
        }
        if means:
            xs = [value[0] for value in means.values()]
            ys = [value[1] for value in means.values()]
            deviation = max(max(xs) - min(xs), max(ys) - min(ys))
        else:
            deviation = 0

        reason: str | None = None
        accepted = True
        if len(observed) < MIN_FRAMES_PER_ANCHOR:
            accepted = False
            reason = f"frames_insufficient: {len(observed)} < {MIN_FRAMES_PER_ANCHOR}"
        elif len(hits) / len(observed) < MIN_HIT_RATE:
            accepted = False
            reason = f"hit_rate_low: {len(hits)}/{len(observed)} < {MIN_HIT_RATE}"
        elif len(cold_starts) < REQUIRED_COLD_STARTS:
            accepted = False
            reason = f"cold_starts_insufficient: {len(cold_starts)} < {REQUIRED_COLD_STARTS}"
        elif deviation > MAX_DEVIATION_PX:
            accepted = False
            reason = f"deviation_too_large: {deviation}px > {MAX_DEVIATION_PX}px"

        center: tuple[int, int] | None = None
        if hits:
            center = (
                sum(item[1][0] for item in hits) // len(hits),
                sum(item[1][1] for item in hits) // len(hits),
            )
        results[anchor_id] = AnchorMeasurement(
            anchor_id=anchor_id,
            frames=len(observed),
            hits=len(hits),
            cold_starts=len(cold_starts),
            max_deviation_px=deviation,
            accepted=accepted,
            reason=reason,
            center=center,
            roi=roi if accepted else None,
        )
    return results


def build_evidence(
    session_dir: Path,
    content_rect: Rect,
    frames: Sequence[FrameRecord],
    measurements: dict[str, AnchorMeasurement],
) -> dict[str, Any]:
    """证据结构：帧 sha256、命中统计、时间、结论。"""
    frame_entries = []
    for frame in frames:
        frame_entries.append(
            {
                "path": str(frame.path.relative_to(session_dir)),
                "sha256": frame.sha256,
                "cold_start": frame.cold_start,
            }
        )
    return {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": str(session_dir),
        "content_rect": list(content_rect),
        "rules": {
            "min_frames_per_anchor": MIN_FRAMES_PER_ANCHOR,
            "min_hit_rate": MIN_HIT_RATE,
            "max_deviation_px": MAX_DEVIATION_PX,
            "required_cold_starts": REQUIRED_COLD_STARTS,
        },
        "frames": frame_entries,
        "anchors": [item.as_dict() for item in measurements.values()],
    }


def write_evidence(path: Path, payload: dict[str, Any]) -> Path:
    """原子写证据（复核用，非密钥，0644）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def apply_verified(
    registry: AnchorRegistry,
    measurements: dict[str, AnchorMeasurement],
    evidence_path: Path,
) -> list[str]:
    """把通过的锚点置为 verified；未通过的一个都不动。"""
    applied: list[str] = []
    for anchor_id, measurement in measurements.items():
        if not measurement.accepted or measurement.roi is None:
            continue
        anchor = registry.get(anchor_id)
        anchor.roi = measurement.roi
        anchor.state = "prep"
        registry.mark_verified(anchor_id, evidence=str(evidence_path), stage=STAGE5)
        applied.append(anchor_id)
    return applied


def _load_registry(path: Path) -> AnchorRegistry:
    """从落盘 JSON 恢复候选 ROI（verified 一律以本次证据为准，不从旧文件继承）。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    registry = AnchorRegistry.default()
    for item in raw.get("anchors", []):
        anchor_id = item.get("id")
        if anchor_id not in ANCHOR_IDS:
            continue
        roi = item.get("roi")
        if isinstance(roi, list) and len(roi) == 4:
            registry.set_prep(
                str(anchor_id),
                (float(roi[0]), float(roi[1]), float(roi[2]), float(roi[3])),
            )
    return registry


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；默认 dry-run，只有 --apply 才写盘。"""
    parser = argparse.ArgumentParser(description="锚点回填（默认 dry-run）")
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--candidates", required=True, type=Path)
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--evidence", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        content_rect, frames = load_session(args.session)
        candidates = load_candidates(args.candidates)
        measurements = measure(content_rect, frames, candidates)
    except BackfillError as exc:
        print(f"BACKFILL-REJECTED: {exc}", file=sys.stderr)
        return 2

    evidence_path = args.evidence or (args.session / DEFAULT_EVIDENCE)
    payload = build_evidence(args.session, content_rect, frames, measurements)
    accepted = [item for item in measurements.values() if item.accepted]
    rejected = [item for item in measurements.values() if not item.accepted]

    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for item in measurements.values():
            status = "PASS" if item.accepted else "REJECTED"
            detail = item.reason or f"{item.hits}/{item.frames} hits, dev {item.max_deviation_px}px"
            print(f"{status} {item.anchor_id}: {detail}")
        print(f"BACKFILL: accepted={len(accepted)} rejected={len(rejected)} apply={args.apply}")

    if not args.apply:
        print(f"DRY-RUN: 未写盘（证据将写入 {evidence_path}，加 --apply 才落盘）")
        return 0 if accepted else 1

    if not accepted:
        print("BACKFILL-REJECTED: 没有任何锚点达到门槛，未写盘", file=sys.stderr)
        return 1
    written = write_evidence(evidence_path, payload)
    registry = AnchorRegistry.default()
    if args.registry is not None and args.registry.is_file():
        registry = _load_registry(args.registry)
    applied = apply_verified(registry, measurements, written)
    if args.registry is not None:
        args.registry.parent.mkdir(parents=True, exist_ok=True)
        args.registry.write_text(
            json.dumps(registry.to_dict(), ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
    print(f"APPLIED: {','.join(applied) or 'none'} evidence={written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
