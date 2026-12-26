"""Deterministic source-coordinate matching for returned evidence chunks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TypeAlias
from uuid import UUID

from research_platform.evaluation.source_alignment import (
    CellCoordinate,
    SourceAlignmentDataset,
    TableAnchorAlignment,
    TextAnchorAlignment,
)
from research_platform.ingestion.evidence import (
    ExtractedTable,
    TableCell,
)
from research_platform.search.contracts import EvidenceHit


class SourceMatchingError(ValueError):
    """Returned evidence cannot be reconciled to its canonical source units."""


@dataclass(frozen=True)
class TextEvidenceSpan:
    """One section-local range within a possibly cross-section chunk."""

    section_ordinal: int
    start_offset: int
    end_offset: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.section_ordinal, bool)
            or not isinstance(self.section_ordinal, int)
            or self.section_ordinal < 0
            or isinstance(self.start_offset, bool)
            or not isinstance(self.start_offset, int)
            or self.start_offset < 0
            or isinstance(self.end_offset, bool)
            or not isinstance(self.end_offset, int)
            or self.end_offset <= self.start_offset
        ):
            raise ValueError("text evidence span must be a non-empty source range")


@dataclass(frozen=True)
class TextEvidenceRegion:
    """One retrieved unit's character range in an extracted section."""

    evidence_id: str
    document_id: UUID
    extraction_id: UUID
    section_ordinal: int
    start_offset: int
    end_offset: int
    additional_spans: tuple[TextEvidenceSpan, ...] = ()

    def __post_init__(self) -> None:
        _validate_region_identity(
            self.evidence_id, self.document_id, self.extraction_id
        )
        if (
            isinstance(self.section_ordinal, bool)
            or not isinstance(self.section_ordinal, int)
            or self.section_ordinal < 0
        ):
            raise ValueError("section_ordinal must be a non-negative integer")
        if (
            isinstance(self.start_offset, bool)
            or not isinstance(self.start_offset, int)
            or self.start_offset < 0
            or isinstance(self.end_offset, bool)
            or not isinstance(self.end_offset, int)
            or self.end_offset <= self.start_offset
        ):
            raise ValueError("text source offsets must be an ordered non-empty range")
        if not isinstance(self.additional_spans, tuple) or any(
            not isinstance(span, TextEvidenceSpan) for span in self.additional_spans
        ):
            raise ValueError("additional_spans must contain TextEvidenceSpan values")


@dataclass(frozen=True)
class TableCellCoverage:
    """A source cell or token segment represented in one returned unit."""

    cell: CellCoordinate
    start: int
    end: int
    total_units: int

    def __post_init__(self) -> None:
        if not isinstance(self.cell, CellCoordinate):
            raise ValueError("cell must be a CellCoordinate")
        for name, value in (
            ("start", self.start),
            ("end", self.end),
            ("total_units", self.total_units),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
        if self.total_units <= 0 or not 0 <= self.start < self.end <= self.total_units:
            raise ValueError("cell coverage must be a non-empty in-range interval")


@dataclass(frozen=True)
class TableEvidenceRegion:
    """Cells and rendered table context carried by one retrieved unit."""

    evidence_id: str
    document_id: UUID
    extraction_id: UUID
    table_ordinal: int
    cells: tuple[TableCellCoverage, ...]
    context_types: frozenset[str]

    def __post_init__(self) -> None:
        _validate_region_identity(
            self.evidence_id, self.document_id, self.extraction_id
        )
        if (
            isinstance(self.table_ordinal, bool)
            or not isinstance(self.table_ordinal, int)
            or self.table_ordinal < 0
        ):
            raise ValueError("table_ordinal must be a non-negative integer")
        if not isinstance(self.cells, tuple) or any(
            not isinstance(cell, TableCellCoverage) for cell in self.cells
        ):
            raise ValueError("cells must be a tuple of TableCellCoverage values")
        if not isinstance(self.context_types, frozenset) or any(
            context not in {"caption", "units", "footnotes"}
            for context in self.context_types
        ):
            raise ValueError("context_types contains an unsupported table context")


@dataclass(frozen=True)
class UnalignedEvidenceRegion:
    """A source-linked result whose geometry has no matching anchor representation.

    Captions, figures and other evidence kinds remain in ranking positions and
    judgment-coverage denominators, but cannot satisfy prose or table anchors.
    """

    evidence_id: str
    document_id: UUID
    extraction_id: UUID

    def __post_init__(self) -> None:
        _validate_region_identity(
            self.evidence_id, self.document_id, self.extraction_id
        )


SourceEvidenceRegion: TypeAlias = (
    TextEvidenceRegion | TableEvidenceRegion | UnalignedEvidenceRegion
)


@dataclass(frozen=True)
class SourceAnchorMatch:
    """Coverage of one canonical source anchor by returned search evidence."""

    anchor_id: str
    coverage_fraction: float
    fully_supported: bool
    matched_cells: tuple[CellCoordinate, ...] = ()
    span_coverages: tuple[float, ...] = ()
    missing_context: tuple[str, ...] = ()

    @property
    def directly_supported(self) -> bool:
        """Whether it contains direct prose or one target table cell."""
        return self.fully_supported or (
            bool(self.matched_cells) and not self.missing_context
        )


def regions_from_search_hits(
    hits: Sequence[EvidenceHit],
) -> dict[str, SourceEvidenceRegion]:
    """Build conservative source regions from returned hit provenance.

    Full table rows and canonical text spans are retained. Segmented table-cell
    values are omitted because the public hit does not include the source cell's
    total token count; this keeps partial cells from being credited as complete.
    """
    regions: dict[str, SourceEvidenceRegion] = {}
    for hit in hits:
        if not isinstance(hit, EvidenceHit):
            raise SourceMatchingError("hits must contain EvidenceHit values")
        region = _region_from_search_hit(hit)
        for evidence_id in hit.source_evidence_ids:
            candidate = replace(region, evidence_id=evidence_id)
            existing = regions.get(evidence_id)
            if existing is not None and existing != candidate:
                raise SourceMatchingError(
                    "one source evidence ID has inconsistent returned geometry"
                )
            regions[evidence_id] = candidate
    return regions


def _region_from_search_hit(hit: EvidenceHit) -> SourceEvidenceRegion:
    if hit.kind == "text" and hit.source_spans:
        spans = tuple(
            TextEvidenceSpan(
                section_ordinal=span.section_ordinal,
                start_offset=span.start_offset,
                end_offset=span.end_offset,
            )
            for span in hit.source_spans
        )
        first, *additional = spans
        return TextEvidenceRegion(
            evidence_id=hit.source_evidence_ids[0],
            document_id=hit.document_id,
            extraction_id=hit.extraction_id,
            section_ordinal=first.section_ordinal,
            start_offset=first.start_offset,
            end_offset=first.end_offset,
            additional_spans=tuple(additional),
        )
    if hit.kind in {"table", "table_row_group"} and hit.table_context is not None:
        context = hit.table_context
        cells: dict[CellCoordinate, TableCellCoverage] = {}
        for row in (*context.header_rows, *context.selected_rows):
            for cell in row.cells:
                coordinate = CellCoordinate(cell.row_index, cell.column_index)
                cells[coordinate] = TableCellCoverage(
                    cell=coordinate, start=0, end=1, total_units=1
                )
        context_types = frozenset(
            name
            for name, present in (
                ("caption", bool(context.caption and context.caption.strip())),
                ("units", bool(context.units and context.units.strip())),
                ("footnotes", bool(context.footnotes)),
            )
            if present
        )
        return TableEvidenceRegion(
            evidence_id=hit.source_evidence_ids[0],
            document_id=hit.document_id,
            extraction_id=hit.extraction_id,
            table_ordinal=context.table_ordinal,
            cells=tuple(cells[key] for key in sorted(cells)),
            context_types=context_types,
        )
    return UnalignedEvidenceRegion(
        evidence_id=hit.source_evidence_ids[0],
        document_id=hit.document_id,
        extraction_id=hit.extraction_id,
    )


def match_evidence_hit(
    hit: EvidenceHit,
    regions_by_evidence_id: Mapping[str, SourceEvidenceRegion],
    alignments: SourceAlignmentDataset,
) -> tuple[SourceAnchorMatch, ...]:
    """Match one hit to canonical spans/cells resolved from its evidence IDs."""
    return match_evidence_hits((hit,), regions_by_evidence_id, alignments)


def match_evidence_hits(
    hits: Sequence[EvidenceHit],
    regions_by_evidence_id: Mapping[str, SourceEvidenceRegion],
    alignments: SourceAlignmentDataset,
) -> tuple[SourceAnchorMatch, ...]:
    """Union source coverage across hits, preserving their distinct lineage.

    This supports evidence split across ranked chunks: callers can evaluate each
    result prefix and credit an anchor when its complete annotated source is present.
    Duplicate source IDs and overlapping coordinates are collapsed.
    """
    resolved_regions: list[SourceEvidenceRegion] = []
    seen_evidence_ids: set[str] = set()
    for hit in hits:
        if not isinstance(hit, EvidenceHit):
            raise SourceMatchingError("hits must contain EvidenceHit values")
        for evidence_id in dict.fromkeys(hit.source_evidence_ids):
            region = regions_by_evidence_id.get(evidence_id)
            if region is None:
                raise SourceMatchingError(
                    f"source evidence ID cannot be resolved: {evidence_id}"
                )
            if region.evidence_id != evidence_id:
                raise SourceMatchingError(
                    "resolved source region has a different evidence ID"
                )
            if (
                region.document_id != hit.document_id
                or region.extraction_id != hit.extraction_id
            ):
                raise SourceMatchingError(
                    "source region does not match hit document lineage"
                )
            if evidence_id not in seen_evidence_ids:
                resolved_regions.append(region)
                seen_evidence_ids.add(evidence_id)

    matches: list[SourceAnchorMatch] = []
    for table_alignment in alignments.table_alignments:
        table_regions = [
            region
            for region in resolved_regions
            if isinstance(region, TableEvidenceRegion)
            and region.document_id == table_alignment.document_id
            and region.extraction_id == table_alignment.extraction_id
            and region.table_ordinal == table_alignment.table_ordinal
        ]
        if table_regions:
            matches.append(_match_table_anchor(table_alignment, table_regions))
    for text_alignment in alignments.text_alignments:
        text_regions = [
            region
            for region in resolved_regions
            if isinstance(region, TextEvidenceRegion)
            and region.document_id == text_alignment.document_id
            and region.extraction_id == text_alignment.extraction_id
        ]
        if text_regions:
            matches.append(_match_text_anchor(text_alignment, text_regions))
    return tuple(matches)


def _match_table_anchor(
    alignment: TableAnchorAlignment,
    regions: list[TableEvidenceRegion],
) -> SourceAnchorMatch:
    intervals: dict[CellCoordinate, list[tuple[int, int, int]]] = {}
    present_context = set[str]()
    for region in regions:
        present_context.update(region.context_types)
        for cell in region.cells:
            intervals.setdefault(cell.cell, []).append(
                (cell.start, cell.end, cell.total_units)
            )
    missing_context = sorted(set(alignment.required_context) - present_context)
    matched_cells: list[CellCoordinate] = []
    for requirement in alignment.cell_requirements:
        required_coordinates = (requirement.cell, *requirement.context_cells)
        if all(
            _cell_coverage(intervals.get(cell, [])) == 1.0
            for cell in required_coordinates
        ):
            matched_cells.append(requirement.cell)
    fraction = len(matched_cells) / len(alignment.cell_requirements)
    return SourceAnchorMatch(
        anchor_id=alignment.anchor_id,
        coverage_fraction=fraction,
        fully_supported=fraction == 1.0 and not missing_context,
        matched_cells=tuple(matched_cells),
        missing_context=tuple(missing_context),
    )


def _match_text_anchor(
    alignment: TextAnchorAlignment,
    regions: list[TextEvidenceRegion],
) -> SourceAnchorMatch:
    span_coverages: list[float] = []
    weighted_covered = 0
    weighted_total = 0
    complete = True
    for span in alignment.spans:
        intervals = [
            (max(start, span.start_offset), min(end, span.end_offset))
            for region in regions
            for section_ordinal, start, end in (
                (
                    region.section_ordinal,
                    region.start_offset,
                    region.end_offset,
                ),
                *(
                    (item.section_ordinal, item.start_offset, item.end_offset)
                    for item in region.additional_spans
                ),
            )
            if section_ordinal == span.section_ordinal
            and start < span.end_offset
            and end > span.start_offset
        ]
        covered = _union_length(intervals)
        total = span.end_offset - span.start_offset
        fraction = covered / total
        span_coverages.append(fraction)
        weighted_covered += covered
        weighted_total += total
        if fraction < span.minimum_coverage:
            complete = False
    overall = weighted_covered / weighted_total
    return SourceAnchorMatch(
        anchor_id=alignment.anchor_id,
        coverage_fraction=overall,
        fully_supported=complete,
        span_coverages=tuple(span_coverages),
    )


def _cell_coverage(intervals: list[tuple[int, int, int]]) -> float:
    if not intervals:
        return 0.0
    totals = {total for _, _, total in intervals}
    if len(totals) != 1:
        raise SourceMatchingError("cell segments use incompatible source token counts")
    if any(start == 0 and end == total for start, end, total in intervals):
        return 1.0
    total = next(iter(totals))
    return _union_length([(start, end) for start, end, _ in intervals]) / total


def _union_length(intervals: list[tuple[int, int]]) -> int:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    if not ordered:
        return 0
    total = 0
    current_start, current_end = ordered[0]
    for start, end in ordered[1:]:
        if start > current_end:
            total += current_end - current_start
            current_start, current_end = start, end
        else:
            current_end = max(current_end, end)
    return total + current_end - current_start


def _table_cell(table: ExtractedTable, coordinate: CellCoordinate) -> TableCell:
    cell = next(
        (
            item
            for item in table.cells
            if (item.row, item.column) == (coordinate.row, coordinate.column)
        ),
        None,
    )
    if cell is None:
        raise SourceMatchingError(f"source table has no cell at {coordinate}")
    return cell


def _validate_region_identity(
    evidence_id: str, document_id: UUID, extraction_id: UUID
) -> None:
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("evidence_id must be non-empty")
    if not isinstance(document_id, UUID) or not isinstance(extraction_id, UUID):
        raise ValueError("source region document and extraction IDs must be UUIDs")
