"""Which open copy of a paper may be stored, decided from its OpenAlex record.

Discovery uses this to offer the model only papers that can be imported, and ingestion
uses it to download the copy, so both follow the same rule (ADR-0007, ADR-0035).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Final, Literal
from urllib.parse import urlsplit

import httpx

from research_platform.ingestion.acquisition import (
    AcquisitionError,
    OpenAlexContentAvailability,
)

LICENSE_TERMS: Final = {
    "cc-by": "https://creativecommons.org/licenses/by/4.0/",
    "public-domain": "https://creativecommons.org/publicdomain/zero/1.0/",
}
_DIRECT_SOURCE_NAMES: Final = {
    "link.springer.com": "springer-nature",
    "arxiv.org": "arxiv",
    "eprints.gla.ac.uk": "university-of-glasgow-eprints",
}
_ARXIV_PDF: Final = re.compile(
    r"https://arxiv\.org/pdf/"
    r"(?P<paper>\d{4}\.\d{4,5}|[A-Za-z.-]+/\d{7})(?P<version>v\d+)?"
)
_ARXIV_API: Final = "https://export.arxiv.org/api/query"
# https://info.arxiv.org/help/api/tou.html allows one request every three seconds.
_ARXIV_INTERVAL_SECONDS: Final = 3.0
# A copy whose version OpenAlex does not state is not imported.
_UNKNOWN: Final = "unknown"


@dataclass(frozen=True)
class PermittedRoute:
    """One copy that may be stored, with the evidence for that."""

    source_name: str
    source_url: str
    version: str
    license_id: str
    terms_url: str
    version_kind: Literal["published", "preprint", "other", "unknown"]
    permission_basis: str
    openalex_content: bool


def permitted_route(
    openalex_id: str, metadata: Mapping[str, object]
) -> PermittedRoute | None:
    """Return the copy to import, or ``None`` when no copy may be stored.

    An arXiv route may lack its version; ``pin_version`` adds it before the download.
    """
    try:
        availability = OpenAlexContentAvailability.from_work_metadata(
            openalex_id, metadata
        )
    except ValueError:
        return None
    best_location = metadata.get("best_oa_location")
    license_id = availability.license_id
    version = (
        _location_version(best_location)
        if isinstance(best_location, Mapping)
        else _UNKNOWN
    )
    if (
        isinstance(best_location, Mapping)
        and license_id in LICENSE_TERMS
        and availability.pdf_available
        and version != _UNKNOWN
    ):
        return PermittedRoute(
            "openalex-content-api",
            f"https://content.openalex.org/works/{openalex_id}.pdf",
            version,
            license_id,
            LICENSE_TERMS[license_id],
            _version_kind(version, best_location),
            (
                f"OpenAlex best_oa_location records {version} under {license_id}; "
                "the OpenAlex content API cache supplies this exact work PDF."
            ),
            True,
        )

    # OpenAlex does not say which copy its cache holds, so a licence on another copy
    # permits only a download from that copy's own host.
    locations = metadata.get("locations")
    for location in locations if isinstance(locations, list) else ():
        if not isinstance(location, Mapping):
            continue
        route = _direct_route(location)
        if route is not None:
            return route
    return None


async def pin_version(
    route: PermittedRoute,
    http: httpx.AsyncClient,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> PermittedRoute:
    """Give an arXiv route its exact version, so the stored file can be identified."""
    match = _ARXIV_PDF.fullmatch(route.source_url)
    if match is None or match["version"] is not None:
        return route
    paper = match["paper"]
    response = await http.get(
        _ARXIV_API, params={"id_list": paper, "max_results": "1"}, timeout=30.0
    )
    # The download that follows also goes to arXiv.
    await sleep(_ARXIV_INTERVAL_SECONDS)
    if response.status_code != 200:
        raise AcquisitionError(f"arXiv returned HTTP {response.status_code}")
    found = re.search(
        rf"<id>https?://arxiv\.org/abs/{re.escape(paper)}(v\d+)</id>", response.text
    )
    if found is None:
        raise AcquisitionError("arXiv did not name a version of the paper")
    return replace(
        route,
        source_url=f"{route.source_url}{found[1]}",
        version=f"{route.version}{found[1]}",
    )


def _direct_route(location: Mapping[str, object]) -> PermittedRoute | None:
    license_id = location.get("license")
    pdf_url = location.get("pdf_url")
    if not isinstance(license_id, str) or not isinstance(pdf_url, str):
        return None
    license_id = license_id.removeprefix("https://openalex.org/licenses/")
    host = _supported_host(pdf_url)
    if license_id not in LICENSE_TERMS or host is None:
        return None
    version = (
        pdf_url.rsplit("/", 1)[-1]
        if host == "arxiv.org"
        else _location_version(location)
    )
    return PermittedRoute(
        _DIRECT_SOURCE_NAMES[host],
        pdf_url,
        version,
        license_id,
        LICENSE_TERMS[license_id],
        _version_kind(version, location),
        (
            f"OpenAlex records the exact supported PDF location as {license_id}; "
            "the download adapter enforces the fixed host and file-path allowlist."
        ),
        False,
    )


def _location_version(location: Mapping[str, object]) -> str:
    version = location.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return "publishedVersion" if location.get("is_published") is True else _UNKNOWN


def _version_kind(
    version: str, location: Mapping[str, object]
) -> Literal["published", "preprint", "other", "unknown"]:
    normalized = version.lower()
    if location.get("is_published") is True or normalized == "publishedversion":
        return "published"
    if normalized in {"submittedversion", "preprint"}:
        return "preprint"
    if normalized == "acceptedversion":
        return "other"
    return "unknown"


def _supported_host(url: str) -> str | None:
    """The allowed host that serves this PDF URL directly, or ``None``."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or host not in _DIRECT_SOURCE_NAMES
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return None
    if host == "arxiv.org":
        supported = _ARXIV_PDF.fullmatch(url) is not None
    elif host == "link.springer.com":
        supported = parsed.path.startswith("/content/pdf/") and parsed.path.endswith(
            ".pdf"
        )
    else:
        supported = re.fullmatch(r"/\d+/\d+/\d+\.pdf", parsed.path) is not None
    return host if supported else None
