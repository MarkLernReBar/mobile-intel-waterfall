from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mobile_intelligence.api import create_app
from mobile_intelligence.config import Settings


def test_health_endpoint_reports_configured_sources_and_tiers(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'engine.db'}",
            enable_address_find=False,
            enable_tracerfy=False,
            enable_web_retrieval=False,
            enable_prontohq=False,
            enable_arello=False,
            enable_lusha=False,
            mock_external_apis=True,
        )
    )
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["sources_enabled"] == []
    assert body["tiers"] == []


def test_health_endpoint_exposes_full_waterfall_when_enabled(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'engine.db'}",
            mock_external_apis=True,
        )
    )
    with TestClient(app) as client:
        body = client.get("/health").json()

    tier_names = [tier["name"] for tier in body["tiers"]]
    assert tier_names == ["address_find", "tracerfy", "multi_source", "lusha"]


def test_feedback_and_calibration_endpoints_persist_dial_outcomes(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'engine.db'}",
            enable_address_find=False,
            enable_tracerfy=False,
            enable_web_retrieval=False,
            enable_prontohq=False,
            enable_arello=False,
            enable_lusha=False,
            mock_external_apis=True,
        )
    )

    with TestClient(app) as client:
        for contact_id, phone, outcome in [
            ("contact-7", "+15555550123", "connected_right_person"),
            ("contact-8", "+15555550124", "voicemail_matching_name"),
            ("contact-9", "+15555550125", "wrong_number"),
            ("contact-10", "+15555550126", "no_answer"),
        ]:
            response = client.post(
                "/feedback",
                json={
                    "client_id": "beacon_fleet",
                    "contact_id": contact_id,
                    "phone_e164": phone,
                    "outcome": outcome,
                    "sequence_id": "campaign-1",
                },
            )
            assert response.status_code == 201
            assert response.json()["stored"] is True

        cal = client.get("/calibration", params={"client_id": "beacon_fleet"}).json()

    assert cal["total_feedback"] == 4
    assert cal["evaluated_dials"] == 3
    assert cal["confirmed_matches"] == 2
    assert cal["confirmed_mismatches"] == 1
    assert cal["inconclusive_no_answer"] == 1
    assert cal["precision"] == round(2 / 3, 4)
    assert cal["conservative_precision"] == round(2 / 4, 4)


def test_admin_dashboard_renders_metrics(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'engine.db'}",
            enable_address_find=False,
            enable_tracerfy=False,
            enable_web_retrieval=False,
            enable_prontohq=False,
            enable_arello=False,
            enable_lusha=False,
            mock_external_apis=True,
        )
    )

    with TestClient(app) as client:
        response = client.get("/admin")

    assert response.status_code == 200
    assert "Mobile Intelligence Waterfall" in response.text
    assert "Validation cache entries" in response.text
