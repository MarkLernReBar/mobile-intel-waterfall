# mobile-intel-waterfall

**Flat mobile enrichment pipelines burn API spend on redundant vendors, pay for Twilio Identity Match on landlines, and re-bill identical phone numbers across retries and tiers.**
`mobile-intel-waterfall` executes a four-tier early-stopping discovery waterfall with a pluggable Tier-3 `WebRetrievalAdapter`, SHA-256 cached Twilio Lookup Line Type and Identity Match validation, per-contact cost caps, an itemized SQLite cost ledger, and dial-outcome calibration on Python 3.11+ with `fastapi`, `httpx`, and `pydantic`.

[![CI](https://github.com/MarkLernReBar/mobile-intel-waterfall/actions/workflows/ci.yml/badge.svg)](https://github.com/MarkLernReBar/mobile-intel-waterfall/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![25 tests passing](https://img.shields.io/badge/tests-25%20passing-brightgreen.svg)
![fastapi | httpx | pydantic](https://img.shields.io/badge/dependencies-fastapi%20%7C%20httpx%20%7C%20pydantic-blue.svg)
[![MIT License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## Why standard approaches break

Calling every phone data provider in parallel for every contact buys duplicate numbers, sends expensive identity checks against landlines, and leaves operators without ground-truth dial accuracy. `mobile-intel-waterfall` enforces spend discipline and provenance at every tier boundary.

| Failure mode | What naive setups do | What mobile-intel-waterfall guarantees mechanically |
| --- | --- | --- |
| Paying all vendors on every contact | Call skip-trace, web search, specialty registries, and fallback providers in one flat fan-out even when an early source already found a verified mobile. | `EnrichmentOrchestrator` runs tiers in order (`address_find`, `tracerfy`, `multi_source`, `lusha`) and stops immediately once the top candidate reaches `ConfidenceLabel.HIGH`, keeping downstream tiers at `$0`. |
| Duplicate Twilio Lookup billing | Re-validate the same phone number when two tiers surface it or when a batch reruns on overlapping contacts. | `TwilioLookupValidator` hashes `(phone_e164, first_name, last_name)` with SHA-256 into SQLite `validation_cache`. Cross-tier matches reuse validation at `$0.0000` while preserving multi-source corroboration in `score_candidates`. |
| Wasted Identity Match spend on landlines | Request carrier line type and Identity Match in a single call, paying `$0.10` for Identity Match on VoIP and landline numbers. | `_validate_with_twilio` checks `line_type_intelligence` (`$0.008`) first and returns immediately unless `line_type == LineType.MOBILE`. `per_contact_cost_cap_usd` halts further lookups if spend reaches the configured cap. |
| Uncalibrated confidence scores | Treat vendor scores as truth without tracking whether outbound dials actually reached the right person. | `POST /feedback` persists `DialFeedback` outcomes in SQLite and `Storage.calibration_summary` computes empirical precision (`tp / evaluated`) alongside finite-sample conservative precision (`tp / (evaluated + 1)`), excluding `no_answer`. |

## Verify in 30 seconds

Install the package with dev tools, run all 25 offline tests, and run the offline demo with zero external API keys:

```sh
python -m pip install -e ".[dev]"
MOCK_EXTERNAL_APIS=true PYTHONPATH=src python3 -m pytest -q
MOCK_EXTERNAL_APIS=true PYTHONPATH=src python3 examples/demo.py
```

`examples/demo.py` runs four offline proofs against a temporary SQLite database. It proves Tier-2 early stopping with zero Lusha calls, cross-tier Twilio cache deduplication with corroboration and zero repeat billing, itemized unit-cost ledger logging, and dial-outcome calibration. Captured output:

```text
=== 1. EARLY-STOPPING 4-TIER WATERFALL ===
  acme-001: resolved_address='412 Oak Ridge Rd, Austin TX' -> top=+15555550140 (high, score=75)
  stopped at tier=tracerfy | sources_attempted=['address_find', 'tracerfy'] | lusha_calls=0 | cost=$0.1680

=== 2. CROSS-TIER CACHE DEDUPE AND CORROBORATION ===
  northwind-001 pass 1: top=+15555550188 (high, score=80, sources=['tracerfy', 'web_retrieval'])
  twilio uncached calls=1 (deduped across tracerfy + web_retrieval) | cost=$0.1800
  northwind-001 pass 2 (cached): twilio uncached calls=0 (0 duplicate billing) | cost=$0.0720

=== 3. UNIT-COST LEDGER ===
  acme_services   acme-001      address_find  $0.0100  (discovery:address_find)
  acme_services   acme-001      tracerfy      $0.0500  (discovery:tracerfy)
  acme_services   acme-001      twilio_lookup $0.1080  (tracerfy:+15555550140)
  northwind_field northwind-001 address_find  $0.0100  (discovery:address_find)
  northwind_field northwind-001 tracerfy      $0.0500  (discovery:tracerfy)
  northwind_field northwind-001 twilio_lookup $0.1080  (tracerfy:+15555550188)
  northwind_field northwind-001 web_retrieval $0.0120  (discovery:multi_source)
  northwind_field northwind-001 address_find  $0.0100  (discovery:address_find)
  northwind_field northwind-001 tracerfy      $0.0500  (discovery:tracerfy)
  northwind_field northwind-001 web_retrieval $0.0120  (discovery:multi_source)
  totals: logged_cost=$0.4200, validation_cache_entries=2

=== 4. DIAL-OUTCOME CALIBRATION ===
  total_feedback=5 (evaluated=4, no_answer=1)
  precision=0.7500 (3/4) | conservative_precision=0.6000 (tp/(k+1)=3/5)

PASS: 4-tier early stop, cross-tier cache dedupe, unit-cost ledger, and dial calibration verified offline.
```

## Architecture and core mechanics

Sources inside each tier run concurrently through `asyncio.gather`. Between tiers, `EnrichmentOrchestrator` attaches resolved context updates (such as mailing address from Tier 1), validates unseen candidates against the cached Twilio validator, re-scores corroborated candidates, and stops as soon as the top candidate hits `HIGH`.

```mermaid
flowchart TD
  IN["Contact input"] --> T1["Tier 1: AddressFindSource"]
  T1 -->|"attach resolved address"| T2["Tier 2: TracerfySource"]
  T2 --> VAL1["TwilioLookupValidator + SQLite cache"]
  VAL1 --> G1{"Top score >= 75 (HIGH)?"}
  G1 -->|Yes| OUT["Return EnrichmentResult + Cost Ledger"]
  G1 -->|No| T3["Tier 3 parallel: WebRetrievalSource + ArelloSource + ProntoHQSource"]
  T3 --> VAL2["Cached validate + cross-tier corroboration"]
  VAL2 --> G2{"Top score >= 75 (HIGH)?"}
  G2 -->|Yes| OUT
  G2 -->|No| T4["Tier 4: LushaSource fallback"]
  T4 --> VAL3["Cached validate + final score"]
  VAL3 --> OUT
  OUT --> FB["POST /feedback -> GET /calibration"]
```

### 1. Four-tier early-stopping waterfall (`orchestrator.py`, `sources.py`)

`build_tiers(settings)` constructs four ordered stages:

1. `address_find` resolves a contact mailing address when absent and passes it to downstream tiers via `DiscoveryResult.context_updates`.
2. `tracerfy` runs skip-trace lookup only when an address is present.
3. `multi_source` runs `WebRetrievalSource`, persona-gated `ArelloSource` (enabled only for `PersonaType.PROPERTY_MANAGEMENT`), and `ProntoHQSource` in parallel.
4. `lusha` runs as a final fallback only if earlier tiers did not achieve `HIGH` confidence.

### 2. Pluggable Tier-3 web retrieval (`WebRetrievalAdapter`)

`WebRetrievalSource` depends on the `WebRetrievalAdapter` protocol instead of a hardcoded search client. Supply any object implementing `async def search(self, contact: Contact) -> WebRetrievalResponse` to `WebRetrievalSource(settings, adapter=...)`, `build_tiers(settings, web_retrieval_adapter=...)`, or `create_app(settings, web_retrieval_adapter=...)`. The default `HttpWebRetrievalAdapter` posts queries to `WEB_RETRIEVAL_BASE_URL/v2/search` and feeds returned pages through `OpenAIExtractor` (or deterministic regex fallback offline).

### 3. Two-step Twilio Lookup and cross-tier cache deduplication (`validation.py`)

`TwilioLookupValidator` computes `validation_cache_key(phone_e164, first_name, last_name)` using SHA-256 and checks SQLite `validation_cache` before issuing any network call. Live lookups call `line_type_intelligence` first (`$0.008`) and call `identity_match` (`$0.10`) only for mobile numbers. Inside `EnrichmentOrchestrator`, if a later tier discovers an already-validated phone number from a second source, the orchestrator copies the cached line type and identity score at `$0.0000` so `score_candidates` still awards the multi-source corroboration bonus (`+12` per additional source, up to 3).

### 4. Confidence scoring (`scoring.py`)

`score_candidates` groups records by normalized E.164 phone number and computes a 0 to 100 score from four components:

- Base score of `20`, plus `20` for `LineType.MOBILE` or minus `25` for `LANDLINE`, `VOIP`, or `DISCONNECTED`.
- Identity Match credit of `35` when `identity_match_passed` is true, or `min(score, 79) // 5` for partial scores.
- Multi-source corroboration bonus of `12` per additional independent source (capped at 3 extra sources).
- Highest source quality weight (`ARELLO=18`, `WEB_RETRIEVAL=14`, `PRONTOHQ=12`, `MANUAL=20`).

Scores of `75+` map to `HIGH`, `50-74` to `MEDIUM`, `1-49` to `LOW`, and `0` to `NONE`.

### 5. Unit-cost ledger and dial-outcome calibration (`storage.py`, `api.py`)

Every positive discovery or validation cost logs a row in SQLite `costs` with `client_id`, `contact_id`, `source`, `amount_usd`, and `detail` (`discovery:<tier>` or `<tier>:<phone_e164>`). Every dial outcome posted to `POST /feedback` persists in SQLite `feedback`, and `GET /calibration` computes both empirical precision and finite-sample conservative precision (`confirmed_matches / (evaluated_dials + 1)`), keeping `no_answer` separate from verified hits and mismatches.

## HTTP API and batch CLI

Start the FastAPI server locally with mock mode enabled by default:

```sh
cp .env.example .env
uvicorn mobile_intelligence.api:app --reload
```

| Endpoint | Method | What it does |
| --- | --- | --- |
| `/health` | `GET` | Report mock mode, enabled sources, and ordered waterfall tiers. |
| `/enrich` | `POST` | Run the four-tier waterfall for one `Contact` payload and return `EnrichmentResult`. |
| `/feedback` | `POST` | Store a `DialFeedback` outcome (`connected_right_person`, `wrong_number`, `disconnected`, `voicemail_matching_name`, `voicemail_different_name`, `no_answer`). |
| `/costs` | `GET` | List logged unit-cost rows, optionally filtered by `client_id`. |
| `/calibration` | `GET` | Return dial precision, conservative precision, and per-outcome counts. |
| `/metrics` | `GET` | Return total logged spend, feedback count, and validation cache entries. |
| `/admin` | `GET` | Render an HTML overview of spend, cache entries, and recent cost rows. |

Run the offline CSV batch runner against the synthetic sample contacts:

```sh
MOCK_EXTERNAL_APIS=true PYTHONPATH=src python3 -m mobile_intelligence.batch \
  samples/sample_contacts.csv \
  out/results.csv \
  --client-id acme_services
```

## Python API example

```python
import asyncio
from mobile_intelligence import (
    Contact,
    EnrichmentOrchestrator,
    Settings,
    Storage,
    TwilioLookupValidator,
    WebRetrievalResponse,
    build_tiers,
)


class LocalDirectoryAdapter:
    async def search(self, contact: Contact) -> WebRetrievalResponse:
        return WebRetrievalResponse(
            items=[{"url": "https://directory.example", "text": "Direct cell: (555) 555-0188"}],
            cost_usd=0.012,
        )


async def main() -> None:
    settings = Settings(database_url="sqlite:///./demo.db", mock_external_apis=True)
    storage = Storage(settings.database_url)
    await storage.initialize()
    orchestrator = EnrichmentOrchestrator(
        tiers=build_tiers(settings, web_retrieval_adapter=LocalDirectoryAdapter()),
        validator=TwilioLookupValidator(settings, storage),
        storage=storage,
        settings=settings,
    )
    result = await orchestrator.enrich(
        Contact(
            contact_id="acme-001",
            client_id="acme_services",
            first_name="Jamie",
            last_name="Rivers",
            company_name="Rivers Pool Service",
            state="TX",
        )
    )
    print(result.final_top_number, result.final_confidence.value, result.total_cost_usd)


asyncio.run(main())
```

## Project layout

```text
examples/
  demo.py                     offline 4-tier waterfall, cache dedupe, ledger, and calibration demo
samples/
  sample_contacts.csv         synthetic multi-tenant contact CSV for batch testing
src/mobile_intelligence/
  api.py                      FastAPI service (/health, /enrich, /feedback, /costs, /calibration, /admin)
  batch.py                    CSV batch runner and ground-truth grader
  config.py                   Pydantic Settings and cost-cap configuration
  extraction.py               deterministic regex phone extraction and context snippets
  models.py                   Pydantic domain schemas (Contact, CandidateNumber, EnrichmentResult, DialFeedback)
  openai_extraction.py        optional OpenAI Responses structured extraction with regex fallback
  orchestrator.py             four-tier early-stopping waterfall and cross-tier cache reuse
  phone.py                    US E.164 phone normalization and extraction
  scoring.py                  multi-source corroboration and confidence scoring
  sources.py                  Tier 1-4 sources and pluggable WebRetrievalAdapter protocol
  storage.py                  SQLite validation cache, cost ledger, and calibration summary
  validation.py               two-step Twilio Lookup client and SHA-256 cache key
tests/                        25 offline unit and API tests (MOCK_EXTERNAL_APIS=true)
```

## Development

```sh
ruff check src tests examples
mypy src --ignore-missing-imports
MOCK_EXTERNAL_APIS=true PYTHONPATH=src python3 -m pytest -v
MOCK_EXTERNAL_APIS=true PYTHONPATH=src python3 examples/demo.py
```

## License

MIT License. Copyright (c) 2026 Mark Lerner. See [`LICENSE`](LICENSE).

<!-- PORTFOLIO_STACK_START -->
## Part of the Proof-Carrying Agents stack

This repository belongs to **Layer 1. Honest perception, prospect intelligence, and grounded decisions** in Mark Lerner's open-source [Proof-Carrying Agents portfolio](https://github.com/MarkLernReBar). Every repository replaces prompt guesswork with a mechanical check you can verify offline.

| Repository | Mechanical guarantee |
| --- | --- |
| [openprospect](https://github.com/MarkLernReBar/openprospect) | Open-source, provider-agnostic B2B prospect research and enrichment plugin for Claude Code, Codex, Cursor, and Antigravity (8 skills, 10 MCP tools) |
| [domain-footprint-probe](https://github.com/MarkLernReBar/domain-footprint-probe) | Zero-LLM operational software fingerprinter, static-plus-XHR inventory counter, zero-eval recipe compiler, and public registry clients |
| [localcrawl](https://github.com/MarkLernReBar/localcrawl) | Self-hosted, SSRF-hardened Firecrawl-compatible API, CLI, Python SDK, and MCP server |
| [conformal-discovery-bandit](https://github.com/MarkLernReBar/conformal-discovery-bandit) | Cold-start conformal threshold calibrator, 4-channel SPRT discovery bandit, and ground-truth-free decision-drift ledger |
| [decision-spec](https://github.com/MarkLernReBar/decision-spec) | YAML decision compiler with selection over generation and conformal calibration |
| [evidence-web](https://github.com/MarkLernReBar/evidence-web) | SSRF DNS-pinned web fetch, HTTP 200 CAPTCHA guards, and CDP render checks |
| [quotebank](https://github.com/MarkLernReBar/quotebank) | Zero-AWS TypeScript HMAC search relays, R2 Page Bank, DO pacer, and 0ms quote verification |
| [fact-truth-spine](https://github.com/MarkLernReBar/fact-truth-spine) | Prompt-injection HTML sanitizer, exact-offset UUIDv5 fact spine, 6-stage eligibility DAG, and 9-dim supply safety |
| [mail-oracle](https://github.com/MarkLernReBar/mail-oracle) | Pure-Python RFC 1035 DNS topology, 4-tier email lattice, and zero-false-verified QA |
| [measured-osint-skills](https://github.com/MarkLernReBar/measured-osint-skills) | Holdout-measured OSINT agent skills with explicit refusal contracts |
| **mobile-intel-waterfall** (this repo) | 4-tier early-stop mobile discovery waterfall with cached Twilio Lookup validation |

Explore all 6 layers and the complete 50-repository architecture map on the [MarkLernReBar profile](https://github.com/MarkLernReBar).
<!-- PORTFOLIO_STACK_END -->
