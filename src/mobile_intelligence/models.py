from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class SourceName(str, Enum):
    ADDRESS_FIND = "address_find"
    TRACERFY = "tracerfy"
    WEB_RETRIEVAL = "web_retrieval"
    PRONTOHQ = "prontohq"
    ARELLO = "arello"
    LUSHA = "lusha"
    MANUAL = "manual"


class PersonaType(str, Enum):
    PROPERTY_MANAGEMENT = "property_management"
    FIELD_SERVICE = "field_service"
    POOL_SERVICE = "pool_service"
    AUTOMOTIVE = "automotive"
    OTHER = "other"


class LineType(str, Enum):
    MOBILE = "mobile"
    LANDLINE = "landline"
    VOIP = "voip"
    DISCONNECTED = "disconnected"
    UNKNOWN = "unknown"


class ConfidenceLabel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


class Contact(BaseModel):
    contact_id: str
    client_id: str
    first_name: str
    last_name: str
    company_name: str
    company_domain: str | None = None
    linkedin_url: str | None = None
    email: str | None = None
    persona_type: PersonaType | str = PersonaType.OTHER
    state: str | None = None
    address: str | None = None
    known_mobile: str | None = None
    prior_lusha_result: str | None = None
    prior_lusha_correct: str | None = None

    @field_validator("state")
    @classmethod
    def normalize_state(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class CandidateNumber(BaseModel):
    phone_e164: str
    raw_phone: str
    source: SourceName
    source_url: str | None = None
    context: str | None = None
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    line_type: LineType = LineType.UNKNOWN
    carrier: str | None = None
    identity_match_score: int | None = None
    identity_match_passed: bool = False
    validation_cost_usd: float = 0.0
    extraction_cost_usd: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class DiscoveryResult(BaseModel):
    source: SourceName
    candidates: list[CandidateNumber] = Field(default_factory=list)
    cost_usd: float = 0.0
    error: str | None = None
    raw_payload: dict[str, Any] | None = None
    attempted: bool = True
    context_updates: dict[str, Any] = Field(default_factory=dict)


class ScoredCandidate(CandidateNumber):
    confidence_score: int
    confidence_label: ConfidenceLabel
    source_count: int
    sources: list[SourceName]


class EnrichmentResult(BaseModel):
    contact_id: str
    client_id: str
    candidates: list[ScoredCandidate]
    final_top_number: str | None
    final_confidence: ConfidenceLabel
    total_cost_usd: float
    source_errors: dict[str, str] = Field(default_factory=dict)
    discovery_by_source: dict[str, list[str]] = Field(default_factory=dict)
    sources_attempted: list[str] = Field(default_factory=list)
    terminated_at_tier: str | None = None
    resolved_address: str | None = None
    elapsed_seconds: float = 0.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FeedbackOutcome(str, Enum):
    CONNECTED_RIGHT_PERSON = "connected_right_person"
    WRONG_NUMBER = "wrong_number"
    DISCONNECTED = "disconnected"
    VOICEMAIL_MATCHING_NAME = "voicemail_matching_name"
    VOICEMAIL_DIFFERENT_NAME = "voicemail_different_name"
    NO_ANSWER = "no_answer"


class DialFeedback(BaseModel):
    client_id: str
    contact_id: str
    phone_e164: str
    outcome: FeedbackOutcome
    sequence_id: str | None = None
    call_id: str | None = None
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = Field(default_factory=dict)
