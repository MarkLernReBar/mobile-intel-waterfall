from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./mobile_intelligence.db"
    mock_external_apis: bool = True

    enable_address_find: bool = True
    address_find_api_key: str | None = None
    address_find_url: str = "https://api.address-find.example/v1/resolve"

    enable_tracerfy: bool = True
    tracerfy_api_key: str | None = None
    tracerfy_url: str = "https://api.tracerfy.com/v1/skip-trace"

    enable_web_retrieval: bool = True
    web_retrieval_base_url: str = "https://web-retrieval.example/v1"
    web_retrieval_api_key: str | None = None

    enable_prontohq: bool = True
    prontohq_api_key: str | None = None
    prontohq_url: str = "https://api.prontohq.com/v1/enrich"

    enable_arello: bool = True
    arello_api_key: str | None = None
    arello_url: str = "https://api.arello.com/licensee-verification"

    enable_lusha: bool = True
    lusha_api_key: str | None = None
    lusha_url: str = "https://api.lusha.com/v2/person"

    openai_api_key: str | None = None
    openai_model: str = "gpt-5.4-nano"
    openai_responses_url: str = "https://api.openai.com/v1/responses"

    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_api_key_sid: str | None = None
    twilio_api_key_secret: str | None = None
    twilio_lookup_url: str = "https://lookups.twilio.com/v2/PhoneNumbers"

    source_timeout_seconds: float = 12.0
    max_candidates_per_contact: int = Field(default=8, ge=1, le=25)
    identity_match_min_score: int = Field(default=80, ge=0, le=100)
    per_contact_cost_cap_usd: float = Field(default=0.75, ge=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
