from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    phase: str
    version: str = "0.3.0"
    git_sha: str = "unknown"
    build_date: str = "unknown"
    backend_configured: dict[str, bool]


class LivenessResponse(BaseModel):
    status: Literal["alive"]
    service: str
    environment: str
    version: str = "0.3.0"
    git_sha: str = "unknown"


class VersionResponse(BaseModel):
    service: str
    version: str
    git_sha: str
    build_date: str
    environment: str


class ProbeStatusDTO(BaseModel):
    configured: bool
    healthy: bool
    latency_ms: float | None = None
    detail: str


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded"]
    service: str
    environment: str
    config_valid: bool
    config_errors: list[str] = Field(default_factory=list)
    config_warnings: list[str] = Field(default_factory=list)
    checks: dict[str, ProbeStatusDTO]


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


class LogoutResponse(BaseModel):
    status: Literal["logged_out"]
    revoked_tokens: int


class WorkspaceMembershipDTO(BaseModel):
    workspace_id: uuid.UUID
    workspace_name: str
    business_name: str
    role: Literal["owner", "accountant", "reviewer", "viewer"]


class UserDTO(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserDTO
    workspaces: list[WorkspaceMembershipDTO]


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def validate_password_utf8_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must not exceed 72 UTF-8 bytes.")
        return value


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class RegisterRequest(BaseModel):
    email: str
    full_name: str = Field(min_length=2, max_length=160)
    password: str = Field(min_length=8, max_length=72)
    workspace_name: str = Field(min_length=2, max_length=160)
    business_name: str | None = Field(default=None, max_length=200)

    @field_validator("password")
    @classmethod
    def validate_password_utf8_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must not exceed 72 UTF-8 bytes.")
        return value


class WorkspaceSettingsDTO(BaseModel):
    workspace_id: uuid.UUID
    name: str
    business_name: str
    base_currency: str = Field(min_length=3, max_length=3)
    date_format: str
    date_window_days: int = Field(ge=0, le=30)
    fuzzy_threshold: Decimal = Field(ge=Decimal("50.00"), le=Decimal("99.00"))
    auto_match_threshold: Decimal = Field(ge=Decimal("70.00"), le=Decimal("100.00"))
    ambiguity_gap_threshold: Decimal = Field(
        default=Decimal("10.00"), ge=Decimal("1.00"), le=Decimal("50.00")
    )
    ai_suggested_threshold: Decimal = Field(
        default=Decimal("85.00"), ge=Decimal("60.00"), le=Decimal("99.00")
    )
    ai_review_threshold: Decimal = Field(
        default=Decimal("60.00"), ge=Decimal("30.00"), le=Decimal("95.00")
    )
    # Compatibility name for mandatory decision-reason policy on AI matches (not 2FA).
    require_2fa_for_confirm: bool = True


class WorkspaceSettingsUpdateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    business_name: str = Field(min_length=2, max_length=200)
    base_currency: str = Field(min_length=3, max_length=3)
    date_format: Literal["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"]
    date_window_days: int = Field(ge=0, le=30)
    fuzzy_threshold: Decimal = Field(ge=Decimal("50.00"), le=Decimal("99.00"))
    auto_match_threshold: Decimal = Field(ge=Decimal("70.00"), le=Decimal("100.00"))
    ambiguity_gap_threshold: Decimal = Field(
        default=Decimal("10.00"), ge=Decimal("1.00"), le=Decimal("50.00")
    )
    ai_suggested_threshold: Decimal = Field(
        default=Decimal("85.00"), ge=Decimal("60.00"), le=Decimal("99.00")
    )
    ai_review_threshold: Decimal = Field(
        default=Decimal("60.00"), ge=Decimal("30.00"), le=Decimal("95.00")
    )
    require_2fa_for_confirm: bool | None = None


class CsvPreviewResponse(BaseModel):
    filename: str
    headers: list[str]
    sample_rows: list[dict[str, str]]
    suggested_mapping: dict[str, str]
    detected_row_count: int


class ImportRecordDTO(BaseModel):
    id: uuid.UUID
    source_type: Literal["bank_statement", "ledger"]
    filename: str
    source_stream: str | None = None
    file_sha256: str
    file_size_bytes: int
    row_count: int
    duplicate_rows_skipped: int
    status: Literal["pending", "processing", "completed", "failed"]
    error_summary: str | None = None
    created_at: datetime


class BankLineDTO(BaseModel):
    id: uuid.UUID
    statement_id: uuid.UUID
    account_identifier: str | None = None
    external_tx_id: str | None = None
    tx_date: date
    description_raw: str
    description_normalized: str
    amount: Decimal
    raw_amount_str: str
    direction: Literal["credit", "debit"]
    raw_direction_str: str | None = None
    reference_number: str | None = None
    source_row_number: int
    occurrence_index: int
    reconciliation_status: Literal[
        "unmatched", "auto_matched", "needs_review", "ai_suggested", "confirmed", "rejected"
    ]


class LedgerEntryDTO(BaseModel):
    id: uuid.UUID
    statement_id: uuid.UUID
    account_identifier: str | None = None
    entry_identifier: str
    invoice_reference: str | None = None
    counterparty_name: str
    tx_date: date
    amount: Decimal
    raw_amount_str: str
    direction: Literal["credit", "debit"]
    raw_direction_str: str | None = None
    payment_status: Literal["open", "partial", "paid"]
    source_row_number: int
    occurrence_index: int
    is_reconciled: bool


class ReconciliationRunRequest(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class ReconciliationRunDTO(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    triggered_by: uuid.UUID
    celery_task_id: str | None = None
    idempotency_key: str | None = None
    status: Literal["pending", "processing", "completed", "failed"]
    total_processed: int
    auto_matched_count: int
    review_count: int
    unmatched_count: int
    ai_invoked_count: int
    duration_ms: int | None = None
    error_message: str | None = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime
    completed_at: datetime | None = None


class MatchRecordDTO(BaseModel):
    id: uuid.UUID
    bank_line: BankLineDTO
    ledger_entry: LedgerEntryDTO | None = None
    match_stage: Literal[
        "stage_1_exact", "stage_2_amount_date", "stage_3_fuzzy", "stage_4_ai", "manual"
    ]
    status: Literal[
        "auto_matched", "needs_review", "ai_suggested", "confirmed", "rejected", "unmatched"
    ]
    confidence_score: Decimal
    evidence: dict[str, Any]
    decision_reason: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class AIAssistDispatchResponse(BaseModel):
    run_id: uuid.UUID
    celery_task_id: str | None = None
    status: Literal["queued", "completed"]
    model_identifier: str
    prompt_version: str
    message: str


class AISuggestionLogDTO(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID | None = None
    bank_line_id: uuid.UUID
    match_id: uuid.UUID | None = None
    status: Literal["pending", "processing", "completed", "skipped", "failed", "rejected_output"]
    model_identifier: str
    prompt_version: str
    candidate_ids_supplied: list[str]
    selected_candidate_id: uuid.UUID | None = None
    model_confidence_score: Decimal | None = None
    backend_confidence_score: Decimal | None = None
    decision_status: str | None = None
    explanation: str | None = None
    supporting_evidence: list[str] = Field(default_factory=list)
    uncertainty_flags: list[str] = Field(default_factory=list)
    error_category: str | None = None
    error_message: str | None = None
    processed_at: datetime


class MatchDecisionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ManualMatchRequest(BaseModel):
    bank_line_id: uuid.UUID
    ledger_entry_id: uuid.UUID
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def validate_non_blank_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Manual match reason must contain at least 3 non-whitespace characters.")
        return cleaned


class AuditEventDTO(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    actor_user_id: uuid.UUID | None = None
    actor_type: Literal["system", "user"]
    actor_status: Literal["system", "user", "deleted_user"]
    actor_email: str | None = None
    actor_display: str
    entity_type: str
    entity_id: uuid.UUID
    action: str
    summary: str
    previous_value: dict[str, Any] | None = None
    updated_value: dict[str, Any] | None = None
    reason: str | None = None
    payload_redacted: bool = False
    created_at: datetime


class AuditEventListResponse(BaseModel):
    items: list[AuditEventDTO]
    total: int
    limit: int
    offset: int


class DateFilterSemanticsDTO(BaseModel):
    date_from: date | None = None
    date_to: date | None = None
    bank_and_match_date_field: Literal["bank_lines.tx_date"] = "bank_lines.tx_date"
    ledger_date_field: Literal["ledger_entries.tx_date"] = "ledger_entries.tx_date"


class MatchRecordCountsDTO(BaseModel):
    active_auto_matched: int
    active_confirmed: int
    active_total: int
    open_needs_review: int
    open_ai_suggested: int
    open_unmatched_records: int
    historical_rejected: int


class CurrencyFinancialSummaryDTO(BaseModel):
    currency: str
    is_unknown_currency: bool
    bank_transaction_count: int
    ledger_entry_count: int
    bank_inflows: Decimal
    bank_outflows: Decimal
    bank_net_amount: Decimal
    unreconciled_bank_count: int
    unreconciled_bank_inflows: Decimal
    unreconciled_bank_outflows: Decimal
    unreconciled_bank_net_amount: Decimal
    ledger_inflows: Decimal
    ledger_outflows: Decimal
    ledger_net_amount: Decimal
    unreconciled_ledger_count: int
    unreconciled_ledger_inflows: Decimal
    unreconciled_ledger_outflows: Decimal
    unreconciled_ledger_net_amount: Decimal


class ReconciliationSummaryDTO(BaseModel):
    workspace_id: uuid.UUID
    workspace_base_currency: str
    date_filter_semantics: DateFilterSemanticsDTO
    total_bank_transactions: int
    matched_transactions: int
    needs_review_transactions: int
    unmatched_transactions: int
    auto_matched_transactions: int
    confirmed_transactions: int
    needs_review_only_transactions: int
    ai_suggested_transactions: int
    bank_status_counts: dict[str, int]
    reconciliation_progress_pct: float
    reconciliation_rate_pct: Decimal
    total_ledger_entries: int
    reconciled_ledger_entries: int
    unreconciled_ledger_entries: int
    ledger_reconciliation_rate_pct: Decimal
    ledger_payment_status_counts: dict[str, int]
    match_record_counts: MatchRecordCountsDTO
    stage_breakdown: dict[str, int]
    currencies_detected: list[str]
    has_multiple_currencies: bool
    has_unknown_currency: bool
    currency_breakdown: list[CurrencyFinancialSummaryDTO]
