from __future__ import annotations

from pathlib import Path

import pytest

from mobile_intelligence.config import Settings
from mobile_intelligence.models import (
    CandidateNumber,
    Contact,
    DiscoveryResult,
    LineType,
    SourceName,
)
from mobile_intelligence.orchestrator import EnrichmentOrchestrator
from mobile_intelligence.scoring import score_candidates
from mobile_intelligence.sources import (
    DiscoverySource,
    WebRetrievalResponse,
    WebRetrievalSource,
)
from mobile_intelligence.storage import Storage
from mobile_intelligence.validation import TwilioLookupValidator


class StaticSource(DiscoverySource):
    name = SourceName.WEB_RETRIEVAL

    async def discover(self, contact: Contact) -> DiscoveryResult:
        return DiscoveryResult(
            source=self.name,
            candidates=[
                CandidateNumber(
                    phone_e164="+15555550100",
                    raw_phone="(555) 555-0100",
                    source=SourceName.WEB_RETRIEVAL,
                    source_url="https://example.com/team",
                    context="Personal mobile listed near contact name.",
                )
            ],
            cost_usd=0.012,
        )


class StaticValidator:
    async def validate(
        self, candidate: CandidateNumber, contact: Contact
    ) -> CandidateNumber:
        candidate.line_type = LineType.MOBILE
        candidate.identity_match_score = 92
        candidate.identity_match_passed = True
        candidate.validation_cost_usd = 0.108
        return candidate


class FakeWebAdapter:
    async def search(self, contact: Contact) -> WebRetrievalResponse:
        return WebRetrievalResponse(
            items=[
                {
                    "url": "https://directory.example/staff",
                    "text": f"{contact.first_name} {contact.last_name} direct cell: (555) 555-0188",
                }
            ],
            cost_usd=0.012,
        )


@pytest.mark.asyncio
async def test_orchestrator_returns_ranked_result_and_logs_cost(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "engine.db")
    await storage.initialize()
    orchestrator = EnrichmentOrchestrator(
        sources=[StaticSource()],
        validator=StaticValidator(),
        storage=storage,
        settings=Settings(database_url=f"sqlite:///{tmp_path / 'engine.db'}"),
    )

    result = await orchestrator.enrich(
        Contact(
            contact_id="c-1",
            client_id="acme_services",
            first_name="Jamie",
            last_name="Rivers",
            company_name="Acme Machine",
            company_domain="acme.example",
            persona_type="pool_service",
            state="CA",
        )
    )

    assert result.final_top_number == "+15555550100"
    assert result.final_confidence == "high"
    assert result.total_cost_usd == pytest.approx(0.12)
    assert result.terminated_at_tier == "default"

    costs = await storage.list_costs(client_id="acme_services")
    assert len(costs) == 2
    assert {row["source"] for row in costs} == {"web_retrieval", "twilio_lookup"}


def test_scoring_prefers_identity_match_and_multi_source_corroboration() -> None:
    candidates = [
        CandidateNumber(
            phone_e164="+15555550100",
            raw_phone="555-555-0100",
            source=SourceName.WEB_RETRIEVAL,
            line_type=LineType.MOBILE,
            identity_match_passed=False,
        ),
        CandidateNumber(
            phone_e164="+15555550101",
            raw_phone="555-555-0101",
            source=SourceName.PRONTOHQ,
            line_type=LineType.MOBILE,
            identity_match_passed=True,
            identity_match_score=88,
        ),
        CandidateNumber(
            phone_e164="+15555550100",
            raw_phone="555-555-0100",
            source=SourceName.ARELLO,
            line_type=LineType.MOBILE,
            identity_match_passed=False,
        ),
    ]

    scored = score_candidates(candidates)

    assert scored[0].phone_e164 == "+15555550101"
    assert scored[0].confidence_label == "high"
    assert scored[1].phone_e164 == "+15555550100"
    assert scored[1].source_count == 2


def test_web_retrieval_source_uses_http_v2_search_contract() -> None:
    source = WebRetrievalSource(
        Settings(
            web_retrieval_base_url="https://search-gateway.example",
            web_retrieval_api_key="secret",
        )
    )
    request = source.build_search_request(
        Contact(
            contact_id="c-2",
            client_id="northwind_field",
            first_name="Alex",
            last_name="Morgan",
            company_name="Morgan Utilities",
            company_domain="morgan.example",
            persona_type="field_service",
            state="TX",
        )
    )

    assert request.url == "https://search-gateway.example/v2/search"
    assert request.headers["Authorization"] == "Bearer secret"
    assert "Alex Morgan" in request.json["query"]
    assert request.json["limit"] == 5


@pytest.mark.asyncio
async def test_pluggable_web_retrieval_adapter_extracts_candidates_offline() -> None:
    source = WebRetrievalSource(
        Settings(mock_external_apis=True),
        adapter=FakeWebAdapter(),
    )
    result = await source.discover(
        Contact(
            contact_id="c-web",
            client_id="acme_services",
            first_name="Sam",
            last_name="Patel",
            company_name="Patel Aquatics",
        )
    )
    assert result.cost_usd == pytest.approx(0.012)
    assert [c.phone_e164 for c in result.candidates] == ["+15555550188"]


@pytest.mark.asyncio
async def test_twilio_validator_sqlite_cache_zeroes_repeat_cost(tmp_path: Path) -> None:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'cache.db'}",
        mock_external_apis=True,
    )
    storage = Storage(settings.database_url)
    await storage.initialize()
    validator = TwilioLookupValidator(settings, storage)
    contact = Contact(
        contact_id="c-cache",
        client_id="acme_services",
        first_name="Jamie",
        last_name="Rivers",
        company_name="Rivers Pool",
    )
    first = await validator.validate(
        CandidateNumber(
            phone_e164="+15555550100",
            raw_phone="555-555-0100",
            source=SourceName.TRACERFY,
        ),
        contact,
    )
    second = await validator.validate(
        CandidateNumber(
            phone_e164="+15555550100",
            raw_phone="555-555-0100",
            source=SourceName.WEB_RETRIEVAL,
        ),
        contact,
    )
    assert first.validation_cost_usd == pytest.approx(0.108)
    assert second.validation_cost_usd == 0.0
    assert second.source == SourceName.WEB_RETRIEVAL
    assert second.identity_match_passed is True
