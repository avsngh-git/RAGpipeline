"""Which copy of a paper may be stored, and which exact arXiv version it is."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from research_platform.ingestion.acquisition import AcquisitionError
from research_platform.ingestion.permitted_route import (
    PermittedRoute,
    permitted_route,
    pin_version,
)

ARXIV = "https://arxiv.org/pdf/2405.04304"


def _route(
    *locations: dict[str, object], best: str | None = None, pdf: bool = True
) -> PermittedRoute | None:
    return permitted_route(
        "W1",
        {
            "has_content": {"pdf": pdf},
            "best_oa_location": {"license": best, "version": "publishedVersion"},
            "locations": list(locations),
        },
    )


def _pin(route: PermittedRoute, response: httpx.Response) -> PermittedRoute:
    async def no_wait(_seconds: float) -> None:
        return None

    async def run() -> PermittedRoute:
        transport = httpx.MockTransport(lambda _request: response)
        async with httpx.AsyncClient(transport=transport) as http:
            return await pin_version(route, http, sleep=no_wait)

    return asyncio.run(run())


def test_the_openalex_copy_is_used_when_the_best_copy_is_open() -> None:
    route = _route({"license": "cc-by", "pdf_url": ARXIV}, best="cc-by")

    assert route is not None and route.openalex_content


def test_a_copy_without_a_stated_version_is_refused() -> None:
    metadata = {"has_content": {"pdf": True}, "best_oa_location": {"license": "cc-by"}}

    assert permitted_route("W1", metadata) is None


def test_an_open_arxiv_copy_is_used_when_the_best_copy_has_no_licence() -> None:
    route = _route(
        {"license": None, "pdf_url": "https://example.org/a.pdf"},
        {
            "license": "https://openalex.org/licenses/cc-by",
            "pdf_url": ARXIV,
            "version": "submittedVersion",
        },
    )

    assert route is not None
    assert not route.openalex_content
    assert (route.source_name, route.source_url) == ("arxiv", ARXIV)


@pytest.mark.parametrize(
    "location",
    [
        {"license": None, "pdf_url": ARXIV},
        {"license": "cc-by-nc", "pdf_url": ARXIV},
        {"license": "cc-by", "pdf_url": None},
        {"license": "cc-by", "pdf_url": "https://example.org/paper.pdf"},
        {"license": "cc-by", "pdf_url": "http://arxiv.org/pdf/2405.04304"},
        {"license": "cc-by", "pdf_url": ARXIV + "?download=1"},
        {"license": "cc-by", "pdf_url": "https://arxiv.org/abs/2405.04304"},
    ],
)
def test_other_copies_are_refused(location: dict[str, object]) -> None:
    assert _route(location) is None


def test_the_arxiv_version_is_added_before_the_download() -> None:
    route = _route({"license": "cc-by", "pdf_url": ARXIV})
    assert route is not None
    feed = "<entry><id>http://arxiv.org/abs/2405.04304v3</id></entry>"

    pinned = _pin(route, httpx.Response(200, text=feed))

    assert pinned.source_url == ARXIV + "v3"
    assert pinned.version == "2405.04304v3"
    # A pinned route needs no request.
    assert _pin(pinned, httpx.Response(500)) == pinned


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503),
        httpx.Response(200, text="<feed></feed>"),
        httpx.Response(200, text="<id>http://arxiv.org/abs/2405.99999v1</id>"),
    ],
)
def test_an_unknown_version_stops_the_download(response: httpx.Response) -> None:
    route = _route({"license": "cc-by", "pdf_url": ARXIV})
    assert route is not None

    with pytest.raises(AcquisitionError):
        _pin(route, response)
