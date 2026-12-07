from __future__ import annotations

import csv
from pathlib import Path

import pytest

from mobile_intelligence.batch import (
    OUTPUT_FIELDS,
    build_output_row,
    read_contacts,
    run_batch,
    write_results,
)
from mobile_intelligence.config import Settings
from mobile_intelligence.models import (
    ConfidenceLabel,
    Contact,
    EnrichmentResult,
    LineType,
    PersonaType,
    ScoredCandidate,
    SourceName,
)


def _scored(
    *,
    phone: str,
    source: SourceName,
    line_type: LineType = LineType.MOBILE,
    identity_score: int | None = 90,
    identity_passed: bool = True,
    confidence_score: int = 92,
    confidence_label: ConfidenceLabel = ConfidenceLabel.HIGH,
    sources: list[SourceName] | None = None,
) -> ScoredCandidate:
    return ScoredCandidate(
        phone_e164=phone,
        raw_phone=phone,
        source=source,
        line_type=line_type,
        identity_match_score=identity_score,
        identity_match_passed=identity_passed,
        confidence_score=confidence_score,
        confidence_label=confidence_label,
        source_count=len(sources or [source]),
        sources=sources or [source],
    )


def test_read_contacts_parses_persona_and_optional_columns(tmp_path: Path) -> None:
    csv_path = tmp_path / "in.csv"
    csv_path.write_text(
        "contact_id,first_name,last_name,company_name,persona_type,state,known_mobile,prior_lusha_result\n"
        "c1,Jamie,Rivers,Rivers Pool,pool_service,CA,+15555550100,\n"
        "c2,Riley,Chen,Chen Realty,property_management,WA,,+15555550111\n",
        encoding="utf-8",
    )

    contacts = read_contacts(csv_path, default_client_id="acme_services")

    assert [c.contact_id for c in contacts] == ["c1", "c2"]
    assert contacts[0].client_id == "acme_services"
    assert contacts[0].persona_type == PersonaType.POOL_SERVICE
    assert contacts[0].known_mobile == "+15555550100"
    assert contacts[1].persona_type == PersonaType.PROPERTY_MANAGEMENT
    assert contacts[1].prior_lusha_result == "+15555550111"


def test_build_output_row_has_full_schema_and_grades_known_mobile() -> None:
    contact = Contact(
        contact_id="c-known",
        client_id="acme_services",
        first_name="Jamie",
        last_name="Rivers",
        company_name="Rivers Pool Service",
        persona_type="pool_service",
        state="CA",
        known_mobile="+15555550100",
        prior_lusha_result="+15555550199",
        prior_lusha_correct="N",
    )
    tracerfy_candidate = _scored(phone="+15555550130", source=SourceName.TRACERFY)
    web_candidate = _scored(phone="+15555550100", source=SourceName.WEB_RETRIEVAL)
    pronto_candidate = _scored(
        phone="+15555550150",
        source=SourceName.PRONTOHQ,
        line_type=LineType.LANDLINE,
        identity_score=None,
        identity_passed=False,
        confidence_score=18,
        confidence_label=ConfidenceLabel.LOW,
    )
    result = EnrichmentResult(
        contact_id=contact.contact_id,
        client_id=contact.client_id,
        candidates=[tracerfy_candidate, web_candidate, pronto_candidate],
        final_top_number="+15555550100",
        final_confidence=ConfidenceLabel.HIGH,
        total_cost_usd=0.142,
        discovery_by_source={
            "tracerfy": ["+15555550130"],
            "web_retrieval": ["+15555550100"],
            "prontohq": ["+15555550150"],
            "arello": [],
        },
        sources_attempted=["tracerfy", "web_retrieval", "prontohq"],
        terminated_at_tier="multi_source",
        resolved_address="123 Main St",
        elapsed_seconds=1.234,
    )

    row = build_output_row(contact, result)

    assert list(row.keys()) == OUTPUT_FIELDS
    assert row["contact_id"] == "c-known"
    assert row["has_known_mobile"] == "Y"
    assert row["address_used"] == "123 Main St"
    assert row["tracerfy_top_number"] == "+15555550130"
    assert row["web_retrieval_top_number"] == "+15555550100"
    assert row["prontohq_number"] == "+15555550150"
    assert row["arello_attempted"] == "N"
    assert row["lusha_live_number"] == ""
    assert row["terminated_at_tier"] == "multi_source"
    assert row["final_correct"] == "Y"
    assert (
        row["twilio_line_type_results"]
        == "+15555550130=mobile; +15555550100=mobile; +15555550150=landline"
    )
    assert "+15555550100=90:pass" in row["twilio_identity_match_results"]
    assert "+15555550150=skipped" in row["twilio_identity_match_results"]
    assert row["total_cost_per_contact"] == "0.1420"
    assert row["time_per_contact"] == "1.234"


def test_build_output_row_marks_unknown_when_no_ground_truth() -> None:
    contact = Contact(
        contact_id="c-unknown",
        client_id="northwind_field",
        first_name="Alex",
        last_name="Morgan",
        company_name="Morgan HVAC",
        persona_type="field_service",
        state="TX",
    )
    result = EnrichmentResult(
        contact_id=contact.contact_id,
        client_id=contact.client_id,
        candidates=[],
        final_top_number=None,
        final_confidence=ConfidenceLabel.NONE,
        total_cost_usd=0.0,
        discovery_by_source={"web_retrieval": [], "prontohq": []},
        sources_attempted=["web_retrieval", "prontohq"],
        elapsed_seconds=0.5,
    )

    row = build_output_row(contact, result)

    assert row["final_correct"] == "unknown"
    assert row["final_top_number"] == ""
    assert row["arello_attempted"] == "N"


def test_arello_attempted_yes_when_property_management_persona() -> None:
    contact = Contact(
        contact_id="c-pm",
        client_id="northwind_field",
        first_name="Riley",
        last_name="Chen",
        company_name="Chen Realty",
        persona_type="property_management",
        state="WA",
    )
    result = EnrichmentResult(
        contact_id=contact.contact_id,
        client_id=contact.client_id,
        candidates=[],
        final_top_number=None,
        final_confidence=ConfidenceLabel.NONE,
        total_cost_usd=0.0,
        discovery_by_source={"web_retrieval": [], "prontohq": [], "arello": []},
        sources_attempted=["web_retrieval", "prontohq", "arello"],
        elapsed_seconds=0.4,
    )

    row = build_output_row(contact, result)

    assert row["arello_attempted"] == "Y"


def test_write_results_emits_header_and_row(tmp_path: Path) -> None:
    output_path = tmp_path / "out.csv"
    write_results(
        output_path, [{field: "" for field in OUTPUT_FIELDS} | {"contact_id": "c1"}]
    )

    with output_path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert rows[0]["contact_id"] == "c1"
    with output_path.open(encoding="utf-8") as handle:
        header = handle.readline().strip().split(",")
    assert header == OUTPUT_FIELDS


@pytest.mark.asyncio
async def test_run_batch_end_to_end_against_sample_contacts(tmp_path: Path) -> None:
    sample = Path(__file__).resolve().parent.parent / "samples" / "sample_contacts.csv"
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'engine.db'}",
        mock_external_apis=True,
        enable_address_find=False,
        enable_tracerfy=False,
        enable_web_retrieval=False,
        enable_prontohq=False,
        enable_arello=False,
        enable_lusha=False,
    )
    output_path = tmp_path / "results.csv"

    rows = await run_batch(
        input_path=sample,
        output_path=output_path,
        default_client_id="acme_services",
        settings=settings,
        progress=False,
    )

    assert len(rows) == 5
    with output_path.open(encoding="utf-8") as handle:
        written = list(csv.DictReader(handle))
    assert {row["contact_id"] for row in written} == {
        "acme-001",
        "acme-002",
        "northwind-001",
        "northwind-002",
        "beacon-001",
    }
    pm_row = next(row for row in written if row["contact_id"] == "northwind-002")
    assert pm_row["persona_type"] == "property_management"
