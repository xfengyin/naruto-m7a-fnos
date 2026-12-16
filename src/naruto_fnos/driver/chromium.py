"""Chromium 驱动：启动、整帧采集、点击、观察。

CDP 细节（websocket/pipe）通过 `CdpTransport` 注入，便于在 CI 里用假实现测逻辑；
真实 CDP 传输层随阶段 5 实机任务落地。采集失败不重试、不静默，直接标
`capture_unusable` 并把原因交给上层会话层判态。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from naruto_fnos.driver.flags import build_flags
from naruto_fnos.driver.frame import (
    STATUS_CAPTURE_UNUSABLE,
    STATUS_NO_FRAME,
    STATUS_NOT_READY,
    Frame,
    FrameStore,
)


class CaptureUnusable(RuntimeError):
    """取帧失败（窗口被遮挡、渲染崩溃、CDP 断连等），不自动重试。"""


class DriverNotReady(RuntimeError):
    """浏览器还没启动/首帧未到。"""


class Launcher(Protocol):
    """启动/停止浏览器进程。"""

    def start(self, argv: list[str]) -> None: ...

    def stop(self) -> None: ...


class CdpTransport(Protocol):
    """与浏览器的 CDP 交互（整帧 PNG + 几何 + 点击 + 页面操作）。

    `evaluate`/`navigate`/`capture_clip` 供会话探测与二维码提取使用
    （0.1.5 起真实实现接应用自起的 Chromium 调试端口；CI 用假实现验证接线）。
    """

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]: ...

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes: ...

    def click(self, x: int, y: int) -> None: ...

    def navigate(self, url: str) -> None: ...

    def evaluate(self, expression: str) -> object: ...


@dataclass
class ChromiumDriver:
    """实现 `driver.DeviceDriver` 契约的四件事：launch/capture_frame/click/observe。"""

    launcher: Launcher
    transport: CdpTransport
    store: FrameStore = field(default_factory=FrameStore)
    clock: Callable[[], float] = time.time
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()
    _started: bool = False
    _last_observe: dict[str, str] = field(default_factory=dict)

    def launch(self, target: str) -> None:
        """按白名单参数启动浏览器（禁止任何自动化绕过参数）。"""
        self.launcher.start(build_flags())
        self._started = True
        self.store.mark_status(STATUS_NO_FRAME)
        self._last_observe = {"target": target}

    def capture(self) -> Frame | None:
        """抓一帧并按 1 fps 节流发布；失败直接标 capture_unusable。"""
        if not self._started:
            self.store.mark_status(STATUS_NOT_READY, "browser_not_started")
            raise DriverNotReady("浏览器尚未启动")
        try:
            png, viewport, rect = self.transport.capture()
        except Exception as exc:  # noqa: BLE001 - 采集失败要转成明确状态，绝不静默重试
            self.store.mark_status(STATUS_CAPTURE_UNUSABLE, type(exc).__name__)
            raise CaptureUnusable(f"取帧失败：{type(exc).__name__}") from exc
        frame = self.store.publish(png, viewport, rect, self.clock(), self.now())
        self._last_observe = {
            **self._last_observe,
            "viewport": f"{viewport[0]}x{viewport[1]}",
            "frame_rect": ",".join(str(v) for v in rect),
        }
        return frame

    def capture_frame(self) -> bytes:
        """返回最新一帧 PNG；没有帧时抛 DriverNotReady（不伪造空白图）。"""
        latest = self.store.latest()
        if latest is None:
            status, reason = self.store.status()
            raise DriverNotReady(f"没有可用帧（status={status} reason={reason}）")
        return latest.png

    def click(self, x: int, y: int) -> None:
        """在画面坐标点一次；坐标越界视为实现错误。"""
        frame = self.store.latest()
        if frame is None:
            raise DriverNotReady("没有帧时不允许点击")
        width, height = frame.viewport
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f"点击坐标越界：({x},{y}) 不在 {width}x{height} 内")
        self.transport.click(x, y)

    def observe(self) -> dict[str, str]:
        """当前驱动层观察摘要（不含任何账号/二维码内容）。"""
        status, reason = self.store.status()
        latest = self.store.latest()
        summary = dict(self._last_observe)
        summary["status"] = status
        if reason:
            summary["reason"] = reason
        summary["frame_id"] = str(latest.seq) if latest else "0"
        return summary

    def stop(self) -> None:
        """停止浏览器并清掉帧（避免停止后还显示旧画面）。"""
        self.launcher.stop()
        self._started = False
        self.store.mark_status(STATUS_NOT_READY, "stopped")
