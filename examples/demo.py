#!/usr/bin/env python3
"""Offline end-to-end demo for mobile-intel-waterfall.

Demonstrates with zero external API keys (MOCK_EXTERNAL_APIS=true):
1. Four-tier early-stopping discovery waterfall (Address Find -> Tracerfy ->
   Multi-source with pluggable WebRetrievalAdapter -> Lusha fallback).
2. Cross-tier Twilio Lookup Line Type + Identity Match cache deduplication
   (zero duplicate API billing within a run and across repeat runs).
3. SQLite unit-cost ledger with per-client, per-contact, per-tier attribution.
4. Dial-outcome feedback capture and finite-sample calibration summary.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from mobile_intelligence import (
    CandidateNumber,
    Contact,
    DialFeedback,
    DiscoveryResult,
    DiscoverySource,
    EnrichmentOrchestrator,
    FeedbackOutcome,
    LineType,
    Settings,
    SourceName,
    Storage,
    Tier,
    TwilioLookupValidator,
    WebRetrievalResponse,
    WebRetrievalSource,
)


class _DemoAddressFind(DiscoverySource):
    name = SourceName.ADDRESS_FIND

    def __init__(self, addresses: dict[str, str]) -> None:
        self.addresses = addresses

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if contact.address:
            return DiscoveryResult(source=self.name, attempted=False)
        resolved = self.addresses.get(contact.contact_id)
        if not resolved:
            return DiscoveryResult(source=self.name, cost_usd=0.0)
        return DiscoveryResult(
            source=self.name,
            cost_usd=0.01,
            context_updates={"address": resolved},
        )


class _DemoTracerfy(DiscoverySource):
    name = SourceName.TRACERFY

    def __init__(self, phones: dict[str, str]) -> None:
        self.phones = phones

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if not contact.address:
            return DiscoveryResult(source=self.name, attempted=False)
        phone = self.phones.get(contact.contact_id)
        if not phone:
            return DiscoveryResult(source=self.name, cost_usd=0.0)
        return DiscoveryResult(
            source=self.name,
            candidates=[
                CandidateNumber(
                    phone_e164=phone,
                    raw_phone=phone,
                    source=self.name,
                    context="Skip-trace record tied to resolved address.",
                )
            ],
            cost_usd=0.05,
        )


class _DemoWebAdapter:
    """Pluggable Tier-3 WebRetrievalAdapter returning offline public directory pages."""

    def __init__(self, pages: dict[str, list[dict[str, str]]]) -> None:
        self.pages = pages

    async def search(self, contact: Contact) -> WebRetrievalResponse:
        items = self.pages.get(contact.contact_id, [])
        return WebRetrievalResponse(
            items=items,
            cost_usd=0.012 if items else 0.0,
        )


class _DemoLusha(DiscoverySource):
    name = SourceName.LUSHA

    def __init__(self) -> None:
        self.calls = 0

    async def discover(self, contact: Contact) -> DiscoveryResult:
        self.calls += 1
        return DiscoveryResult(
            source=self.name,
            candidates=[
                CandidateNumber(
                    phone_e164="+15555550199",
                    raw_phone="(555) 555-0199",
                    source=self.name,
                    context="Lusha fallback record.",
                )
            ],
            cost_usd=0.08,
        )


class _MeteredValidator(TwilioLookupValidator):
    """TwilioLookupValidator instrumented to count uncached API calls offline."""

    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        *,
        identity_scores: dict[str, int],
    ) -> None:
        super().__init__(settings, storage)
        self.identity_scores = identity_scores
        self.uncached_api_calls = 0

    async def validate(
        self, candidate: CandidateNumber, contact: Contact
    ) -> CandidateNumber:
        from mobile_intelligence.validation import validation_cache_key

        key = validation_cache_key(
            candidate.phone_e164, contact.first_name, contact.last_name
        )
        cached = await self.storage.get_cached_validation(key)
        if cached:
            cached.source = candidate.source
            cached.source_url = candidate.source_url
            cached.context = candidate.context
            cached.validation_cost_usd = 0.0
            return cached

        self.uncached_api_calls += 1
        score = self.identity_scores.get(candidate.phone_e164, 85)
        candidate.line_type = LineType.MOBILE
        candidate.carrier = "mock-wireless"
        candidate.identity_match_score = score
        candidate.identity_match_passed = score >= self.settings.identity_match_min_score
        candidate.validation_cost_usd = 0.108
        await self.storage.cache_validation(key, candidate)
        return candidate


async def run_demo() -> None:
    with tempfile.TemporaryDirectory(prefix="mobile-intel-demo-") as tmp:
        db_path = Path(tmp) / "waterfall.db"
        settings = Settings(
            database_url=f"sqlite:///{db_path}",
            mock_external_apis=True,
            identity_match_min_score=80,
            per_contact_cost_cap_usd=0.75,
        )
        storage = Storage(settings.database_url)
        await storage.initialize()

        lusha = _DemoLusha()
        web_adapter = _DemoWebAdapter(
            pages={
                "northwind-001": [
                    {
                        "url": "https://morganhvac.example/team",
                        "text": "Alex Morgan, Operations Director, mobile (555) 555-0188",
                    }
                ]
            }
        )
        tiers = [
            Tier(
                name="address_find",
                sources=[
                    _DemoAddressFind(
                        {
                            "acme-001": "412 Oak Ridge Rd, Austin TX",
                            "northwind-001": "88 Cedar Ave, Dallas TX",
                        }
                    )
                ],
            ),
            Tier(
                name="tracerfy",
                sources=[
                    _DemoTracerfy(
                        {
                            "acme-001": "+15555550140",
                            "northwind-001": "+15555550188",
                        }
                    )
                ],
            ),
            Tier(
                name="multi_source",
                sources=[WebRetrievalSource(settings, adapter=web_adapter)],
            ),
            Tier(name="lusha", sources=[lusha]),
        ]
        validator = _MeteredValidator(
            settings,
            storage,
            identity_scores={
                "+15555550140": 90,  # Passes identity match at Tier 2 -> stops early
                "+15555550188": 72,  # Needs Tier-3 corroboration to reach HIGH
            },
        )
        orchestrator = EnrichmentOrchestrator(
            tiers=tiers,
            validator=validator,
            storage=storage,
            settings=settings,
        )

        print("=== 1. EARLY-STOPPING 4-TIER WATERFALL ===")
        c1 = Contact(
            contact_id="acme-001",
            client_id="acme_services",
            first_name="Jamie",
            last_name="Rivers",
            company_name="Rivers Pool Service",
            persona_type="pool_service",
            state="TX",
        )
        r1 = await orchestrator.enrich(c1)
        assert r1.terminated_at_tier == "tracerfy"
        assert lusha.calls == 0
        print(
            f"  {c1.contact_id}: resolved_address={r1.resolved_address!r} "
            f"-> top={r1.final_top_number} ({r1.final_confidence.value}, "
            f"score={r1.candidates[0].confidence_score})"
        )
        print(
            f"  stopped at tier={r1.terminated_at_tier} | "
            f"sources_attempted={r1.sources_attempted} | "
            f"lusha_calls={lusha.calls} | cost=${r1.total_cost_usd:.4f}"
        )

        print("\n=== 2. CROSS-TIER CACHE DEDUPE AND CORROBORATION ===")
        c2 = Contact(
            contact_id="northwind-001",
            client_id="northwind_field",
            first_name="Alex",
            last_name="Morgan",
            company_name="Morgan HVAC",
            persona_type="field_service",
            state="TX",
        )
        calls_before = validator.uncached_api_calls
        r2 = await orchestrator.enrich(c2)
        calls_after_first = validator.uncached_api_calls
        assert calls_after_first - calls_before == 1
        assert r2.terminated_at_tier == "multi_source"
        assert r2.candidates[0].source_count == 2
        print(
            f"  {c2.contact_id} pass 1: top={r2.final_top_number} "
            f"({r2.final_confidence.value}, score={r2.candidates[0].confidence_score}, "
            f"sources={[s.value for s in r2.candidates[0].sources]})"
        )
        print(
            f"  twilio uncached calls={calls_after_first - calls_before} "
            f"(deduped across tracerfy + web_retrieval) | cost=${r2.total_cost_usd:.4f}"
        )

        r2_repeat = await orchestrator.enrich(c2)
        calls_after_repeat = validator.uncached_api_calls
        assert calls_after_repeat == calls_after_first
        print(
            f"  {c2.contact_id} pass 2 (cached): twilio uncached calls="
            f"{calls_after_repeat - calls_after_first} (0 duplicate billing) | "
            f"cost=${r2_repeat.total_cost_usd:.4f}"
        )

        print("\n=== 3. UNIT-COST LEDGER ===")
        costs = await storage.list_costs()
        metrics = await storage.metrics()
        for row in reversed(costs):
            print(
                f"  {row['client_id']:15s} {row['contact_id']:13s} "
                f"{row['source']:13s} ${row['amount_usd']:.4f}  ({row['detail']})"
            )
        print(
            f"  totals: logged_cost=${metrics['total_cost_usd']:.4f}, "
            f"validation_cache_entries={metrics['validation_cache_entries']}"
        )

        print("\n=== 4. DIAL-OUTCOME CALIBRATION ===")
        outcomes = [
            ("acme-001", "+15555550140", FeedbackOutcome.CONNECTED_RIGHT_PERSON),
            ("acme-002", "+15555550141", FeedbackOutcome.CONNECTED_RIGHT_PERSON),
            ("northwind-001", "+15555550188", FeedbackOutcome.VOICEMAIL_MATCHING_NAME),
            ("northwind-002", "+15555550189", FeedbackOutcome.WRONG_NUMBER),
            ("beacon-001", "+15555550190", FeedbackOutcome.NO_ANSWER),
        ]
        for cid, phone, outcome in outcomes:
            await storage.store_feedback(
                DialFeedback(
                    client_id="portfolio_demo",
                    contact_id=cid,
                    phone_e164=phone,
                    outcome=outcome,
                )
            )
        cal = await storage.calibration_summary(client_id="portfolio_demo")
        assert cal["evaluated_dials"] == 4
        assert cal["confirmed_matches"] == 3
        print(
            f"  total_feedback={cal['total_feedback']} "
            f"(evaluated={cal['evaluated_dials']}, no_answer={cal['inconclusive_no_answer']})"
        )
        print(
            f"  precision={cal['precision']:.4f} (3/4) | "
            f"conservative_precision={cal['conservative_precision']:.4f} (tp/(k+1)=3/5)"
        )
        print(
            "\nPASS: 4-tier early stop, cross-tier cache dedupe, unit-cost ledger, "
            "and dial calibration verified offline."
        )


if __name__ == "__main__":
    asyncio.run(run_demo())
