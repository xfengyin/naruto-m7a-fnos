"""驱动层：浏览器启动参数白名单、整帧采集、点击抽象。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from naruto_fnos.driver.chromium import (
    CaptureUnusable,
    ChromiumDriver,
    CdpTransport,
    DriverNotReady,
    Launcher,
)
from naruto_fnos.driver.flags import (
    FORBIDDEN_SUBSTRINGS,
    VERIFIED_FLAGS,
    ForbiddenFlagError,
    assert_no_bypass,
    build_flags,
)
from naruto_fnos.driver.frame import (
    STATUS_CAPTURE_UNUSABLE,
    STATUS_NO_FRAME,
    STATUS_NOT_READY,
    STATUS_OK,
    Frame,
    FrameStore,
)


@runtime_checkable
class DeviceDriver(Protocol):
    """设备驱动契约：四个动作固定，不随实现变化。"""

    def launch(self, target: str) -> None:
        """启动或切换到目标画面。"""

    def capture_frame(self) -> bytes:
        """抓取当前画面（PNG 字节）。"""

    def click(self, x: int, y: int) -> None:
        """在画面坐标处发送一次点击。"""

    def observe(self) -> dict[str, str]:
        """观察当前界面状态（锚点/OCR 结果的摘要）。"""


__all__ = [
    "FORBIDDEN_SUBSTRINGS",
    "STATUS_CAPTURE_UNUSABLE",
    "STATUS_NO_FRAME",
    "STATUS_NOT_READY",
    "STATUS_OK",
    "VERIFIED_FLAGS",
    "CdpTransport",
    "CaptureUnusable",
    "ChromiumDriver",
    "DeviceDriver",
    "DriverNotReady",
    "ForbiddenFlagError",
    "Frame",
    "FrameStore",
    "Launcher",
    "assert_no_bypass",
    "build_flags",
]
