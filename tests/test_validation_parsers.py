from __future__ import annotations

from mobile_intelligence.models import LineType
from mobile_intelligence.validation import parse_identity_score, parse_line_type


def test_parse_identity_score_reads_twilio_summary_score() -> None:
    payload = {
        "identity_match": {
            "first_name_match": "exact_match",
            "last_name_match": "exact_match",
            "summary_score": 90,
        }
    }
    assert parse_identity_score(payload) == 90


def test_parse_identity_score_returns_zero_when_no_data() -> None:
    assert parse_identity_score({"identity_match": None}) == 0
    assert parse_identity_score({}) == 0


def test_parse_identity_score_falls_back_to_legacy_keys() -> None:
    assert parse_identity_score({"identity_match": {"match_score": 75}}) == 75
    assert parse_identity_score({"identity_match": {"score": 60}}) == 60


def test_parse_line_type_reads_twilio_line_type_intelligence() -> None:
    payload = {"line_type_intelligence": {"type": "mobile", "carrier_name": "Verizon"}}
    assert parse_line_type(payload) == LineType.MOBILE


def test_parse_line_type_unknown_when_missing() -> None:
    assert parse_line_type({}) == LineType.UNKNOWN
