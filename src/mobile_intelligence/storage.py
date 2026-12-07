from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from mobile_intelligence.models import CandidateNumber, DialFeedback, FeedbackOutcome

_POSITIVE_OUTCOMES = {
    FeedbackOutcome.CONNECTED_RIGHT_PERSON.value,
    FeedbackOutcome.VOICEMAIL_MATCHING_NAME.value,
}
_NEGATIVE_OUTCOMES = {
    FeedbackOutcome.WRONG_NUMBER.value,
    FeedbackOutcome.DISCONNECTED.value,
    FeedbackOutcome.VOICEMAIL_DIFFERENT_NAME.value,
}


def _db_path(database_url: str | Path) -> Path:
    value = str(database_url)
    if value.startswith("sqlite:///"):
        return Path(value.replace("sqlite:///", "", 1))
    return Path(value)


class Storage:
    def __init__(self, database_url: str | Path) -> None:
        self.path = _db_path(database_url)

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript(
                """
                create table if not exists validation_cache (
                  cache_key text primary key,
                  candidate_json text not null,
                  created_at text not null default current_timestamp
                );
                create table if not exists costs (
                  id integer primary key autoincrement,
                  client_id text not null,
                  contact_id text not null,
                  source text not null,
                  amount_usd real not null,
                  detail text,
                  created_at text not null default current_timestamp
                );
                create index if not exists idx_costs_client on costs(client_id);
                create table if not exists feedback (
                  id integer primary key autoincrement,
                  client_id text not null,
                  contact_id text not null,
                  phone_e164 text not null,
                  outcome text not null,
                  sequence_id text,
                  call_id text,
                  occurred_at text not null,
                  metadata_json text not null
                );
                create index if not exists idx_feedback_phone on feedback(phone_e164);
                """
            )

    async def get_cached_validation(self, cache_key: str) -> CandidateNumber | None:
        with closing(sqlite3.connect(self.path)) as conn:
            row = conn.execute(
                "select candidate_json from validation_cache where cache_key = ?",
                (cache_key,),
            ).fetchone()
        if not row:
            return None
        return CandidateNumber.model_validate_json(row[0])

    async def cache_validation(self, cache_key: str, candidate: CandidateNumber) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                """
                insert or replace into validation_cache(cache_key, candidate_json)
                values (?, ?)
                """,
                (cache_key, candidate.model_dump_json()),
            )

    async def log_cost(
        self,
        *,
        client_id: str,
        contact_id: str,
        source: str,
        amount_usd: float,
        detail: str | None = None,
    ) -> None:
        if amount_usd <= 0:
            return
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                """
                insert into costs(client_id, contact_id, source, amount_usd, detail)
                values (?, ?, ?, ?, ?)
                """,
                (client_id, contact_id, source, amount_usd, detail),
            )

    async def list_costs(self, client_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "select client_id, contact_id, source, amount_usd, detail, created_at from costs"
        )
        params: tuple[Any, ...] = ()
        if client_id:
            query += " where client_id = ?"
            params = (client_id,)
        query += " order by created_at desc, id desc"
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    async def store_feedback(self, feedback: DialFeedback) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                """
                insert into feedback(
                  client_id, contact_id, phone_e164, outcome, sequence_id,
                  call_id, occurred_at, metadata_json
                )
                values (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    feedback.client_id,
                    feedback.contact_id,
                    feedback.phone_e164,
                    feedback.outcome.value,
                    feedback.sequence_id,
                    feedback.call_id,
                    feedback.occurred_at.isoformat(),
                    json.dumps(feedback.metadata),
                ),
            )

    async def calibration_summary(self, client_id: str | None = None) -> dict[str, Any]:
        """Aggregate dial outcomes into verified precision and conservative hit rate."""
        query = "select outcome, count(*) from feedback"
        params: tuple[Any, ...] = ()
        if client_id:
            query += " where client_id = ?"
            params = (client_id,)
        query += " group by outcome"
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute(query, params).fetchall()

        outcomes = {outcome: int(count) for outcome, count in rows}
        confirmed_matches = sum(outcomes.get(k, 0) for k in _POSITIVE_OUTCOMES)
        confirmed_mismatches = sum(outcomes.get(k, 0) for k in _NEGATIVE_OUTCOMES)
        inconclusive = outcomes.get(FeedbackOutcome.NO_ANSWER.value, 0)
        evaluated = confirmed_matches + confirmed_mismatches
        precision = round(confirmed_matches / evaluated, 4) if evaluated else None
        conservative_precision = (
            round(confirmed_matches / (evaluated + 1), 4) if evaluated else None
        )
        return {
            "total_feedback": sum(outcomes.values()),
            "evaluated_dials": evaluated,
            "confirmed_matches": confirmed_matches,
            "confirmed_mismatches": confirmed_mismatches,
            "inconclusive_no_answer": inconclusive,
            "precision": precision,
            "conservative_precision": conservative_precision,
            "outcomes": outcomes,
        }

    async def metrics(self) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as conn:
            total_cost = conn.execute(
                "select coalesce(sum(amount_usd), 0) from costs"
            ).fetchone()[0]
            feedback_count = conn.execute("select count(*) from feedback").fetchone()[0]
            validation_count = conn.execute(
                "select count(*) from validation_cache"
            ).fetchone()[0]
        return {
            "total_cost_usd": round(float(total_cost), 4),
            "feedback_count": feedback_count,
            "validation_cache_entries": validation_count,
        }
