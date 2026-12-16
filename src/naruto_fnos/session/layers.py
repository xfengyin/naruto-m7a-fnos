"""两层会话状态：START 层与火影层各自独立判态，**不设合并字段**。

状态枚举（契约 §3）：`ready` / `expired` / `signed_out` / `unknown` / `blocked`；
`blocked` 必须带 reason（`security_event` / `human_verification` /
`state_ambiguous` / `capture_unusable` / `profile_missing`）。
面板只按层显示：过期/登出给「重新扫码」，blocked 只显示「需人工处理」，不提供继续/跳过。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

STATE_READY = "ready"
STATE_EXPIRED = "expired"
STATE_SIGNED_OUT = "signed_out"
STATE_UNKNOWN = "unknown"
STATE_BLOCKED = "blocked"

STATES: tuple[str, ...] = (
    STATE_READY,
    STATE_EXPIRED,
    STATE_SIGNED_OUT,
    STATE_UNKNOWN,
    STATE_BLOCKED,
)

REASON_SECURITY_EVENT = "security_event"
REASON_HUMAN_VERIFICATION = "human_verification"
REASON_STATE_AMBIGUOUS = "state_ambiguous"
REASON_CAPTURE_UNUSABLE = "capture_unusable"
REASON_PROFILE_MISSING = "profile_missing"

REASONS: tuple[str, ...] = (
    REASON_SECURITY_EVENT,
    REASON_HUMAN_VERIFICATION,
    REASON_STATE_AMBIGUOUS,
    REASON_CAPTURE_UNUSABLE,
    REASON_PROFILE_MISSING,
)

LAYER_START = "start_layer"
LAYER_GAME = "game_layer"


@dataclass(frozen=True)
class LayerStatus:
    """单层状态；`blocked` 时 reason 必填。"""

    state: str = STATE_UNKNOWN
    reason: str | None = None
    last_ok_at: str | None = None
    expires_at: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        """面板契约里的单层结构。"""
        return {
            "state": self.state,
            "reason": self.reason,
            "last_ok_at": self.last_ok_at,
            "expires_at": self.expires_at,
        }

    @property
    def needs_rescan(self) -> bool:
        """是否该提示用户重扫这一层。"""
        return self.state in (STATE_EXPIRED, STATE_SIGNED_OUT)

    @property
    def needs_human(self) -> bool:
        """是否需要人工处理（不提供继续/跳过）。"""
        return self.state == STATE_BLOCKED


def ready(*, now: str, expires_at: str | None = None) -> LayerStatus:
    """该层可用。"""
    return LayerStatus(state=STATE_READY, reason=None, last_ok_at=now, expires_at=expires_at)


def expired(*, last_ok_at: str | None = None) -> LayerStatus:
    """该层过期，需要重扫/重新登录。"""
    return LayerStatus(state=STATE_EXPIRED, last_ok_at=last_ok_at)


def signed_out(*, last_ok_at: str | None = None) -> LayerStatus:
    """该层已登出。"""
    return LayerStatus(state=STATE_SIGNED_OUT, last_ok_at=last_ok_at)


def unknown() -> LayerStatus:
    """未检测。"""
    return LayerStatus(state=STATE_UNKNOWN)


def blocked(reason: str, *, last_ok_at: str | None = None) -> LayerStatus:
    """阻塞：必须给 reason，未知 reason 按 state_ambiguous 处理（不猜）。"""
    safe_reason = reason if reason in REASONS else REASON_STATE_AMBIGUOUS
    return LayerStatus(state=STATE_BLOCKED, reason=safe_reason, last_ok_at=last_ok_at)


@dataclass
class SessionManager:
    """两层各自独立；提供 `as_dict()` 给 `/api/session`，不含合并状态。"""

    start_layer: LayerStatus = LayerStatus()
    game_layer: LayerStatus = LayerStatus()

    def set_start(self, status: LayerStatus) -> None:
        """更新 START 层。"""
        self.start_layer = status

    def set_game(self, status: LayerStatus) -> None:
        """更新火影层。"""
        self.game_layer = status

    def from_probe(self, probe: dict[str, LayerStatus]) -> None:
        """按探测结果更新（只更新出现过的层）。"""
        if LAYER_START in probe:
            self.start_layer = probe[LAYER_START]
        if LAYER_GAME in probe:
            self.game_layer = probe[LAYER_GAME]

    def as_dict(self, *, server_time: str, next_run_at: str | None = None) -> dict[str, object]:
        """契约 §3 的响应体：两层并列，`run` 由调用方补。"""
        return {
            "server_time": server_time,
            "start_layer": self.start_layer.as_dict(),
            "game_layer": self.game_layer.as_dict(),
            "next_run_at": next_run_at,
        }

    def any_blocked(self) -> bool:
        """任一层 blocked 时整轮不应开始（需人工处理）。"""
        return self.start_layer.needs_human or self.game_layer.needs_human

    def rescan_hint(self) -> str | None:
        """哪层过期就提示重扫哪层（文案只描述，不代点）。"""
        if self.start_layer.needs_rescan and self.game_layer.needs_rescan:
            return "START 层与火影层都需要重新登录"
        if self.start_layer.needs_rescan:
            return "START 层需要重新扫码登录"
        if self.game_layer.needs_rescan:
            return "火影层需要重新进入游戏登录"
        return None


def merge_probe(**kwargs: LayerStatus) -> dict[str, LayerStatus]:
    """便捷构造探测结果（只允许两个已知层名）。"""
    return {name: value for name, value in kwargs.items() if name in (LAYER_START, LAYER_GAME)}


def with_reason(status: LayerStatus, reason: str) -> LayerStatus:
    """给已有状态补一个 reason（仅 blocked 有意义）。"""
    return replace(status, reason=reason)
