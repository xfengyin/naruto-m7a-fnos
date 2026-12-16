"""会话层测试：两层独立判态、无合并字段、blocked 只提示人工处理。"""

from __future__ import annotations

import pytest

from naruto_fnos.session import layers


def test_two_layers_are_independent() -> None:
    manager = layers.SessionManager()
    manager.set_start(layers.ready(now="2026-12-16T12:00:00+08:00"))
    manager.set_game(layers.expired(last_ok_at="2026-12-16T10:00:00+08:00"))

    payload = manager.as_dict(server_time="2026-12-16T12:05:00+08:00")
    start = payload["start_layer"]
    game = payload["game_layer"]
    assert isinstance(start, dict) and isinstance(game, dict)
    assert start["state"] == "ready"
    assert game["state"] == "expired"
    assert "state" not in payload or payload.get("state") is None, "不得有合并状态字段"
    assert manager.rescan_hint() == "火影层需要重新进入游戏登录"


def test_no_merged_field_in_payload() -> None:
    manager = layers.SessionManager()
    payload = manager.as_dict(server_time="2026-12-16T12:00:00+08:00")
    assert set(payload) == {"server_time", "start_layer", "game_layer", "next_run_at"}


def test_layer_states_are_limited_to_contract_enum() -> None:
    assert set(layers.STATES) == {"ready", "expired", "signed_out", "unknown", "blocked"}
    assert set(layers.REASONS) == {
        "security_event",
        "human_verification",
        "state_ambiguous",
        "capture_unusable",
        "profile_missing",
    }


def test_blocked_requires_reason_and_falls_back_safely() -> None:
    status = layers.blocked("human_verification")
    assert status.state == "blocked"
    assert status.reason == "human_verification"
    assert status.needs_human is True
    assert status.needs_rescan is False, "blocked 不给「重扫/继续/跳过」，只提示人工处理"

    unknown_reason = layers.blocked("something_weird")
    assert unknown_reason.reason == "state_ambiguous", "未知 reason 不猜，按 state_ambiguous 记"


def test_needs_rescan_only_for_expired_or_signed_out() -> None:
    assert layers.expired().needs_rescan is True
    assert layers.signed_out().needs_rescan is True
    assert layers.ready(now="2026-12-16T12:00:00+08:00").needs_rescan is False
    assert layers.unknown().needs_rescan is False


def test_any_blocked_prevents_round() -> None:
    manager = layers.SessionManager()
    manager.set_game(layers.blocked(layers.REASON_SECURITY_EVENT))
    assert manager.any_blocked() is True

    manager.set_game(layers.ready(now="2026-12-16T12:00:00+08:00"))
    assert manager.any_blocked() is False


def test_rescan_hint_mentions_both_layers_when_both_need_it() -> None:
    manager = layers.SessionManager()
    manager.set_start(layers.expired())
    manager.set_game(layers.signed_out())
    hint = manager.rescan_hint()
    assert hint is not None
    assert "START" in hint and "火影" in hint


def test_from_probe_only_touches_given_layers() -> None:
    manager = layers.SessionManager()
    manager.set_start(layers.ready(now="2026-12-16T12:00:00+08:00"))
    manager.from_probe({layers.LAYER_GAME: layers.expired()})
    assert manager.start_layer.state == "ready", "没探测到的层保持原状"
    assert manager.game_layer.state == "expired"


def test_capture_unusable_reason_is_allowed() -> None:
    status = layers.blocked(layers.REASON_CAPTURE_UNUSABLE)
    assert status.reason == "capture_unusable"


@pytest.mark.parametrize("state", ["ready", "expired", "signed_out", "unknown", "blocked"])
def test_as_dict_keeps_contract_shape(state: str) -> None:
    reason = "security_event" if state == "blocked" else None
    status = layers.LayerStatus(state=state, reason=reason)
    payload = status.as_dict()
    assert set(payload) == {"state", "reason", "last_ok_at", "expires_at"}
