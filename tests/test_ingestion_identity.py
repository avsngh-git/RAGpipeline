"""Tests for stable identifiers and selected document-version preference."""

import pytest

from research_platform.ingestion.identity import (
    ExternalIdentifier,
)


def test_openalex_ids_normalize_from_url() -> None:
    identifier = ExternalIdentifier("openalex", "https://openalex.org/W123")

    assert identifier.normalized_value == "W123"


@pytest.mark.parametrize(
    "value",
    ["https://doi.org/10.1234/Example", "doi:10.1234/EXAMPLE"],
)
def test_dois_normalize_to_lowercase_identifier(value: str) -> None:
    identifier = ExternalIdentifier("doi", value)

    assert identifier.normalized_value == "10.1234/example"


def test_arxiv_versions_share_a_logical_paper_identifier() -> None:
    first = ExternalIdentifier("arxiv", "https://arxiv.org/abs/2401.12345v1")
    second = ExternalIdentifier("arxiv", "2401.12345v4")

    assert first.normalized_value == second.normalized_value == "2401.12345"


def test_pmid_url_normalizes_to_digits() -> None:
    identifier = ExternalIdentifier("pmid", "https://pubmed.ncbi.nlm.nih.gov/123456/")

    assert identifier.normalized_value == "123456"


@pytest.mark.parametrize(
    ("namespace", "value"),
    [
        ("openalex", "not-a-work-id"),
        ("doi", "not-a-doi"),
        ("arxiv", "not-an-arxiv-id"),
        ("pmid", "pmid-123"),
    ],
)
def test_invalid_external_identifiers_fail_clearly(namespace: str, value: str) -> None:
    with pytest.raises(ValueError):
        ExternalIdentifier(namespace, value)  # type: ignore[arg-type]


def test_identifier_urls_normalize_case_and_file_suffixes() -> None:
    doi = ExternalIdentifier("doi", "HTTPS://DOI.ORG/10.1234/Example")
    arxiv = ExternalIdentifier("arxiv", "http://arxiv.org/pdf/2401.12345v3.pdf")
    pmid = ExternalIdentifier("pmid", "http://pubmed.ncbi.nlm.nih.gov/123456/")

    assert doi.normalized_value == "10.1234/example"
    assert arxiv.normalized_value == "2401.12345"
    assert pmid.normalized_value == "123456"
