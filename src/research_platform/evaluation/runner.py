"""Score the search of every query in a development calibration set."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Protocol, cast

from research_platform.evaluation.calibration import CalibrationDataset, QuestionFamily
from research_platform.evaluation.matching import SourceEvidenceRegion
from research_platform.evaluation.scoring import QueryFamilyScore, score_query_family
from research_platform.evaluation.source_alignment import SourceAlignmentDataset
from research_platform.search.contracts import (
    EvidenceHit,
    PaperHit,
    RetrievalMode,
    SearchOperation,
    SearchRequest,
    SearchResponse,
)


class SearchService(Protocol):
    """Async search boundary used by production adapters and deterministic fakes."""

    async def search(
        self, request: SearchRequest
    ) -> SearchResponse[PaperHit] | SearchResponse[EvidenceHit]: ...


@dataclass(frozen=True)
class QueryResult:
    """The score of one query, or ``None`` when its paper or evidence search failed."""

    family_id: str
    query_id: str
    score: QueryFamilyScore | None
    failed_searches: int


async def evaluate_calibration(
    search_service: SearchService,
    calibration: CalibrationDataset,
    alignments: SourceAlignmentDataset,
    *,
    retrieval_profile_id: str,
    mode: RetrievalMode,
    limit: int = 10,
    regions_by_evidence_id: Mapping[str, SourceEvidenceRegion],
    eligible_paper_ids_by_query: Mapping[str, Collection[str]] | None = None,
) -> tuple[QueryResult, ...]:
    """Search and score development queries; a held-out set is refused."""
    if calibration.dataset_kind != "calibration" or any(
        family.split != "development" for family in calibration.families
    ):
        raise ValueError("calibration evaluation requires development-only data")

    async def search(
        text: str, family: QuestionFamily, operation: SearchOperation
    ) -> SearchResponse[PaperHit] | SearchResponse[EvidenceHit] | None:
        request = SearchRequest(
            query=text,
            snapshot_id=calibration.snapshot_id,
            retrieval_profile_id=retrieval_profile_id,
            mode=mode,
            operation=operation,
            filters=family.filters,
            limit=limit,
        )
        try:
            return await search_service.search(request)
        except Exception:
            # The other queries still count; the caller reports the failures.
            return None

    results: list[QueryResult] = []
    for family in calibration.families:
        for query in family.queries:
            papers = await search(query.text, family, SearchOperation.PAPER_SEARCH)
            evidence = await search(query.text, family, SearchOperation.EVIDENCE_SEARCH)
            score = None
            if papers is not None and evidence is not None:
                score = score_query_family(
                    calibration,
                    family_id=family.id,
                    query_id=query.id,
                    paper_result_snapshot_id=papers.snapshot_id,
                    evidence_result_snapshot_id=evidence.snapshot_id,
                    paper_hits=cast(SearchResponse[PaperHit], papers).hits,
                    evidence_hits=cast(SearchResponse[EvidenceHit], evidence).hits,
                    regions_by_evidence_id=regions_by_evidence_id,
                    alignments=alignments,
                    eligible_paper_ids=(eligible_paper_ids_by_query or {}).get(
                        query.id
                    ),
                )
            results.append(
                QueryResult(
                    family_id=family.id,
                    query_id=query.id,
                    score=score,
                    failed_searches=[papers, evidence].count(None),
                )
            )
    return tuple(results)
