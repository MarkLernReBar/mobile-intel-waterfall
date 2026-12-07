from __future__ import annotations

import asyncio
import time
from typing import Protocol

from mobile_intelligence.config import Settings
from mobile_intelligence.models import (
    CandidateNumber,
    ConfidenceLabel,
    Contact,
    EnrichmentResult,
    SourceName,
)
from mobile_intelligence.scoring import score_candidates
from mobile_intelligence.sources import DiscoverySource, Tier, run_source
from mobile_intelligence.storage import Storage


class CandidateValidator(Protocol):
    async def validate(
        self, candidate: CandidateNumber, contact: Contact
    ) -> CandidateNumber: ...


class EnrichmentOrchestrator:
    """Tiered waterfall: address_find -> tracerfy -> multi_source -> lusha.

    Each tier runs its sources in parallel, then validates new candidates
    through Twilio Lookup. The waterfall stops between tiers as soon as the top
    scored candidate reaches HIGH confidence, avoiding unnecessary downstream
    spend. Validation results are cached per (phone, first_name, last_name) and
    reused at $0 when a second tier corroborates the same phone number.
    """

    def __init__(
        self,
        *,
        tiers: list[Tier] | None = None,
        sources: list[DiscoverySource] | None = None,
        validator: CandidateValidator,
        storage: Storage,
        settings: Settings,
    ) -> None:
        if tiers is None and sources is None:
            raise ValueError("EnrichmentOrchestrator requires `tiers` or `sources`.")
        if tiers is None:
            tiers = [Tier(name="default", sources=list(sources or []))]
        self.tiers = tiers
        self.validator = validator
        self.storage = storage
        self.settings = settings

    async def enrich(self, contact: Contact) -> EnrichmentResult:
        started = time.perf_counter()
        working_contact = contact
        validated_by_phone: dict[str, CandidateNumber] = {}
        corroborated_candidates: list[CandidateNumber] = []
        seen_phone_source: set[tuple[str, SourceName]] = set()
        discovery_by_source: dict[str, list[str]] = {}
        sources_attempted: list[str] = []
        source_errors: dict[str, str] = {}
        total_cost = 0.0
        terminated_at_tier: str | None = None

        for tier in self.tiers:
            tier_results = await asyncio.gather(
                *(run_source(source, working_contact) for source in tier.sources)
            )

            tier_candidates: list[CandidateNumber] = []
            context_update: dict[str, object] = {}
            for result in tier_results:
                discovery_by_source[result.source.value] = [
                    candidate.phone_e164 for candidate in result.candidates
                ]
                if result.attempted:
                    sources_attempted.append(result.source.value)
                if result.error:
                    source_errors[result.source.value] = result.error
                if result.context_updates:
                    context_update.update(result.context_updates)
                total_cost += result.cost_usd
                await self.storage.log_cost(
                    client_id=working_contact.client_id,
                    contact_id=working_contact.contact_id,
                    source=result.source.value,
                    amount_usd=result.cost_usd,
                    detail=f"discovery:{tier.name}",
                )
                tier_candidates.extend(result.candidates)

            if context_update:
                working_contact = working_contact.model_copy(update=context_update)

            total_cost = await self._validate_new_candidates(
                tier_candidates=tier_candidates,
                validated_by_phone=validated_by_phone,
                corroborated_candidates=corroborated_candidates,
                seen_phone_source=seen_phone_source,
                contact=working_contact,
                tier_name=tier.name,
                running_total_cost=total_cost,
            )

            scored = score_candidates(corroborated_candidates)
            if scored and scored[0].confidence_label == ConfidenceLabel.HIGH:
                terminated_at_tier = tier.name
                break

        scored = score_candidates(corroborated_candidates)
        top = scored[0] if scored else None
        return EnrichmentResult(
            contact_id=contact.contact_id,
            client_id=contact.client_id,
            candidates=scored,
            final_top_number=top.phone_e164 if top else None,
            final_confidence=top.confidence_label if top else ConfidenceLabel.NONE,
            total_cost_usd=round(total_cost, 4),
            source_errors=source_errors,
            discovery_by_source=discovery_by_source,
            sources_attempted=sources_attempted,
            terminated_at_tier=terminated_at_tier,
            resolved_address=working_contact.address,
            elapsed_seconds=round(time.perf_counter() - started, 4),
        )

    async def _validate_new_candidates(
        self,
        *,
        tier_candidates: list[CandidateNumber],
        validated_by_phone: dict[str, CandidateNumber],
        corroborated_candidates: list[CandidateNumber],
        seen_phone_source: set[tuple[str, SourceName]],
        contact: Contact,
        tier_name: str,
        running_total_cost: float,
    ) -> float:
        """Validate unseen phones once and reuse prior validation across tiers at $0."""
        running = running_total_cost
        for candidate in tier_candidates[: self.settings.max_candidates_per_contact]:
            pair = (candidate.phone_e164, candidate.source)
            if candidate.phone_e164 in validated_by_phone:
                if pair not in seen_phone_source:
                    existing = validated_by_phone[candidate.phone_e164]
                    corroborated_candidates.append(
                        candidate.model_copy(
                            update={
                                "line_type": existing.line_type,
                                "carrier": existing.carrier,
                                "identity_match_score": existing.identity_match_score,
                                "identity_match_passed": existing.identity_match_passed,
                                "validation_cost_usd": 0.0,
                            }
                        )
                    )
                    seen_phone_source.add(pair)
                continue
            if running >= self.settings.per_contact_cost_cap_usd:
                break
            validated_candidate = await self.validator.validate(candidate, contact)
            running += validated_candidate.validation_cost_usd
            await self.storage.log_cost(
                client_id=contact.client_id,
                contact_id=contact.contact_id,
                source="twilio_lookup",
                amount_usd=validated_candidate.validation_cost_usd,
                detail=f"{tier_name}:{validated_candidate.phone_e164}",
            )
            validated_by_phone[validated_candidate.phone_e164] = validated_candidate
            corroborated_candidates.append(validated_candidate)
            seen_phone_source.add((validated_candidate.phone_e164, validated_candidate.source))
        return running
