from __future__ import annotations

from mobile_intelligence.models import CandidateNumber, SourceName
from mobile_intelligence.phone import extract_us_phones


def extract_candidates_from_text(
    text: str,
    *,
    source: SourceName,
    source_url: str | None = None,
    context: str | None = None,
) -> list[CandidateNumber]:
    return [
        CandidateNumber(
            phone_e164=phone,
            raw_phone=raw,
            source=source,
            source_url=source_url,
            context=context or snippet_around(text, raw),
        )
        for phone, raw in extract_us_phones(text)
    ]


def snippet_around(text: str, needle: str, radius: int = 120) -> str:
    idx = (text or "").find(needle)
    if idx < 0:
        return ""
    start = max(0, idx - radius)
    end = min(len(text), idx + len(needle) + radius)
    return " ".join(text[start:end].split())
