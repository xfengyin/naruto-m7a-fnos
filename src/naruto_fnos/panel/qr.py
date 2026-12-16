"""二维码状态机：短时、只存内存、已扫码待确认时**禁止换码**。

前端已按这条契约实现（`docs/api-contract.md` §4），服务端必须同样保护：
用户正在手机上确认登录时被后台刷新换掉二维码，会直接作废这次登录。

状态：`pending_scan`（已展示待扫）→ `waiting_scan`（已扫描待确认）
      → `consumed`（已使用）/ `invalidated`（离开页面/主动作废）/ `expired`（超时）

规则：

- TTL 自生成起 ≤120 秒；
- `refresh()` 在 `waiting_scan` 抛 `ScanPending`（HTTP 409 `scan_pending`）；
- 换码过于频繁（<5 秒）抛 `RateLimited`（HTTP 429 `refresh_rate_limited`）；
- 二维码内容只存内存，不落盘、不写日志。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

STATE_PENDING_SCAN = "pending_scan"
STATE_WAITING_SCAN = "waiting_scan"
STATE_EXPIRED = "expired"
STATE_CONSUMED = "consumed"
STATE_INVALIDATED = "invalidated"

DEFAULT_TTL_SECONDS = 118
MIN_REFRESH_INTERVAL_SECONDS = 5.0


class ScanPending(RuntimeError):
    """已扫码待确认，此刻不允许换码。"""


class RateLimited(RuntimeError):
    """换码过于频繁。"""


@dataclass
class QrSnapshot:
    """对外可见的二维码状态（不含二维码内容本身）。"""

    state: str
    layer: str
    ttl_seconds: int
    remaining_seconds: int
    refresh_count: int

    def as_dict(self) -> dict[str, object]:
        """接口响应体（字段按契约 §4）。"""
        return {
            "layer": self.layer,
            "state": self.state,
            "ttl_seconds": self.ttl_seconds,
            "remaining_seconds": self.remaining_seconds,
            "refresh_count": self.refresh_count,
            "decode_ok": None,
        }


class QrTracker:
    """内存二维码状态机；`clock` 可注入，便于测试 TTL 与节流。"""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
        layer: str = "start",
    ) -> None:
        self._lock = threading.Lock()
        self._ttl = max(1, min(120, int(ttl_seconds)))
        self._clock = clock or time.time
        self._layer = layer
        self._state = STATE_INVALIDATED
        self._issued_at = 0.0
        self._last_refresh = 0.0
        self._refresh_count = 0
        # 二维码图片只存内存（不落盘、不写日志、不进备份），由会话层渲染后注入。
        self._image: bytes | None = None

    def _remaining(self) -> int:
        if self._state not in (STATE_PENDING_SCAN, STATE_WAITING_SCAN):
            return 0
        return max(0, int(self._ttl - (self._clock() - self._issued_at)))

    def _expire_if_needed(self) -> None:
        if self._state in (STATE_PENDING_SCAN, STATE_WAITING_SCAN) and self._remaining() <= 0:
            self._state = STATE_EXPIRED

    def set_image(self, image: bytes | None) -> None:
        """会话层渲染出真实二维码 PNG 后注入；None 表示暂无图。"""
        with self._lock:
            self._image = image or None

    def image(self) -> bytes | None:
        """当前二维码图片（内存副本）；没有则 None。"""
        with self._lock:
            return self._image

    def start(self) -> QrSnapshot:
        """展示一张新码（首次获取，不计入 refresh_count）。"""
        with self._lock:
            self._image = None
            self._state = STATE_PENDING_SCAN
            self._issued_at = self._clock()
            # 首次展示不算一次「换码」，不参与节流判定。
            self._last_refresh = 0.0
            return self._snapshot()

    def mark_scanned(self) -> QrSnapshot:
        """标记「已扫码待确认」——此后禁止换码。"""
        with self._lock:
            self._expire_if_needed()
            if self._state == STATE_PENDING_SCAN:
                self._state = STATE_WAITING_SCAN
            return self._snapshot()

    def refresh(self) -> QrSnapshot:
        """主动换码；已扫码待确认→ScanPending，过快→RateLimited。"""
        with self._lock:
            self._expire_if_needed()
            if self._state == STATE_WAITING_SCAN:
                raise ScanPending("二维码已被扫描，正在等待确认；此时换码会作废本次登录")
            now = self._clock()
            if now - self._last_refresh < MIN_REFRESH_INTERVAL_SECONDS:
                raise RateLimited("换码过于频繁，请稍候")
            self._image = None
            self._state = STATE_PENDING_SCAN
            self._issued_at = now
            self._last_refresh = now
            self._refresh_count += 1
            return self._snapshot()

    def consume(self) -> QrSnapshot:
        """登录成功后作废当前码。"""
        with self._lock:
            self._image = None
            self._state = STATE_CONSUMED
            return self._snapshot()

    def release(self) -> QrSnapshot:
        """离开页面时释放，二维码立即不可用。"""
        with self._lock:
            self._image = None
            if self._state in (STATE_PENDING_SCAN, STATE_WAITING_SCAN):
                self._state = STATE_INVALIDATED
            return self._snapshot()

    def snapshot(self) -> QrSnapshot:
        """当前状态（到期的码会先标成 expired）。"""
        with self._lock:
            self._expire_if_needed()
            return self._snapshot()

    def _snapshot(self) -> QrSnapshot:
        return QrSnapshot(
            state=self._state,
            layer=self._layer,
            ttl_seconds=self._ttl,
            remaining_seconds=self._remaining(),
            refresh_count=self._refresh_count,
        )
