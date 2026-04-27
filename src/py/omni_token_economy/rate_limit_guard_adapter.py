"""Rate-limit guard adapter with progressive degradation and emergency mode."""
from __future__ import annotations

from typing import Any

from .compact import compress_context
from .types import (
    RateLimitBudget,
    RateLimitGuardDecision,
    RateLimitGuardOptions,
    RateLimitGuardSignals,
    RateLimitGuardState,
    Telemetry,
)

Record = dict[str, Any]


def _classify_budget(signals: RateLimitGuardSignals) -> tuple[RateLimitBudget, str]:
    if signals.get("last_error_code") == 429:
        return "high", "last_error_429"
    if signals.get("retry_after_seconds", 0) > 0:
        return "high", "retry_after_present"
    if signals.get("quota_low"):
        return "medium", "quota_low"
    if signals.get("requires_external_fanout"):
        return "high", "external_fanout_risky"
    return "low", "normal"


def _compression_options_for_budget(
    budget: RateLimitBudget,
    emergency_mode: bool,
    options: RateLimitGuardOptions,
) -> dict[str, Any]:
    if emergency_mode:
        return dict(
            options.get(
                "emergency_compress_options",
                {"max_tokens": 800, "keep_full_first": 1, "summary_max_chars": 120},
            )
        )
    if budget == "high":
        return dict(
            options.get(
                "high_compress_options",
                {"max_tokens": 1200, "keep_full_first": 2, "summary_max_chars": 160},
            )
        )
    if budget == "medium":
        return dict(
            options.get(
                "medium_compress_options",
                {"max_tokens": 2200, "keep_full_first": 3, "summary_max_chars": 240},
            )
        )
    return dict(
        options.get(
            "low_compress_options",
            {"max_tokens": 3500, "keep_full_first": 5, "summary_max_chars": 300},
        )
    )


def _external_calls_allowed(
    budget: RateLimitBudget,
    emergency_mode: bool,
    signals: RateLimitGuardSignals,
    options: RateLimitGuardOptions,
) -> int:
    if emergency_mode:
        return 0

    if budget == "low":
        return options.get("low_max_external_calls", 2)

    if budget == "medium":
        return options.get("medium_max_external_calls", 1)

    # high
    high_default = options.get("high_max_external_calls", 0)
    allow_one = options.get("high_allow_one_if_indispensable", True)
    if high_default == 0 and allow_one and signals.get("requires_external_fanout") is False:
        return 1
    return high_default


def rate_limit_guard_adapter(
    items: list[Record],
    signals: RateLimitGuardSignals | None = None,
    state: RateLimitGuardState | None = None,
    options: RateLimitGuardOptions | None = None,
) -> RateLimitGuardDecision[Record]:
    """Apply request budgeting + progressive compression for safer rate-limit behavior.

    Pure function: does not mutate inputs.
    """
    s: RateLimitGuardSignals = signals or {}
    o: RateLimitGuardOptions = options or {}
    current = state or RateLimitGuardState()

    emergency_turns = o.get("emergency_turns", 3)
    next_state = RateLimitGuardState(
        consecutive_429=current.consecutive_429,
        emergency_turns_left=current.emergency_turns_left,
    )

    is_429 = s.get("last_error_code") == 429
    if is_429:
        next_state.consecutive_429 += 1
        if next_state.consecutive_429 >= 2:
            next_state.emergency_turns_left = emergency_turns
    else:
        next_state.consecutive_429 = 0
        if next_state.emergency_turns_left > 0:
            next_state.emergency_turns_left -= 1

    emergency_mode = next_state.emergency_turns_left > 0

    budget, reason = _classify_budget(s)
    if emergency_mode:
        budget = "high"
        reason = "emergency_mode"

    compress_opts = _compression_options_for_budget(budget, emergency_mode, o)
    compress_opts["telemetry"] = o.get("telemetry", False)

    compressed_result = compress_context(items, compress_opts)
    allowed = _external_calls_allowed(budget, emergency_mode, s, o)

    metrics: Telemetry | None = compressed_result.metrics

    return RateLimitGuardDecision(
        items=compressed_result.items,
        budget=budget,
        compressed=compressed_result.compressed,
        emergency_mode=emergency_mode,
        external_calls_allowed=allowed,
        reason=reason,
        state=next_state,
        metrics=metrics,
    )
