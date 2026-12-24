"""Scientific sparse BM25 weights reproduce BM25S Lucene scores (P35-11)."""

from __future__ import annotations

from collections import Counter

import pytest

from research_platform.search.lexical import BM25_B, BM25_K1
from research_platform.search.lexical_analyzer import tokenize_scientific_english
from research_platform.search.sparse_lexical import (
    average_length,
    document_term_weights,
    lexical_terms,
    lucene_idf,
    query_term_weights,
    to_sparse_vector,
)

CORPUS = (
    "Reranking with a cross-encoder improves nDCG@10 by 0.5% over BM25.",
    "GPT-3.5 and GPT-4 were evaluated with retrieval-augmented generation.",
    "Dense retrieval recall@100 exceeds 90% on Natural Questions.",
    "",
    "Table 2: accuracy ±0.3 for k=60 reciprocal rank fusion.",
    "BM25 BM25 BM25 remains a strong lexical baseline.",
    "Hybrid search fuses BM25 and dense scores with RRF.",
    "The ColBERT-v2 late-interaction model uses 128-dim vectors.",
    "Latency p95 ≤ 2,000 ms for the reranked profile.",
    "We report nDCG@10, MRR@10 and Recall@20 on the held-out set.",
    "Cross-encoder rerankers such as MiniLM-L6 are smaller.",
    "Retrieval-augmented generation reduces hallucination in QA.",
)
# Row to score, computed with BM25S 0.3.11 (Lucene variant) before that library was
# removed; every other row scores zero.
BM25S_SCORES: dict[str, dict[int, float]] = {
    "BM25 reranking": {0: 1.16695, 5: 0.94289, 6: 0.57679},
    "nDCG@10 improvement": {0: 1.54941, 2: 0.53018, 9: 2.06973},
    "GPT-3.5 retrieval-augmented generation": {
        0: 0.55417,
        1: 5.18934,
        2: 0.53018,
        4: 0.57345,
        11: 2.87732,
    },
    "k=60 fusion": {4: 3.0045},
    "dense retrieval recall": {
        1: 0.45641,
        2: 1.86243,
        6: 0.72469,
        9: 0.51926,
        11: 0.6033,
    },
    "cross-encoder MiniLM-L6": {0: 1.66251, 10: 4.61593},
    "BM25 BM25 baseline": {0: 0.88214, 5: 2.87864, 6: 1.15357},
    "p95 latency ≤ 2,000 ms": {4: 0.57345, 8: 5.90124},
    "unknownterm only": {},
    "held-out Recall@20": {0: 0.44107, 2: 1.1963, 9: 4.00056},
}


def test_document_weights_match_bm25s_formula() -> None:
    weights = document_term_weights(["a", "a", "b"], k1=1.5, b=0.75, average_length=2.0)
    norm = 1.5 * (0.25 + 0.75 * 3 / 2.0)
    assert weights == pytest.approx({"a": 2 / (norm + 2), "b": 1 / (norm + 1)})
    with pytest.raises(ValueError):
        document_term_weights(["a"], k1=1.5, b=0.75, average_length=0)


def test_query_weights_count_repeated_tokens() -> None:
    assert query_term_weights(["bm25", "bm25", "x"]) == {"bm25": 2.0, "x": 1.0}


def test_unknown_terms_are_dropped_and_indices_sorted() -> None:
    vector = to_sparse_vector({"b": 0.2, "a": 0.1, "zz": 0.9}, {"a": 7, "b": 3})
    assert vector.indices == (3, 7)
    assert vector.values == (0.2, 0.1)
    assert to_sparse_vector({}, {}).indices == ()


def test_empty_document_gives_empty_vector_and_counts_in_average() -> None:
    assert (
        to_sparse_vector(
            document_term_weights([], k1=BM25_K1, b=BM25_B, average_length=2.0),
            {"a": 1},
        ).indices
        == ()
    )
    assert average_length([["a", "b"], [], ["c"]]) == 1.0
    assert lexical_terms(["b", "a", "b"]) == ("a", "b")


def test_scores_equal_recorded_bm25s_scores() -> None:
    tokenized = [list(tokenize_scientific_english(text)) for text in CORPUS]
    average = average_length(tokenized)
    n = len(tokenized)
    df = Counter(token for tokens in tokenized for token in set(tokens))
    documents = [
        document_term_weights(tokens, k1=BM25_K1, b=BM25_B, average_length=average)
        for tokens in tokenized
    ]
    for query, expected in BM25S_SCORES.items():
        weights = query_term_weights(tokenize_scientific_english(query))
        for row, document in enumerate(documents):
            score = sum(
                lucene_idf(df[term], n) * value * weights[term]
                for term, value in document.items()
                if term in weights
            )
            assert score == pytest.approx(expected.get(row, 0.0), abs=2e-5)
