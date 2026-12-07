from __future__ import annotations

import hashlib
from typing import Any

import httpx

from mobile_intelligence.config import Settings
from mobile_intelligence.models import CandidateNumber, Contact, LineType
from mobile_intelligence.storage import Storage


class TwilioLookupValidator:
    def __init__(self, settings: Settings, storage: Storage) -> None:
        self.settings = settings
        self.storage = storage

    async def validate(self, candidate: CandidateNumber, contact: Contact) -> CandidateNumber:
        cache_key = validation_cache_key(
            candidate.phone_e164, contact.first_name, contact.last_name
        )
        cached = await self.storage.get_cached_validation(cache_key)
        if cached:
            cached.source = candidate.source
            cached.source_url = candidate.source_url
            cached.context = candidate.context
            cached.validation_cost_usd = 0.0
            return cached

        if self.settings.mock_external_apis or not self._has_twilio_auth():
            validated = mock_validate(candidate)
        else:
            validated = await self._validate_with_twilio(candidate, contact)

        await self.storage.cache_validation(cache_key, validated)
        return validated

    async def _validate_with_twilio(
        self, candidate: CandidateNumber, contact: Contact
    ) -> CandidateNumber:
        url = f"{self.settings.twilio_lookup_url}/{candidate.phone_e164}"
        auth = self._twilio_auth()
        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            line_response = await client.get(
                url,
                auth=auth,
                params={"Fields": "line_type_intelligence"},
            )
            line_response.raise_for_status()
            line_payload = line_response.json()

        line_type = parse_line_type(line_payload)
        candidate.line_type = line_type
        candidate.carrier = (
            line_payload.get("line_type_intelligence", {}).get("carrier_name")
            if isinstance(line_payload.get("line_type_intelligence"), dict)
            else None
        )
        candidate.validation_cost_usd = 0.008
        if line_type != LineType.MOBILE:
            return candidate

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            identity_response = await client.get(
                url,
                auth=auth,
                params={
                    "Fields": "identity_match",
                    "FirstName": contact.first_name,
                    "LastName": contact.last_name,
                },
            )
            identity_response.raise_for_status()
            identity_payload = identity_response.json()

        score = parse_identity_score(identity_payload)
        candidate.identity_match_score = score
        candidate.identity_match_passed = score >= self.settings.identity_match_min_score
        candidate.validation_cost_usd += 0.10
        return candidate

    def _has_twilio_auth(self) -> bool:
        return bool(
            (self.settings.twilio_account_sid and self.settings.twilio_auth_token)
            or (self.settings.twilio_api_key_sid and self.settings.twilio_api_key_secret)
        )

    def _twilio_auth(self) -> tuple[str, str]:
        if self.settings.twilio_api_key_sid and self.settings.twilio_api_key_secret:
            return (self.settings.twilio_api_key_sid, self.settings.twilio_api_key_secret)
        return (
            self.settings.twilio_account_sid or "",
            self.settings.twilio_auth_token or "",
        )


def validation_cache_key(phone_e164: str, first_name: str, last_name: str) -> str:
    value = f"{phone_e164}|{first_name.strip().lower()}|{last_name.strip().lower()}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def mock_validate(candidate: CandidateNumber) -> CandidateNumber:
    candidate.line_type = LineType.MOBILE
    candidate.carrier = "mock-carrier"
    candidate.identity_match_score = 85
    candidate.identity_match_passed = True
    candidate.validation_cost_usd = 0.108
    return candidate


def parse_line_type(payload: dict[str, Any]) -> LineType:
    value = payload.get("line_type") or payload.get("type")
    if not value and isinstance(payload.get("line_type_intelligence"), dict):
        value = payload["line_type_intelligence"].get("type")
    try:
        return LineType(str(value).lower())
    except ValueError:
        return LineType.UNKNOWN


def parse_identity_score(payload: dict[str, Any]) -> int:
    identity = payload.get("identity_match")
    if isinstance(identity, dict):
        for key in ("summary_score", "match_score", "score"):
            value = identity.get(key)
            if value is not None:
                return int(value)
    if "match_score" in payload:
        return int(payload["match_score"])
    return 0
