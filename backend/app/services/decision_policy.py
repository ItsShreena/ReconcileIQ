from __future__ import annotations

MIN_DECISION_REASON_LENGTH = 3


class DecisionReasonRequiredError(ValueError):
    """Raised when workspace policy requires a non-blank decision reason."""


def is_stage4_ai_match(*, match_stage: str, match_status: str) -> bool:
    """Identify AI-suggested or Stage 4 AI-originated matches from persisted Match fields."""
    return match_status == "ai_suggested" or match_stage == "stage_4_ai"


def validate_decision_reason_policy(
    *,
    require_decision_reason: bool,
    match_stage: str,
    match_status: str,
    reason: str | None,
    action: str,
) -> str | None:
    """Enforce workspace decision-reason policy for AI-suggested / Stage 4 AI matches.

    Note: Backed by `Workspace.require_2fa_for_confirm` for API/schema compatibility;
    this policy enforces a mandatory written audit reason, not two-factor authentication.
    Ordinary deterministic matches preserve optional reason behavior.
    """
    cleaned = reason.strip() if reason is not None else ""
    if require_decision_reason and is_stage4_ai_match(
        match_stage=match_stage,
        match_status=match_status,
    ):
        if len(cleaned) < MIN_DECISION_REASON_LENGTH:
            verb = "confirming" if action == "confirm" else "rejecting"
            raise DecisionReasonRequiredError(
                f"A non-blank decision reason of at least {MIN_DECISION_REASON_LENGTH} characters "
                f"is required when {verb} an AI-suggested or Stage 4 AI match."
            )
    return cleaned if cleaned else None
