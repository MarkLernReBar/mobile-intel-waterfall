from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from mobile_intelligence.config import Settings
from mobile_intelligence.extraction import extract_candidates_from_text
from mobile_intelligence.models import CandidateNumber, Contact, SourceName
from mobile_intelligence.phone import normalize_us_phone


@dataclass
class OpenAIRequest:
    url: str
    headers: dict[str, str]
    json: dict[str, Any]


class OpenAIExtractor:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_request(
        self,
        *,
        text: str,
        contact: Contact,
        source: SourceName,
        source_url: str | None = None,
    ) -> OpenAIRequest:
        schema = {
            "name": "phone_candidates",
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "candidates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "phone": {"type": "string"},
                                "context": {"type": "string"},
                            },
                            "required": ["phone", "context"],
                        },
                    }
                },
                "required": ["candidates"],
            },
        }
        prompt = (
            f"Extract personal mobile or direct phone candidates for {contact.first_name} "
            f"{contact.last_name} at {contact.company_name}. Return only numbers plausibly "
            "connected to this person, not generic company main lines unless clearly direct.\n\n"
            f"Source URL: {source_url or 'unknown'}\n\nText:\n{text[:12000]}"
        )
        return OpenAIRequest(
            url=self.settings.openai_responses_url,
            headers={
                "Authorization": f"Bearer {self.settings.openai_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.openai_model,
                "input": prompt,
                "text": {"format": {"type": "json_schema", **schema}},
            },
        )

    async def extract(
        self,
        *,
        text: str,
        contact: Contact,
        source: SourceName,
        source_url: str | None = None,
    ) -> list[CandidateNumber]:
        if self.settings.mock_external_apis or not self.settings.openai_api_key:
            return extract_candidates_from_text(
                text,
                source=source,
                source_url=source_url,
                context="Regex fallback extraction.",
            )

        request = self.build_request(
            text=text,
            contact=contact,
            source=source,
            source_url=source_url,
        )
        async with httpx.AsyncClient(timeout=self.settings.source_timeout_seconds) as client:
            response = await client.post(request.url, headers=request.headers, json=request.json)
            response.raise_for_status()
            payload = response.json()

        parsed = parse_response_json(payload)
        candidates = []
        for item in parsed.get("candidates", []):
            raw_phone = item.get("phone", "")
            phone = normalize_us_phone(raw_phone)
            if not phone:
                continue
            candidates.append(
                CandidateNumber(
                    phone_e164=phone,
                    raw_phone=raw_phone,
                    source=source,
                    source_url=source_url,
                    context=item.get("context") or "OpenAI structured extraction.",
                    extraction_cost_usd=0.005,
                )
            )
        return candidates


def parse_response_json(payload: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload.get("output_text"), str):
        return json.loads(payload["output_text"])
    for item in payload.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"} and isinstance(
                content.get("text"), str
            ):
                return json.loads(content["text"])
    return {"candidates": []}
