from __future__ import annotations

import html
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, Query, status
from fastapi.responses import HTMLResponse

from mobile_intelligence.config import Settings, get_settings
from mobile_intelligence.models import Contact, DialFeedback, EnrichmentResult
from mobile_intelligence.orchestrator import EnrichmentOrchestrator
from mobile_intelligence.sources import WebRetrievalAdapter, build_sources, build_tiers
from mobile_intelligence.storage import Storage
from mobile_intelligence.validation import TwilioLookupValidator


def create_app(
    settings: Settings | None = None,
    *,
    web_retrieval_adapter: WebRetrievalAdapter | None = None,
) -> FastAPI:
    runtime_settings = settings or get_settings()
    storage = Storage(runtime_settings.database_url)
    sources = build_sources(runtime_settings, web_retrieval_adapter=web_retrieval_adapter)
    tiers = build_tiers(runtime_settings, web_retrieval_adapter=web_retrieval_adapter)
    validator = TwilioLookupValidator(runtime_settings, storage)
    orchestrator = EnrichmentOrchestrator(
        tiers=tiers,
        validator=validator,
        storage=storage,
        settings=runtime_settings,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await storage.initialize()
        yield

    app = FastAPI(title="Mobile Intelligence Waterfall", lifespan=lifespan)
    app.state.settings = runtime_settings
    app.state.storage = storage
    app.state.orchestrator = orchestrator

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "mock_external_apis": runtime_settings.mock_external_apis,
            "sources_enabled": [source.name.value for source in sources],
            "tiers": [
                {"name": tier.name, "sources": [s.name.value for s in tier.sources]}
                for tier in tiers
            ],
        }

    @app.post("/enrich")
    async def enrich(contact: Contact) -> EnrichmentResult:
        return await orchestrator.enrich(contact)

    @app.post("/feedback", status_code=status.HTTP_201_CREATED)
    async def feedback(payload: DialFeedback) -> dict[str, bool]:
        await storage.store_feedback(payload)
        return {"stored": True}

    @app.get("/costs")
    async def costs(client_id: str | None = Query(default=None)) -> dict[str, Any]:
        return {"costs": await storage.list_costs(client_id=client_id)}

    @app.get("/calibration")
    async def calibration(client_id: str | None = Query(default=None)) -> dict[str, Any]:
        return await storage.calibration_summary(client_id=client_id)

    @app.get("/metrics")
    async def metrics() -> dict[str, Any]:
        return await storage.metrics()

    @app.get("/admin", response_class=HTMLResponse)
    async def admin() -> str:
        current_metrics = await storage.metrics()
        recent_costs = (await storage.list_costs())[:25]
        rows = "\n".join(
            "<tr>"
            f"<td>{html.escape(str(row['created_at']))}</td>"
            f"<td>{html.escape(str(row['client_id']))}</td>"
            f"<td>{html.escape(str(row['contact_id']))}</td>"
            f"<td>{html.escape(str(row['source']))}</td>"
            f"<td>${row['amount_usd']:.4f}</td>"
            f"<td>{html.escape(str(row['detail'] or ''))}</td>"
            "</tr>"
            for row in recent_costs
        )
        return f"""
        <!doctype html>
        <html lang="en">
          <head>
            <meta charset="utf-8">
            <title>Mobile Intelligence Waterfall</title>
            <style>
              body {{
                font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif;
                margin: 32px;
                color: #1f2933;
              }}
              h1 {{ font-size: 24px; margin-bottom: 4px; }}
              .metrics {{ display: flex; gap: 16px; margin: 24px 0; flex-wrap: wrap; }}
              .metric {{
                border: 1px solid #d8dee4;
                border-radius: 8px;
                padding: 14px 16px;
                min-width: 180px;
              }}
              .label {{ color: #5f6b7a; font-size: 13px; }}
              .value {{ font-size: 22px; font-weight: 700; margin-top: 6px; }}
              table {{ border-collapse: collapse; width: 100%; margin-top: 12px; }}
              th, td {{
                border-bottom: 1px solid #e5e7eb;
                padding: 10px 8px;
                text-align: left;
                font-size: 14px;
              }}
              th {{ background: #f7f8fa; }}
            </style>
          </head>
          <body>
            <h1>Mobile Intelligence Waterfall</h1>
            <p>Tiered mobile discovery health, unit costs, cache hits, and dial feedback.</p>
            <section class="metrics">
              <div class="metric">
                <div class="label">Total logged cost</div>
                <div class="value">${current_metrics['total_cost_usd']:.4f}</div>
              </div>
              <div class="metric">
                <div class="label">Feedback outcomes</div>
                <div class="value">{current_metrics['feedback_count']}</div>
              </div>
              <div class="metric">
                <div class="label">Validation cache entries</div>
                <div class="value">{current_metrics['validation_cache_entries']}</div>
              </div>
            </section>
            <h2>Recent Costs</h2>
            <table>
              <thead>
                <tr>
                  <th>Time</th><th>Client</th><th>Contact</th>
                  <th>Source</th><th>Cost</th><th>Detail</th>
                </tr>
              </thead>
              <tbody>{rows}</tbody>
            </table>
          </body>
        </html>
        """

    return app


app = create_app()
