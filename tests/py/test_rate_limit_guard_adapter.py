"""Tests for rate_limit_guard_adapter (budgeting, degradation, telemetry, emergency mode)."""
from __future__ import annotations

from omni_token_economy import RateLimitGuardState, rate_limit_guard_adapter


def _long_items(n: int = 6) -> list[dict[str, object]]:
    return [
        {
            "id": i,
            "content": "x" * 2400,
            "summary": f"summary-{i}",
        }
        for i in range(n)
    ]


def test_budget_low_default_allows_two_external_calls():
    decision = rate_limit_guard_adapter(
        _long_items(3),
        signals={},
        state=RateLimitGuardState(),
        options={"low_max_external_calls": 2},
    )

    assert decision.budget == "low"
    assert decision.reason == "normal"
    assert decision.external_calls_allowed == 2
    assert decision.emergency_mode is False


def test_budget_medium_when_quota_low_allows_one_external_call():
    decision = rate_limit_guard_adapter(
        _long_items(3),
        signals={"quota_low": True},
        state=RateLimitGuardState(),
        options={"medium_max_external_calls": 1},
    )

    assert decision.budget == "medium"
    assert decision.reason == "quota_low"
    assert decision.external_calls_allowed == 1


def test_budget_high_when_last_error_is_429():
    decision = rate_limit_guard_adapter(
        _long_items(3),
        signals={"last_error_code": 429},
        state=RateLimitGuardState(),
        options={"high_max_external_calls": 0, "high_allow_one_if_indispensable": True},
    )

    assert decision.budget == "high"
    assert decision.reason == "last_error_429"
    assert decision.state.consecutive_429 == 1
    # comportamento atual do adapter: em high, pode liberar 1 se não houver fan-out arriscado
    assert decision.external_calls_allowed == 1


def test_progressive_compression_uses_budget_specific_options():
    items = _long_items(6)
    options = {
        "low_compress_options": {"max_tokens": 1, "keep_full_first": 4, "summary_max_chars": 20},
        "medium_compress_options": {"max_tokens": 1, "keep_full_first": 3, "summary_max_chars": 20},
        "high_compress_options": {"max_tokens": 1, "keep_full_first": 2, "summary_max_chars": 20},
    }

    low = rate_limit_guard_adapter(items, signals={}, options=options)
    medium = rate_limit_guard_adapter(items, signals={"quota_low": True}, options=options)
    high = rate_limit_guard_adapter(items, signals={"retry_after_seconds": 30}, options=options)

    assert low.compressed is True
    assert medium.compressed is True
    assert high.compressed is True

    assert "_compressed" not in low.items[3]
    assert low.items[4]["_compressed"] is True

    assert "_compressed" not in medium.items[2]
    assert medium.items[3]["_compressed"] is True

    assert "_compressed" not in high.items[1]
    assert high.items[2]["_compressed"] is True


def test_telemetry_is_propagated_when_enabled():
    decision = rate_limit_guard_adapter(
        _long_items(8),
        signals={"quota_low": True},
        options={
            "telemetry": True,
            "medium_compress_options": {"max_tokens": 1, "keep_full_first": 2, "summary_max_chars": 30},
        },
    )

    assert decision.metrics is not None
    assert decision.metrics.tokens_before > decision.metrics.tokens_after
    assert decision.metrics.reduction_percent > 0


def test_emergency_mode_activates_after_two_consecutive_429():
    first = rate_limit_guard_adapter(
        _long_items(4),
        signals={"last_error_code": 429},
        state=RateLimitGuardState(),
        options={"emergency_turns": 3},
    )
    second = rate_limit_guard_adapter(
        _long_items(4),
        signals={"last_error_code": 429},
        state=first.state,
        options={"emergency_turns": 3},
    )

    assert first.emergency_mode is False
    assert second.emergency_mode is True
    assert second.reason == "emergency_mode"
    assert second.state.consecutive_429 == 2
    assert second.state.emergency_turns_left == 3
    assert second.external_calls_allowed == 0


def test_emergency_mode_counts_down_on_clean_turns():
    state = RateLimitGuardState(consecutive_429=2, emergency_turns_left=3)

    turn_1 = rate_limit_guard_adapter(_long_items(3), signals={}, state=state)
    turn_2 = rate_limit_guard_adapter(_long_items(3), signals={}, state=turn_1.state)
    turn_3 = rate_limit_guard_adapter(_long_items(3), signals={}, state=turn_2.state)

    assert turn_1.emergency_mode is True
    assert turn_1.state.consecutive_429 == 0
    assert turn_1.state.emergency_turns_left == 2

    assert turn_2.emergency_mode is True
    assert turn_2.state.emergency_turns_left == 1

    assert turn_3.emergency_mode is False
    assert turn_3.state.emergency_turns_left == 0
