"""设备驱动层（占位）。

职责：把「截图」和「点击」抽成一层，上层任务只依赖本层抽象，
从而在 START 网页版（无头 Chromium/CDP）与将来可能的 ADB 方案之间切换。

契约沿用团队已定的四个动作：launch / capture_frame / click / observe。
具体实现（CDP、窗口截图）在后续任务中补齐。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class DeviceDriver(Protocol):
    """设备驱动契约。"""

    def launch(self, target: str) -> None:
        """启动或切换到目标画面。"""

    def capture_frame(self) -> bytes:
        """抓取当前画面（PNG 字节）。"""

    def click(self, x: int, y: int) -> None:
        """在画面坐标处发送一次点击。"""

    def observe(self) -> dict[str, str]:
        """观察当前界面状态（锚点/OCR 结果的摘要）。"""


__all__ = ["DeviceDriver"]
