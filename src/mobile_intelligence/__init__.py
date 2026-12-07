"""Cost-disciplined 4-tier mobile phone discovery waterfall and validation engine."""

from mobile_intelligence.config import Settings, get_settings
from mobile_intelligence.models import (
    CandidateNumber,
    ConfidenceLabel,
    Contact,
    DialFeedback,
    DiscoveryResult,
    EnrichmentResult,
    FeedbackOutcome,
    LineType,
    PersonaType,
    ScoredCandidate,
    SourceName,
)
from mobile_intelligence.orchestrator import EnrichmentOrchestrator
from mobile_intelligence.scoring import score_candidates
from mobile_intelligence.sources import (
    AddressFindSource,
    ArelloSource,
    DiscoverySource,
    HttpWebRetrievalAdapter,
    LushaSource,
    ProntoHQSource,
    Tier,
    TracerfySource,
    WebRetrievalAdapter,
    WebRetrievalResponse,
    WebRetrievalSource,
    build_sources,
    build_tiers,
)
from mobile_intelligence.storage import Storage
from mobile_intelligence.validation import TwilioLookupValidator, validation_cache_key

__version__ = "0.1.0"

__all__ = [
    "AddressFindSource",
    "ArelloSource",
    "CandidateNumber",
    "ConfidenceLabel",
    "Contact",
    "DialFeedback",
    "DiscoveryResult",
    "DiscoverySource",
    "EnrichmentOrchestrator",
    "EnrichmentResult",
    "FeedbackOutcome",
    "HttpWebRetrievalAdapter",
    "LineType",
    "LushaSource",
    "PersonaType",
    "ProntoHQSource",
    "ScoredCandidate",
    "Settings",
    "SourceName",
    "Storage",
    "Tier",
    "TracerfySource",
    "TwilioLookupValidator",
    "WebRetrievalAdapter",
    "WebRetrievalResponse",
    "WebRetrievalSource",
    "build_sources",
    "build_tiers",
    "get_settings",
    "score_candidates",
    "validation_cache_key",
    "__version__",
]
