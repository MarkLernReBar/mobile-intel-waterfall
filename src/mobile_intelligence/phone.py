from __future__ import annotations

import re

PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[\s.\-]?)?(?:\(?([2-9]\d{2})\)?[\s.\-]?)"
    r"([2-9]\d{2})[\s.\-]?(\d{4})(?!\d)"
)


def normalize_us_phone(raw: str) -> str | None:
    match = PHONE_RE.search(raw or "")
    if not match:
        return None
    area, prefix, line = match.groups()
    return f"+1{area}{prefix}{line}"


def extract_us_phones(text: str) -> list[tuple[str, str]]:
    seen: set[str] = set()
    phones: list[tuple[str, str]] = []
    for match in PHONE_RE.finditer(text or ""):
        raw = match.group(0)
        normalized = normalize_us_phone(raw)
        if normalized and normalized not in seen:
            seen.add(normalized)
            phones.append((normalized, raw))
    return phones
