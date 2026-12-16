"""会话探测：只判态、不点击、不自动重登。

心跳里用它判断两层是否需要重扫/是否 blocked；探测本身失败也**只落状态**，
不重试、不代点、不自动登录。探测函数由调用方注入（真实实现依赖 CDP 与页面锚点，
阶段 5 实机落地），CI 里用假探测验证状态机接线。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from naruto_fnos.session.layers import (
    LAYER_GAME,
    LAYER_START,
    REASON_STATE_AMBIGUOUS,
    LayerStatus,
    blocked,
)


@dataclass
class SessionProbe:
    """两层探测：任一探测抛异常 → 该层记 blocked(state_ambiguous)，不重试。"""

    check_start: Callable[[], LayerStatus]
    check_game: Callable[[], LayerStatus]

    def probe(self) -> dict[str, LayerStatus]:
        """返回两层状态；绝不发起点击或自动登录。"""
        return {
            LAYER_START: self._safe(self.check_start),
            LAYER_GAME: self._safe(self.check_game),
        }

    @staticmethod
    def _safe(check: Callable[[], LayerStatus]) -> LayerStatus:
        try:
            return check()
        except Exception:  # noqa: BLE001 - 探测失败只落状态，不重试
            return blocked(REASON_STATE_AMBIGUOUS)
