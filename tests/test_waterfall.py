"""Tier-by-tier waterfall behavior: early termination, address pass-through, cache dedupe."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobile_intelligence.config import Settings
from mobile_intelligence.models import (
    CandidateNumber,
    ConfidenceLabel,
    Contact,
    DiscoveryResult,
    LineType,
    SourceName,
)
from mobile_intelligence.orchestrator import EnrichmentOrchestrator
from mobile_intelligence.sources import DiscoverySource, Tier
from mobile_intelligence.storage import Storage


class _RecordingValidator:
    """Validator recording every call to prove zero duplicate billing across tiers."""

    def __init__(
        self, line_type: LineType = LineType.MOBILE, identity_passed: bool = True
    ):
        self.calls: list[str] = []
        self.line_type = line_type
        self.identity_passed = identity_passed

    async def validate(
        self, candidate: CandidateNumber, contact: Contact
    ) -> CandidateNumber:
        self.calls.append(candidate.phone_e164)
        candidate.line_type = self.line_type
        candidate.identity_match_score = 90 if self.identity_passed else 30
        candidate.identity_match_passed = self.identity_passed
        candidate.validation_cost_usd = 0.108
        return candidate


class _AddressFindStub(DiscoverySource):
    name = SourceName.ADDRESS_FIND

    async def discover(self, contact: Contact) -> DiscoveryResult:
        return DiscoveryResult(
            source=self.name,
            cost_usd=0.01,
            context_updates={"address": "123 Main St, Austin TX"},
        )


class _TracerfyStub(DiscoverySource):
    """Returns a candidate only when the contact has an address attached."""

    name = SourceName.TRACERFY

    def __init__(self, phone: str = "+15555550140"):
        self.phone = phone
        self.address_seen: str | None = None

    async def discover(self, contact: Contact) -> DiscoveryResult:
        self.address_seen = contact.address
        if not contact.address:
            return DiscoveryResult(source=self.name, attempted=False)
        return DiscoveryResult(
            source=self.name,
            candidates=[
                CandidateNumber(
                    phone_e164=self.phone,
                    raw_phone=self.phone,
                    source=self.name,
                    context="Skip-traced from address.",
                )
            ],
            cost_usd=0.05,
        )


class _StaticDiscoverer(DiscoverySource):
    """Always returns a single named phone for the configured source."""

    def __init__(self, *, name: SourceName, phone: str):
        self.name = name
        self.phone = phone

    async def discover(self, contact: Contact) -> DiscoveryResult:
        return DiscoveryResult(
            source=self.name,
            candidates=[
                CandidateNumber(
                    phone_e164=self.phone,
                    raw_phone=self.phone,
                    source=self.name,
                )
            ],
            cost_usd=0.012,
        )


def _make_contact(**overrides: object) -> Contact:
    base: dict[str, object] = {
        "contact_id": "c-1",
        "client_id": "acme_services",
        "first_name": "Jamie",
        "last_name": "Rivers",
        "company_name": "Rivers Pool",
        "persona_type": "pool_service",
        "state": "CA",
    }
    base.update(overrides)
    return Contact(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_address_find_resolved_address_flows_to_tracerfy(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "engine.db")
    await storage.initialize()
    tracerfy = _TracerfyStub()
    orchestrator = EnrichmentOrchestrator(
        tiers=[
            Tier(name="address_find", sources=[_AddressFindStub()]),
            Tier(name="tracerfy", sources=[tracerfy]),
        ],
        validator=_RecordingValidator(),
        storage=storage,
        settings=Settings(database_url=f"sqlite:///{tmp_path / 'engine.db'}"),
    )

    result = await orchestrator.enrich(_make_contact())

    assert tracerfy.address_seen == "123 Main St, Austin TX"
    assert result.resolved_address == "123 Main St, Austin TX"
    assert result.terminated_at_tier == "tracerfy"
    assert result.final_top_number == "+15555550140"
    assert result.final_confidence == "high"


@pytest.mark.asyncio
async def test_high_confidence_at_tracerfy_short_circuits_later_tiers(
    tmp_path: Path,
) -> None:
    storage = Storage(tmp_path / "engine.db")
    await storage.initialize()
    multi_source_called = _StaticDiscoverer(
        name=SourceName.WEB_RETRIEVAL, phone="+15555550199"
    )
    lusha = _StaticDiscoverer(name=SourceName.LUSHA, phone="+15555550200")
    validator = _RecordingValidator()

    orchestrator = EnrichmentOrchestrator(
        tiers=[
            Tier(name="address_find", sources=[_AddressFindStub()]),
            Tier(name="tracerfy", sources=[_TracerfyStub()]),
            Tier(name="multi_source", sources=[multi_source_called]),
            Tier(name="lusha", sources=[lusha]),
        ],
        validator=validator,
        storage=storage,
        settings=Settings(database_url=f"sqlite:///{tmp_path / 'engine.db'}"),
    )

    result = await orchestrator.enrich(_make_contact())

    assert result.terminated_at_tier == "tracerfy"
    assert SourceName.WEB_RETRIEVAL.value not in result.discovery_by_source
    assert SourceName.LUSHA.value not in result.discovery_by_source
    assert validator.calls == ["+15555550140"]


@pytest.mark.asyncio
async def test_waterfall_falls_through_to_lusha_when_earlier_tiers_miss(
    tmp_path: Path,
) -> None:
    storage = Storage(tmp_path / "engine.db")
    await storage.initialize()
    no_match_validator = _RecordingValidator(
        line_type=LineType.LANDLINE, identity_passed=False
    )
    orchestrator = EnrichmentOrchestrator(
        tiers=[
            Tier(name="tracerfy", sources=[_TracerfyStub()]),
            Tier(name="multi_source", sources=[]),
            Tier(
                name="lusha",
                sources=[_StaticDiscoverer(name=SourceName.LUSHA, phone="+15555550160")],
            ),
        ],
        validator=no_match_validator,
        storage=storage,
        settings=Settings(database_url=f"sqlite:///{tmp_path / 'engine.db'}"),
    )

    result = await orchestrator.enrich(_make_contact())

    assert SourceName.LUSHA.value in result.sources_attempted
    assert SourceName.TRACERFY.value not in result.sources_attempted
    assert result.final_top_number == "+15555550160"
    assert result.terminated_at_tier is None
    assert result.final_confidence in {ConfidenceLabel.LOW, ConfidenceLabel.NONE}


@pytest.mark.asyncio
async def test_validation_cache_prevents_double_billing_and_preserves_corroboration(
    tmp_path: Path,
) -> None:
    """Same phone surfaced by Tracerfy and Web Retrieval validates once and corroborates."""
    storage = Storage(tmp_path / "engine.db")
    await storage.initialize()
    shared_phone = "+15555550140"
    validator = _RecordingValidator(line_type=LineType.MOBILE, identity_passed=False)

    orchestrator = EnrichmentOrchestrator(
        tiers=[
            Tier(
                name="tracerfy",
                sources=[
                    _StaticDiscoverer(name=SourceName.TRACERFY, phone=shared_phone)
                ],
            ),
            Tier(
                name="multi_source",
                sources=[
                    _StaticDiscoverer(name=SourceName.WEB_RETRIEVAL, phone=shared_phone)
                ],
            ),
        ],
        validator=validator,
        storage=storage,
        settings=Settings(database_url=f"sqlite:///{tmp_path / 'engine.db'}"),
    )

    result = await orchestrator.enrich(_make_contact())

    assert validator.calls == [shared_phone]
    assert result.candidates[0].source_count == 2
    assert set(result.candidates[0].sources) == {
        SourceName.TRACERFY,
        SourceName.WEB_RETRIEVAL,
    }
