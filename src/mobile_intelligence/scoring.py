from __future__ import annotations

from collections import defaultdict

from mobile_intelligence.models import (
    CandidateNumber,
    ConfidenceLabel,
    LineType,
    ScoredCandidate,
    SourceName,
)

SOURCE_WEIGHTS = {
    SourceName.ARELLO: 18,
    SourceName.WEB_RETRIEVAL: 14,
    SourceName.PRONTOHQ: 12,
    SourceName.MANUAL: 20,
}


def score_candidates(candidates: list[CandidateNumber]) -> list[ScoredCandidate]:
    grouped: dict[str, list[CandidateNumber]] = defaultdict(list)
    for candidate in candidates:
        grouped[candidate.phone_e164].append(candidate)

    scored: list[ScoredCandidate] = []
    for phone, group in grouped.items():
        sources = sorted({candidate.source for candidate in group})
        best = max(
            group,
            key=lambda candidate: (
                candidate.identity_match_passed,
                candidate.identity_match_score or 0,
                SOURCE_WEIGHTS.get(candidate.source, 0),
            ),
        )
        score = 20
        if best.line_type == LineType.MOBILE:
            score += 20
        elif best.line_type in {LineType.LANDLINE, LineType.VOIP, LineType.DISCONNECTED}:
            score -= 25

        if best.identity_match_passed:
            score += 35
        elif best.identity_match_score is not None:
            score += max(0, min(best.identity_match_score, 79)) // 5

        score += min(len(sources) - 1, 3) * 12
        score += max(SOURCE_WEIGHTS.get(source, 0) for source in sources)
        score = max(0, min(100, score))

        if score >= 75:
            label = ConfidenceLabel.HIGH
        elif score >= 50:
            label = ConfidenceLabel.MEDIUM
        elif score > 0:
            label = ConfidenceLabel.LOW
        else:
            label = ConfidenceLabel.NONE

        scored.append(
            ScoredCandidate(
                **best.model_dump(exclude={"phone_e164"}),
                phone_e164=phone,
                confidence_score=score,
                confidence_label=label,
                source_count=len(sources),
                sources=sources,
            )
        )

    return sorted(
        scored,
        key=lambda candidate: (
            candidate.confidence_score,
            candidate.identity_match_passed,
            candidate.source_count,
        ),
        reverse=True,
    )
