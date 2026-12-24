"""Code checks that a claim takes its words, numbers and names from the lines it cites."""

from __future__ import annotations

import pytest

from research_platform.agents.verification import (
    content_overlap,
    failed_checks,
    normalize,
)

_SOURCE = (
    "(Reranking study, 2024) We find that retrieval-aug- mented generation with a "
    "cross-encoder reranker improves exact match by 4.5 points on NQ. "
    "Row: Method: ColBERT v2; Dataset A — mAP: 31.40; Queries: 9k"
)


@pytest.mark.parametrize(
    "text",
    [
        "A cross-encoder reranker improves exact match by 4.5 points on NQ.",
        "Retrieval-augmented generation improves exact match by 4.5 points.",
        "ColBERTv2 reached an mAP of 31.40 on Dataset A.",
        "ColBERT v2 was run with 9,000 queries on Dataset A.",
    ],
)
def test_claim_within_its_lines_passes(text: str) -> None:
    assert failed_checks(text, _SOURCE) == ()


@pytest.mark.parametrize(
    ("text", "failed"),
    [
        (
            "Dense encoders outperform sparse baselines on multilingual benchmarks.",
            "words_from_source",
        ),
        ("The reranker improves exact match by 5.4 points.", "numbers_from_source"),
        (
            "The reranker significantly improves exact match.",
            "scope_words_from_source",
        ),
        ("The best reranker improves exact match.", "scope_words_from_source"),
        ("ColBERT v2.", "is_a_statement"),
        ("The MonoT5 reranker improves exact match.", "names_from_source"),
        ("The reranker improves exact match on BEIR.", "names_from_source"),
    ],
)
def test_claim_beyond_its_lines_names_the_failed_check(text: str, failed: str) -> None:
    assert failed_checks(text, _SOURCE) == (failed,)


def test_normalize_keeps_decimal_points_and_rejoins_hyphenation() -> None:
    assert (
        normalize("Score: 0.253. Retrieval-aug- mented.")
        == "score 0.253 retrieval augmented"
    )
    assert normalize("0.253") != normalize("0.254")


def test_content_overlap_ignores_stopwords() -> None:
    assert content_overlap("The reranker is good", "a good reranker") == 1.0
    assert content_overlap("", "anything") == 0.0
