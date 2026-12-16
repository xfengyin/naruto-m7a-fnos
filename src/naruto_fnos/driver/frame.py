"""整帧采集：1 fps、按帧号去重、如实上报 viewport 与内容区。

口径（`docs/api-contract.md` §5）：整帧 PNG + `X-Viewport` / `X-Frame-Rect` /
`X-Frame-Ts` / `X-Frame-Id`；不做 SSE/MJPEG。窗口实际多大就报多大，
**不允许把 1280x520 说成 1280x720**。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime

CAPTURE_INTERVAL_SECONDS = 1.0
STATUS_OK = "ok"
STATUS_NOT_READY = "not_ready"
STATUS_NO_FRAME = "no_frame"
STATUS_CAPTURE_UNUSABLE = "capture_unusable"


@dataclass(frozen=True)
class Frame:
    """一帧画面及其真实几何信息。"""

    seq: int
    png: bytes
    viewport: tuple[int, int]
    frame_rect: tuple[int, int, int, int]
    captured_at: datetime

    def headers(self) -> dict[str, str]:
        """接口要返回的帧相关响应头。"""
        return {
            "X-Viewport": f"{self.viewport[0]}x{self.viewport[1]}",
            "X-Frame-Rect": ",".join(str(value) for value in self.frame_rect),
            "X-Frame-Ts": self.captured_at.isoformat(timespec="seconds"),
            "X-Frame-Id": str(self.seq),
        }


class FrameStore:
    """只保留最新一帧；超过 1 fps 的写入直接丢弃（掉帧不排队、不补发）。"""

    def __init__(self, interval_seconds: float = CAPTURE_INTERVAL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._seq = 0
        self._last_ts = 0.0
        self._interval = interval_seconds
        self._status = STATUS_NO_FRAME
        self._reason: str | None = None

    def mark_status(self, status: str, reason: str | None = None) -> None:
        """记录采集状态（如 capture_unusable、not_ready）。"""
        with self._lock:
            self._status = status
            self._reason = reason

    def status(self) -> tuple[str, str | None]:
        """当前采集状态与原因。"""
        with self._lock:
            return self._status, self._reason

    def publish(
        self,
        png: bytes,
        viewport: tuple[int, int],
        frame_rect: tuple[int, int, int, int],
        now_ts: float,
        captured_at: datetime,
    ) -> Frame | None:
        """写入一帧；节流期内返回 None（表示这一帧被丢弃）。"""
        with self._lock:
            if self._seq and now_ts - self._last_ts < self._interval:
                return None
            self._seq += 1
            self._last_ts = now_ts
            self._frame = Frame(
                seq=self._seq,
                png=png,
                viewport=viewport,
                frame_rect=frame_rect,
                captured_at=captured_at,
            )
            self._status = STATUS_OK
            self._reason = None
            return self._frame

    def latest(self) -> Frame | None:
        """最新一帧；没有则 None。"""
        with self._lock:
            return self._frame
