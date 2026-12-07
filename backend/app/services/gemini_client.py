from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

try:
    from google import genai  # type: ignore[import-not-found]
    from google.genai import types as genai_types  # type: ignore[import-not-found]

    GOOGLE_GENAI_AVAILABLE = True
except ImportError:  # pragma: no cover - absent in dependency-free sandbox
    genai = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]
    GOOGLE_GENAI_AVAILABLE = False

try:
    from app.core.config import (
        DEFAULT_GEMINI_MODEL,
        DEPRECATED_GEMINI_MODELS,
        normalize_gemini_model,
    )
except ImportError:  # pragma: no cover - pydantic_settings absent in pure-stdlib sandbox
    DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
    DEPRECATED_GEMINI_MODELS = frozenset(
        {
            "gemini-1.5-flash",
            "gemini-1.5-pro",
            "gemini-pro",
            "gemini-2.0-flash",
            "gemini-2.0-pro",
            "gemini-2.0-flash-thinking",
        }
    )

    def normalize_gemini_model(raw: str | None) -> str:
        cleaned = (raw or "").strip()
        if cleaned.startswith("models/"):
            cleaned = cleaned[len("models/") :].strip()
        return cleaned or DEFAULT_GEMINI_MODEL


class GeminiError(Exception):
    """Base error for Phase 4 Gemini API integration with explicit retry classification."""

    def __init__(self, category: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.retryable = retryable


class GeminiUnavailableError(GeminiError):
    """Raised when GEMINI_API_KEY is missing or google-genai SDK is unavailable."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(category, message, retryable=False)


class GeminiRateLimitError(GeminiError):
    """Raised on HTTP 429 / RESOURCE_EXHAUSTED from Gemini API."""

    def __init__(self, message: str) -> None:
        super().__init__("RATE_LIMITED", message, retryable=True)


class GeminiTimeoutError(GeminiError):
    """Raised when a Gemini request exceeds the configured timeout."""

    def __init__(self, message: str) -> None:
        super().__init__("TIMEOUT", message, retryable=True)


class GeminiTransientApiError(GeminiError):
    """Raised on transient upstream 5xx / network errors."""

    def __init__(self, message: str) -> None:
        super().__init__("UPSTREAM_API_ERROR", message, retryable=True)


class GeminiPermanentApiError(GeminiError):
    """Raised on non-retryable 4xx API errors (invalid model, bad key, denied)."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(category, message, retryable=False)


class GeminiResponseValidationError(GeminiError):
    """Raised when Gemini returns invalid JSON, out-of-range fields, or unknown candidate IDs."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(category, message, retryable=False)


AI_SYSTEM_INSTRUCTION = (
    "You are ReconcileIQ's advisory accounting reconciliation analyst. "
    "Evaluate ONE unresolved bank transaction against the pre-filtered ledger candidates supplied. "
    "All candidates already match signed amount, direction, and account constraints. "
    "Select the single most likely candidate_id ONLY from the provided candidate list, or return null if "
    "multiple candidates are indistinguishable or none is sufficiently supported. "
    "Never invent candidate IDs. Return strict JSON matching the output schema."
)

GEMINI_RESPONSE_JSON_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": [
        "bank_line_id",
        "selected_candidate_id",
        "confidence_score",
        "explanation",
        "supporting_evidence",
        "uncertainty_flags",
        "model_identifier",
    ],
    "properties": {
        "bank_line_id": {
            "type": "STRING",
            "description": "Exact bank_line_id provided in the request payload.",
        },
        "selected_candidate_id": {
            "type": "STRING",
            "nullable": True,
            "description": "Exact ledger_entry_id from candidates, or null if ambiguous/none.",
        },
        "confidence_score": {
            "type": "NUMBER",
            "description": "Advisory confidence score between 0 and 100.",
        },
        "explanation": {
            "type": "STRING",
            "description": "Concise 1-2 sentence rationale citing merchant/date/reference clues.",
        },
        "supporting_evidence": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "Specific factual clues connecting the bank line and selected candidate.",
        },
        "uncertainty_flags": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "Any ambiguity, date lag, or missing-reference caveats.",
        },
        "model_identifier": {
            "type": "STRING",
            "description": "Model name used for this suggestion.",
        },
    },
}


def build_ai_disambiguation_prompt(request_payload: dict[str, Any]) -> str:
    """Serialize minimal transaction + candidate JSON for Gemini structured output."""
    return (
        "Analyze the unresolved bank transaction and the eligible ledger candidates below.\n"
        "Return strict JSON matching the schema. Set selected_candidate_id to null if uncertain.\n\n"
        f"{json.dumps(request_payload, separators=(',', ':'), sort_keys=True)}"
    )


@dataclass(frozen=True)
class GeminiClientConfig:
    api_key: str | None
    model_name: str
    timeout_seconds: float


def load_gemini_client_config() -> GeminiClientConfig:
    api_key = os.getenv("GEMINI_API_KEY")
    model_name = os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    timeout_raw = os.getenv("GEMINI_TIMEOUT_SECONDS")
    timeout_seconds = float(timeout_raw) if timeout_raw else 20.0

    try:
        from app.core.config import get_settings

        settings = get_settings()
        api_key = settings.GEMINI_API_KEY or api_key
        model_name = settings.GEMINI_MODEL or model_name
        timeout_seconds = float(settings.GEMINI_TIMEOUT_SECONDS or timeout_seconds)
    except ImportError:  # pragma: no cover - pydantic_settings absent in pure-stdlib sandbox
        pass

    return GeminiClientConfig(
        api_key=api_key.strip() if api_key and api_key.strip() else None,
        model_name=normalize_gemini_model(model_name),
        timeout_seconds=timeout_seconds,
    )


class GoogleGeminiDisambiguationClient:
    """Server-side adapter around the official `google-genai` Python SDK."""

    def __init__(self, config: GeminiClientConfig | None = None) -> None:
        self.config = config or load_gemini_client_config()

    @property
    def model_name(self) -> str:
        return self.config.model_name

    def generate_disambiguation_json(self, request_payload: dict[str, Any]) -> str:
        """Call Google Gemini API with structured JSON schema and return raw JSON text."""
        normalized_model = normalize_gemini_model(self.config.model_name)
        if normalized_model.lower() in DEPRECATED_GEMINI_MODELS:
            raise GeminiPermanentApiError(
                "MODEL_UNAVAILABLE",
                f"Gemini model '{normalized_model}' is deprecated/unsupported; update GEMINI_MODEL to '{DEFAULT_GEMINI_MODEL}'.",
            )
        if not self.config.api_key:
            raise GeminiUnavailableError(
                "MISSING_CREDENTIALS",
                "GEMINI_API_KEY is not configured on the server.",
            )
        if not GOOGLE_GENAI_AVAILABLE or genai is None or genai_types is None:
            raise GeminiUnavailableError(
                "SDK_NOT_INSTALLED",
                "google-genai Python SDK is not installed in this environment.",
            )

        timeout_ms = max(1000, int(self.config.timeout_seconds * 1000))
        client = genai.Client(
            api_key=self.config.api_key,
            http_options=genai_types.HttpOptions(
                timeout=timeout_ms,
                headers={"User-Agent": "aistudio-build"},
            ),
        )
        prompt = build_ai_disambiguation_prompt(request_payload)

        try:
            response = client.models.generate_content(
                model=normalized_model,
                contents=prompt,
                config=genai_types.GenerateContentConfig(
                    system_instruction=AI_SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=GEMINI_RESPONSE_JSON_SCHEMA,
                ),
            )
        except TimeoutError as exc:
            raise GeminiTimeoutError(f"Gemini request timed out: {exc}") from exc
        except Exception as exc:
            raise classify_gemini_sdk_exception(exc) from exc

        raw_text = getattr(response, "text", None)
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise GeminiResponseValidationError(
                "INVALID_JSON",
                "Gemini API returned an empty response body.",
            )
        return raw_text.strip()


def classify_gemini_sdk_exception(exc: Exception) -> GeminiError:
    """Map google-genai SDK / transport exceptions to retryable vs permanent GeminiError."""
    if isinstance(exc, GeminiError):
        return exc

    msg = str(exc)
    lower = msg.lower()
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)

    if isinstance(exc, TimeoutError) or "timeout" in lower or "timed out" in lower or "deadline" in lower:
        return GeminiTimeoutError(f"Gemini API timeout: {msg[:300]}")
    if status_code == 429 or "429" in lower or "resource_exhausted" in lower or "rate limit" in lower:
        return GeminiRateLimitError(f"Gemini API rate limited: {msg[:300]}")
    if status_code == 404 or any(
        tok in lower for tok in ("not_found", "not found", "unsupported model", "is not supported for")
    ):
        return GeminiPermanentApiError(
            "MODEL_UNAVAILABLE",
            f"Configured GEMINI_MODEL is unavailable or unsupported ({msg[:240]}). Update GEMINI_MODEL to '{DEFAULT_GEMINI_MODEL}'.",
        )
    if status_code in (400, 401, 403) or any(
        tok in lower for tok in ("permission_denied", "api_key_invalid", "invalid argument")
    ):
        return GeminiPermanentApiError("API_CONFIGURATION_ERROR", f"Gemini configuration/auth error: {msg[:300]}")
    if status_code in (500, 502, 503, 504) or any(
        tok in lower for tok in ("unavailable", "connection", "503", "502", "500", "reset")
    ):
        return GeminiTransientApiError(f"Gemini transient upstream error: {msg[:300]}")
    return GeminiTransientApiError(f"Gemini API invocation error: {msg[:300]}")
