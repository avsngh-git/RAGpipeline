"""Lexical (BM25) scoring constants and the results a lexical search returns."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from research_platform.search.contracts import (
    SearchFilters,
    SearchResultStatus,
    _search_result_status,
)

BM25_K1 = 1.5
BM25_B = 0.75
IndexRole = Literal["evidence", "paper"]


@dataclass(frozen=True)
class LexicalHit:
    """One positive-score lexical result mapped to its authoritative ID."""

    stable_id: str
    paper_id: str
    row: int
    score: float


@dataclass(frozen=True)
class LexicalSearchResult:
    """Exact eligibility and positive-match counts for one bounded lexical query."""

    hits: tuple[LexicalHit, ...]
    available_count: int
    eligible_count: int
    limit: int
    truncated: bool
    applied_filters: SearchFilters = SearchFilters()

    @property
    def result_status(self) -> SearchResultStatus:
        """Distinguish empty filter scope from eligible records with no lexical hit."""
        return _search_result_status(self.eligible_count, len(self.hits))

    def __post_init__(self) -> None:
        if (
            isinstance(self.limit, bool)
            or not isinstance(self.limit, int)
            or self.limit <= 0
        ):
            raise ValueError("limit must be a positive integer")
        if (
            isinstance(self.available_count, bool)
            or not isinstance(self.available_count, int)
            or self.available_count < 0
        ):
            raise ValueError("available_count must be a non-negative integer")
        if (
            isinstance(self.eligible_count, bool)
            or not isinstance(self.eligible_count, int)
            or self.eligible_count < 0
        ):
            raise ValueError("eligible_count must be a non-negative integer")
        if not isinstance(self.truncated, bool):
            raise ValueError("truncated must be boolean")
        if not isinstance(self.applied_filters, SearchFilters):
            raise ValueError("applied_filters must be SearchFilters")
        if self.available_count < len(self.hits):
            raise ValueError("available_count cannot be smaller than returned hits")
        if self.available_count > self.eligible_count:
            raise ValueError("positive matches cannot exceed eligible records")
        if len(self.hits) > self.limit:
            raise ValueError("returned lexical hits exceed the query limit")
        if self.truncated != (self.available_count > self.limit):
            raise ValueError("truncated must match the available hit count and limit")
