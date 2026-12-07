from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from mobile_intelligence.config import Settings
from mobile_intelligence.models import (
    CandidateNumber,
    Contact,
    DiscoveryResult,
    PersonaType,
    SourceName,
)
from mobile_intelligence.openai_extraction import OpenAIExtractor
from mobile_intelligence.phone import normalize_us_phone


class DiscoverySource(ABC):
    name: SourceName

    @abstractmethod
    async def discover(self, contact: Contact) -> DiscoveryResult:
        raise NotImplementedError


@dataclass
class Tier:
    """One stage of the discovery waterfall. Sources inside a tier run in parallel."""

    name: str
    sources: list[DiscoverySource]


@dataclass
class SourceHttpRequest:
    url: str
    headers: dict[str, str]
    json: dict[str, Any]


@dataclass
class WebRetrievalResponse:
    """Normalized output returned by any pluggable Tier-3 web retrieval adapter."""

    items: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: float = 0.0
    raw_payload: dict[str, Any] | None = None


class WebRetrievalAdapter(Protocol):
    """Protocol for pluggable Tier-3 web search and document retrieval backends."""

    async def search(self, contact: Contact) -> WebRetrievalResponse: ...


class HttpWebRetrievalAdapter:
    """Default HTTP adapter posting a structured search query to a configured endpoint."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_search_request(self, contact: Contact) -> SourceHttpRequest:
        base_url = self.settings.web_retrieval_base_url.rstrip("/")
        query_parts = [
            contact.first_name,
            contact.last_name,
            contact.company_name,
            contact.company_domain or "",
            "mobile direct phone",
        ]
        headers = {"Content-Type": "application/json"}
        if self.settings.web_retrieval_api_key:
            headers["Authorization"] = f"Bearer {self.settings.web_retrieval_api_key}"
        return SourceHttpRequest(
            url=f"{base_url}/v2/search",
            headers=headers,
            json={
                "query": " ".join(part for part in query_parts if part).strip(),
                "limit": 5,
                "scrapeOptions": {"formats": ["markdown", "links"]},
            },
        )

    async def search(self, contact: Contact) -> WebRetrievalResponse:
        if self.settings.mock_external_apis:
            return WebRetrievalResponse(items=[], cost_usd=0.0)

        request = self.build_search_request(contact)
        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(
                request.url,
                headers=request.headers,
                json=request.json,
            )
            response.raise_for_status()
            payload = response.json()

        return WebRetrievalResponse(
            items=normalize_retrieval_results(payload),
            cost_usd=0.012,
            raw_payload=payload,
        )


class WebRetrievalSource(DiscoverySource):
    """Tier-3 web retrieval source backed by a pluggable ``WebRetrievalAdapter``."""

    name = SourceName.WEB_RETRIEVAL

    def __init__(
        self,
        settings: Settings,
        *,
        adapter: WebRetrievalAdapter | None = None,
        extractor: OpenAIExtractor | None = None,
    ) -> None:
        self.settings = settings
        self.adapter: WebRetrievalAdapter = adapter or HttpWebRetrievalAdapter(settings)
        self.extractor = extractor or OpenAIExtractor(settings)

    def build_search_request(self, contact: Contact) -> SourceHttpRequest:
        if not isinstance(self.adapter, HttpWebRetrievalAdapter):
            raise TypeError(
                "build_search_request is only supported for HttpWebRetrievalAdapter"
            )
        return self.adapter.build_search_request(contact)

    async def discover(self, contact: Contact) -> DiscoveryResult:
        response = await self.adapter.search(contact)
        candidates: list[CandidateNumber] = []
        for item in response.items:
            text = "\n".join(
                str(item.get(key) or "")
                for key in ("markdown", "text", "description", "title")
            )
            candidates.extend(
                await self.extractor.extract(
                    text=text,
                    contact=contact,
                    source=self.name,
                    source_url=item.get("url"),
                )
            )
        return DiscoveryResult(
            source=self.name,
            candidates=candidates,
            cost_usd=response.cost_usd,
            raw_payload=response.raw_payload,
        )


class ProntoHQSource(DiscoverySource):
    name = SourceName.PRONTOHQ

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if self.settings.mock_external_apis or not self.settings.prontohq_api_key:
            return DiscoveryResult(source=self.name, cost_usd=0.0)

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(
                self.settings.prontohq_url,
                headers={"Authorization": f"Bearer {self.settings.prontohq_api_key}"},
                json={
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "company": contact.company_name,
                    "domain": contact.company_domain,
                    "enrichment_type": ["phone"],
                },
            )
            response.raise_for_status()
            payload = response.json()

        raw_phone = payload.get("phone") or payload.get("mobile_phone") or ""
        phone = normalize_us_phone(raw_phone)
        candidates = []
        if phone:
            candidates.append(
                CandidateNumber(
                    phone_e164=phone,
                    raw_phone=raw_phone,
                    source=self.name,
                    context="ProntoHQ phone enrichment result.",
                    metadata={"vendor_payload_keys": sorted(payload.keys())},
                )
            )
        return DiscoveryResult(
            source=self.name,
            candidates=candidates,
            cost_usd=0.08 if candidates else 0.0,
        )


class ArelloSource(DiscoverySource):
    name = SourceName.ARELLO

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if contact.persona_type != PersonaType.PROPERTY_MANAGEMENT:
            return DiscoveryResult(source=self.name, cost_usd=0.0, attempted=False)
        if self.settings.mock_external_apis or not self.settings.arello_api_key:
            return DiscoveryResult(source=self.name, cost_usd=0.0)

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.get(
                self.settings.arello_url,
                headers={"Authorization": f"Bearer {self.settings.arello_api_key}"},
                params={
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "state": contact.state,
                },
            )
            response.raise_for_status()
            payload = response.json()

        raw_phone = payload.get("phone") or payload.get("licensee_phone") or ""
        phone = normalize_us_phone(raw_phone)
        candidates = []
        if phone:
            candidates.append(
                CandidateNumber(
                    phone_e164=phone,
                    raw_phone=raw_phone,
                    source=self.name,
                    context="ARELLO licensee phone on file.",
                    metadata={"license_id": payload.get("license_id")},
                )
            )
        return DiscoveryResult(
            source=self.name, candidates=candidates, cost_usd=0.0, raw_payload=payload
        )


class AddressFindSource(DiscoverySource):
    """Resolve a mailing address for the contact, passed downstream to Tracerfy.

    Returns no candidate phone numbers; emits the resolved address via
    ``DiscoveryResult.context_updates`` so the orchestrator attaches it to
    the working contact for later tiers.
    """

    name = SourceName.ADDRESS_FIND

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if contact.address:
            return DiscoveryResult(source=self.name, attempted=False)
        if self.settings.mock_external_apis or not self.settings.address_find_api_key:
            return DiscoveryResult(source=self.name, cost_usd=0.0)

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(
                self.settings.address_find_url,
                headers={"Authorization": f"Bearer {self.settings.address_find_api_key}"},
                json={
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "company": contact.company_name,
                    "domain": contact.company_domain,
                    "state": contact.state,
                },
            )
            response.raise_for_status()
            payload = response.json()

        address = payload.get("address") or payload.get("formatted_address")
        updates: dict[str, str] = {}
        if address:
            updates["address"] = address
        return DiscoveryResult(
            source=self.name,
            candidates=[],
            cost_usd=0.01 if address else 0.0,
            raw_payload=payload,
            context_updates=updates,
        )


class TracerfySource(DiscoverySource):
    """Skip-trace candidate phone numbers from name and mailing address."""

    name = SourceName.TRACERFY

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if not contact.address:
            return DiscoveryResult(source=self.name, attempted=False)
        if self.settings.mock_external_apis or not self.settings.tracerfy_api_key:
            return DiscoveryResult(source=self.name, cost_usd=0.0)

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(
                self.settings.tracerfy_url,
                headers={"Authorization": f"Bearer {self.settings.tracerfy_api_key}"},
                json={
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "address": contact.address,
                    "state": contact.state,
                },
            )
            response.raise_for_status()
            payload = response.json()

        candidates: list[CandidateNumber] = []
        for raw_phone in _iter_tracerfy_phones(payload):
            phone = normalize_us_phone(raw_phone)
            if not phone:
                continue
            candidates.append(
                CandidateNumber(
                    phone_e164=phone,
                    raw_phone=str(raw_phone),
                    source=self.name,
                    context="Tracerfy skip-trace candidate from address-tied records.",
                    metadata={"address_used": contact.address},
                )
            )
        return DiscoveryResult(
            source=self.name,
            candidates=candidates,
            cost_usd=0.05 if candidates else 0.0,
            raw_payload=payload,
        )


class LushaSource(DiscoverySource):
    """Final-tier fallback discovery source."""

    name = SourceName.LUSHA

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def discover(self, contact: Contact) -> DiscoveryResult:
        if self.settings.mock_external_apis or not self.settings.lusha_api_key:
            return DiscoveryResult(source=self.name, cost_usd=0.0)

        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(
                self.settings.lusha_url,
                headers={"api_key": self.settings.lusha_api_key},
                json={
                    "firstName": contact.first_name,
                    "lastName": contact.last_name,
                    "company": contact.company_name,
                    "domain": contact.company_domain,
                    "email": contact.email,
                },
            )
            response.raise_for_status()
            payload = response.json()

        raw_phone = (
            payload.get("mobile")
            or payload.get("phone")
            or _first(payload.get("phoneNumbers"), key="number")
        )
        candidates: list[CandidateNumber] = []
        if raw_phone:
            phone = normalize_us_phone(str(raw_phone))
            if phone:
                candidates.append(
                    CandidateNumber(
                        phone_e164=phone,
                        raw_phone=str(raw_phone),
                        source=self.name,
                        context="Lusha enrichment fallback.",
                        metadata={"vendor_payload_keys": sorted(payload.keys())},
                    )
                )
        return DiscoveryResult(
            source=self.name,
            candidates=candidates,
            cost_usd=0.08 if candidates else 0.0,
            raw_payload=payload,
        )


def _iter_tracerfy_phones(payload: dict[str, Any]) -> list[str]:
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("phones"), list):
        return [
            item if isinstance(item, str) else str(item.get("number") or "")
            for item in payload["phones"]
        ]
    if isinstance(payload.get("results"), list):
        phones: list[str] = []
        for entry in payload["results"]:
            if isinstance(entry, dict) and entry.get("phone"):
                phones.append(str(entry["phone"]))
        return phones
    if payload.get("phone"):
        return [str(payload["phone"])]
    return []


def _first(value: Any, *, key: str) -> str | None:
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            return first.get(key)
        if isinstance(first, str):
            return first
    return None


async def run_source(source: DiscoverySource, contact: Contact) -> DiscoveryResult:
    try:
        return await source.discover(contact)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError) as exc:
        return DiscoveryResult(source=source.name, error=str(exc))


def build_sources(
    settings: Settings,
    *,
    web_retrieval_adapter: WebRetrievalAdapter | None = None,
) -> list[DiscoverySource]:
    """Flat list of every enabled source for health and diagnostics views."""
    sources: list[DiscoverySource] = []
    if settings.enable_address_find:
        sources.append(AddressFindSource(settings))
    if settings.enable_tracerfy:
        sources.append(TracerfySource(settings))
    if settings.enable_web_retrieval:
        sources.append(WebRetrievalSource(settings, adapter=web_retrieval_adapter))
    if settings.enable_prontohq:
        sources.append(ProntoHQSource(settings))
    if settings.enable_arello:
        sources.append(ArelloSource(settings))
    if settings.enable_lusha:
        sources.append(LushaSource(settings))
    return sources


def build_tiers(
    settings: Settings,
    *,
    web_retrieval_adapter: WebRetrievalAdapter | None = None,
) -> list[Tier]:
    """Build the 4-tier waterfall: address_find -> tracerfy -> multi_source -> lusha.

    Each tier runs its sources in parallel; the orchestrator stops between tiers
    as soon as a high-confidence candidate is verified.
    """
    tiers: list[Tier] = []
    if settings.enable_address_find:
        tiers.append(Tier(name="address_find", sources=[AddressFindSource(settings)]))
    if settings.enable_tracerfy:
        tiers.append(Tier(name="tracerfy", sources=[TracerfySource(settings)]))
    multi: list[DiscoverySource] = []
    if settings.enable_web_retrieval:
        multi.append(WebRetrievalSource(settings, adapter=web_retrieval_adapter))
    if settings.enable_arello:
        multi.append(ArelloSource(settings))
    if settings.enable_prontohq:
        multi.append(ProntoHQSource(settings))
    if multi:
        tiers.append(Tier(name="multi_source", sources=multi))
    if settings.enable_lusha:
        tiers.append(Tier(name="lusha", sources=[LushaSource(settings)]))
    return tiers


def normalize_retrieval_results(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data", payload)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        results = data.get("results") or data.get("organic") or data.get("items")
        if isinstance(results, list):
            return [item for item in results if isinstance(item, dict)]
        return [data]
    return []
