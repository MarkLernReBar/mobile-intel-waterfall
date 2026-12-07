from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path
from typing import Any, Iterable

from mobile_intelligence.config import Settings, get_settings
from mobile_intelligence.models import (
    Contact,
    EnrichmentResult,
    LineType,
    PersonaType,
    ScoredCandidate,
    SourceName,
)
from mobile_intelligence.orchestrator import EnrichmentOrchestrator
from mobile_intelligence.sources import build_tiers
from mobile_intelligence.storage import Storage
from mobile_intelligence.validation import TwilioLookupValidator

OUTPUT_FIELDS = [
    "contact_id",
    "persona_type",
    "has_known_mobile",
    "known_mobile",
    "lusha_prior_result",
    "lusha_prior_correct",
    "address_used",
    "tracerfy_candidates",
    "tracerfy_top_number",
    "web_retrieval_candidates",
    "web_retrieval_top_number",
    "arello_number",
    "arello_attempted",
    "prontohq_number",
    "lusha_live_number",
    "twilio_line_type_results",
    "twilio_identity_match_results",
    "terminated_at_tier",
    "final_top_number",
    "final_confidence",
    "final_correct",
    "total_cost_per_contact",
    "time_per_contact",
]


def read_contacts(path: Path, *, default_client_id: str) -> list[Contact]:
    contacts: list[Contact] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            contacts.append(_row_to_contact(row, default_client_id=default_client_id))
    return contacts


def _row_to_contact(row: dict[str, str], *, default_client_id: str) -> Contact:
    persona_raw = (row.get("persona_type") or "other").strip().lower()
    try:
        persona = PersonaType(persona_raw)
    except ValueError:
        persona = PersonaType.OTHER
    return Contact(
        contact_id=row["contact_id"].strip(),
        client_id=(row.get("client_id") or default_client_id).strip(),
        first_name=row["first_name"].strip(),
        last_name=row["last_name"].strip(),
        company_name=row["company_name"].strip(),
        company_domain=_clean_optional(row.get("company_domain")),
        linkedin_url=_clean_optional(row.get("linkedin_url")),
        email=_clean_optional(row.get("email")),
        persona_type=persona,
        state=_clean_optional(row.get("state")),
        address=_clean_optional(row.get("address")),
        known_mobile=_clean_optional(row.get("known_mobile")),
        prior_lusha_result=_clean_optional(row.get("prior_lusha_result")),
        prior_lusha_correct=_clean_optional(row.get("prior_lusha_correct")),
    )


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def build_output_row(contact: Contact, result: EnrichmentResult) -> dict[str, Any]:
    discovery = result.discovery_by_source
    tracerfy_phones = discovery.get(SourceName.TRACERFY.value, [])
    web_phones = discovery.get(SourceName.WEB_RETRIEVAL.value, [])
    arello_phones = discovery.get(SourceName.ARELLO.value, [])
    pronto_phones = discovery.get(SourceName.PRONTOHQ.value, [])
    lusha_phones = discovery.get(SourceName.LUSHA.value, [])

    line_type_results = "; ".join(
        f"{c.phone_e164}={c.line_type.value}" for c in result.candidates
    )
    identity_results = "; ".join(
        _format_identity_match(candidate) for candidate in result.candidates
    )

    final_correct = _grade_final(
        final=result.final_top_number, known_mobile=contact.known_mobile
    )

    return {
        "contact_id": contact.contact_id,
        "persona_type": _persona_value(contact.persona_type),
        "has_known_mobile": "Y" if contact.known_mobile else "N",
        "known_mobile": contact.known_mobile or "",
        "lusha_prior_result": contact.prior_lusha_result or "",
        "lusha_prior_correct": contact.prior_lusha_correct or "",
        "address_used": result.resolved_address or contact.address or "",
        "tracerfy_candidates": "; ".join(tracerfy_phones),
        "tracerfy_top_number": tracerfy_phones[0] if tracerfy_phones else "",
        "web_retrieval_candidates": "; ".join(web_phones),
        "web_retrieval_top_number": web_phones[0] if web_phones else "",
        "arello_number": arello_phones[0] if arello_phones else "",
        "arello_attempted": (
            "Y" if SourceName.ARELLO.value in result.sources_attempted else "N"
        ),
        "prontohq_number": pronto_phones[0] if pronto_phones else "",
        "lusha_live_number": lusha_phones[0] if lusha_phones else "",
        "twilio_line_type_results": line_type_results,
        "twilio_identity_match_results": identity_results,
        "terminated_at_tier": result.terminated_at_tier or "",
        "final_top_number": result.final_top_number or "",
        "final_confidence": (
            result.final_confidence.value
            if hasattr(result.final_confidence, "value")
            else str(result.final_confidence)
        ),
        "final_correct": final_correct,
        "total_cost_per_contact": f"{result.total_cost_usd:.4f}",
        "time_per_contact": f"{result.elapsed_seconds:.3f}",
    }


def _persona_value(persona: PersonaType | str) -> str:
    return persona.value if isinstance(persona, PersonaType) else str(persona)


def _format_identity_match(candidate: ScoredCandidate) -> str:
    score = candidate.identity_match_score
    if score is None and candidate.line_type != LineType.MOBILE:
        return f"{candidate.phone_e164}=skipped"
    if score is None:
        return f"{candidate.phone_e164}=unknown"
    flag = "pass" if candidate.identity_match_passed else "fail"
    return f"{candidate.phone_e164}={score}:{flag}"


def _grade_final(*, final: str | None, known_mobile: str | None) -> str:
    if not known_mobile:
        return "unknown"
    if not final:
        return "N"
    return "Y" if _digits(final) == _digits(known_mobile) else "N"


def _digits(value: str) -> str:
    return "".join(ch for ch in value if ch.isdigit())


def write_results(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


async def run_batch(
    *,
    input_path: Path,
    output_path: Path,
    default_client_id: str,
    settings: Settings | None = None,
    progress: bool = False,
) -> list[dict[str, Any]]:
    runtime_settings = settings or get_settings()
    storage = Storage(runtime_settings.database_url)
    await storage.initialize()
    tiers = build_tiers(runtime_settings)
    validator = TwilioLookupValidator(runtime_settings, storage)
    orchestrator = EnrichmentOrchestrator(
        tiers=tiers,
        validator=validator,
        storage=storage,
        settings=runtime_settings,
    )

    contacts = read_contacts(input_path, default_client_id=default_client_id)
    rows: list[dict[str, Any]] = []
    for index, contact in enumerate(contacts, start=1):
        result = await orchestrator.enrich(contact)
        rows.append(build_output_row(contact, result))
        if progress:
            print(
                f"[{index}/{len(contacts)}] {contact.contact_id} "
                f"top={result.final_top_number or '-'} "
                f"conf={result.final_confidence.value} "
                f"cost=${result.total_cost_usd:.4f}",
                file=sys.stderr,
            )
    write_results(output_path, rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mobile_intelligence.batch",
        description="Run the validation batch over a CSV of contacts and write results CSV.",
    )
    parser.add_argument("input_csv", type=Path)
    parser.add_argument("output_csv", type=Path)
    parser.add_argument(
        "--client-id",
        default="batch_validation",
        help="Default client_id when input rows omit one.",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress per-contact progress output."
    )
    args = parser.parse_args(argv)

    asyncio.run(
        run_batch(
            input_path=args.input_csv,
            output_path=args.output_csv,
            default_client_id=args.client_id,
            progress=not args.quiet,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
