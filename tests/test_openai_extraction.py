from __future__ import annotations

from mobile_intelligence.config import Settings
from mobile_intelligence.models import Contact, SourceName
from mobile_intelligence.openai_extraction import OpenAIExtractor


def test_openai_extractor_builds_responses_request_with_nano_model() -> None:
    extractor = OpenAIExtractor(
        Settings(openai_api_key="test-key", openai_model="gpt-5.4-nano")
    )
    request = extractor.build_request(
        text="Call Alex at 555-555-0199",
        contact=Contact(
            contact_id="c-3",
            client_id="beacon_fleet",
            first_name="Alex",
            last_name="Morgan",
            company_name="Morgan Fleet",
            persona_type="automotive",
            state="TN",
        ),
        source=SourceName.WEB_RETRIEVAL,
        source_url="https://example.com",
    )

    assert request.url == "https://api.openai.com/v1/responses"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert request.json["model"] == "gpt-5.4-nano"
    assert request.json["text"]["format"]["type"] == "json_schema"
    assert "Alex Morgan" in request.json["input"]
