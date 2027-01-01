"""Real-browser journeys through the research UI using only local fakes."""

from __future__ import annotations

import asyncio
import re
from uuid import UUID

import pytest
from playwright.async_api import Page, Route, expect

from research_platform.agents.answering import WEAK_EVIDENCE_NOTE
from research_platform.runs.contracts import PaperSummary, SupportLabel
from research_platform.runs.repository import ToolCallRecord
from tests.browser.conftest import UIServer
from tests.browser.scripted_runs import seed_completed_run

pytestmark = [pytest.mark.browser, pytest.mark.anyio]


async def _connect(page: Page, ui_server: UIServer, key_name: str = "alice") -> None:
    await page.goto(f"{ui_server.base_url}/")
    await page.locator("#api-key").fill(ui_server.keys[key_name])
    await page.locator("#api-key").press("Enter")
    await expect(page.locator("#who")).to_contain_text("generation")


async def _papers_search(page: Page) -> None:
    await page.get_by_role("button", name="Papers").click()
    await page.locator("#q").fill("Retrieval")
    await page.get_by_role("button", name="Search").click()
    await expect(page.get_by_role("link", name="Retrieval paper A")).to_be_visible()


def _seed_completed(ui_server: UIServer) -> str:
    future = asyncio.run_coroutine_threadsafe(
        seed_completed_run(ui_server.store, "alice"), ui_server.server_loop
    )
    return str(future.result(timeout=5))


async def test_key_prompt_then_paper_and_evidence_search(
    page: Page, ui_server: UIServer
) -> None:
    await _connect(page, ui_server)
    await _papers_search(page)

    await page.get_by_role("button", name="Evidence").click()
    await page.locator("#q").fill("hybrid")
    await page.get_by_role("button", name="Search").click()
    await expect(page.get_by_text("Hybrid retrieval improves recall.")).to_be_visible()
    text_checkbox = page.locator("label").filter(has_text="Text").locator("input")
    await expect(text_checkbox).to_be_checked()
    await text_checkbox.uncheck()
    async with page.expect_request(
        lambda request: request.url.endswith("/v1/evidence/search")
    ) as request_info:
        await page.get_by_role("button", name="Search").click()
    request = await request_info.value
    request_body = request.post_data_json
    assert request_body is not None
    assert "text" not in request_body["filters"]["evidence_kinds"]


async def test_search_uses_a_generation_published_while_the_page_is_open(
    page: Page, ui_server: UIServer
) -> None:
    await _connect(page, ui_server)
    await _papers_search(page)
    newer = "99999999-9999-4999-8999-999999999999"

    async def serve_newer(route: Route) -> None:
        response = await route.fetch()
        body = {**await response.json(), "snapshot_id": newer, "generation": 7}
        await route.fulfill(response=response, json=body)

    async def search_newer(route: Route) -> None:
        await route.fulfill(json={"hits": []})

    await page.route("**/v1/serving", serve_newer)
    await page.route("**/v1/search", search_newer)
    async with page.expect_request(
        lambda request: request.url.endswith("/v1/search")
    ) as request_info:
        await page.get_by_role("button", name="Search").click()
    request_body = (await request_info.value).post_data_json
    assert request_body is not None
    assert request_body["snapshot_id"] == newer
    await expect(page.locator("#who")).to_contain_text("generation 7")


async def test_paper_page_from_a_hit(page: Page, ui_server: UIServer) -> None:
    await _connect(page, ui_server)
    await _papers_search(page)
    await page.get_by_role("link", name="Retrieval paper A").click()
    await expect(page).to_have_url(re.compile(r"#/papers/W[0-9]+$"))
    await expect(
        page.get_by_role("heading", name="Retrieval paper A", level=1)
    ).to_be_visible()
    await expect(page.get_by_role("heading", name="References")).to_be_visible()
    await expect(
        page.get_by_role("heading", name="Cited by, in this collection")
    ).to_be_visible()


async def test_start_run_and_watch_it_complete(page: Page, ui_server: UIServer) -> None:
    ui_server.executor.step_seconds = 1.1
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/new")
    await page.locator("#run-question").fill("zq7731 browser journey question")
    await page.locator("#start-run").click()
    await expect(page).to_have_url(re.compile(r"#/runs/[0-9a-f-]{36}$"), timeout=5000)
    await expect(
        page.get_by_text(re.compile(r"running", re.IGNORECASE))
    ).to_be_visible()
    await expect(page.get_by_text("Called search_papers")).to_be_visible(timeout=5000)
    await expect(
        page.get_by_role("heading", name="Claims and their sources")
    ).to_be_visible(timeout=12000)
    await expect(page.locator("blockquote")).to_contain_text("zq7731")
    answer_call = (
        page.locator("li.model").filter(has_text="Wrote the answer").locator("details")
    )
    await answer_call.get_by_text("Prompt, thinking and output").click()
    await expect(
        answer_call.get_by_text(re.compile("^system$", re.IGNORECASE))
    ).to_be_visible()


async def test_verification_removed_section(page: Page, ui_server: UIServer) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")
    section = page.get_by_role("heading", name="What verification removed")
    await expect(section).to_be_visible()
    await expect(page.get_by_text("zq7731 unsupported drafted claim.")).to_be_visible()
    await expect(
        page.get_by_text("Picked the lines that answer the question from 2 passages")
    ).to_be_visible()
    await expect(page.get_by_text("It failed its checks:")).to_be_visible()


async def test_a_weak_answer_shows_its_warning_before_the_claims(
    page: Page, ui_server: UIServer
) -> None:
    related = PaperSummary(paper_id="W950", title="Related 1", publication_year=2024)
    run_id = asyncio.run_coroutine_threadsafe(
        seed_completed_run(
            ui_server.store, "alice", note=WEAK_EVIDENCE_NOTE, related=(related,)
        ),
        ui_server.server_loop,
    ).result(timeout=5)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")

    await expect(page.locator(".notice")).to_have_text(WEAK_EVIDENCE_NOTE)
    await expect(page.locator("p.answer")).not_to_contain_text(WEAK_EVIDENCE_NOTE)
    section = page.locator("section").filter(
        has=page.get_by_role("heading", name="Possibly related papers")
    )
    await expect(section.last).to_contain_text("Related 1")


async def test_later_claims_start_folded_and_doubtful_ones_are_marked(
    page: Page, ui_server: UIServer
) -> None:
    texts = tuple(f"zq7731 finding number {n}." for n in range(1, 6))
    run_id = asyncio.run_coroutine_threadsafe(
        seed_completed_run(
            ui_server.store,
            "alice",
            note=WEAK_EVIDENCE_NOTE,
            texts=texts,
            support=SupportLabel.PARTIAL,
            cited=("E2", "E1"),
        ),
        ui_server.server_loop,
    ).result(timeout=5)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")

    first, later = page.locator("p.answer").first, page.locator(".more-points .answer")
    await expect(first).to_contain_text(texts[2])
    await expect(first).not_to_contain_text(texts[3])
    await expect(later).not_to_be_visible()
    await page.get_by_text("2 more points").click()
    await expect(later).to_contain_text(texts[3])
    await expect(later).to_contain_text(texts[4])
    await expect(page.locator(".claim")).to_have_count(5)
    await expect(page.get_by_text("Joins or rewords its lines.")).to_have_count(5)


async def test_papers_found_online_show_what_became_of_them(
    page: Page, ui_server: UIServer
) -> None:
    run_id = _seed_completed(ui_server)
    found = [
        {"paper_id": f"W90{n}", "title": f"Online {n}", "publication_year": 2024}
        for n in range(1, 5)
    ]
    steps: list[tuple[str, dict[str, object]]] = [
        ("discover_papers", {"papers": found}),
        ("choose_papers", {"chosen_paper_ids": ["W901", "W902"]}),
        (
            "ingestion_wait",
            {
                "outcomes": [
                    {"paper_id": "W901", "reason": "ingested"},
                    {"paper_id": "W902", "reason": "no_permitted_source"},
                ]
            },
        ),
    ]
    for ordinal, (tool, summary) in enumerate(steps, 50):
        record = ToolCallRecord(
            ordinal=ordinal,
            tool_name=tool,
            arguments={},
            status="succeeded",
            result_summary=summary,
            duration_ms=1.0,
        )
        asyncio.run_coroutine_threadsafe(
            ui_server.store.append_tool_call(UUID(run_id), record),
            ui_server.server_loop,
        ).result(timeout=5)

    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")
    section = (
        page.locator("section")
        .filter(has=page.get_by_role("heading", name="Papers found online"))
        .last
    )
    await expect(section).to_contain_text("The search found 4 papers.")
    await expect(section.locator("li")).to_have_count(2)
    await expect(section.locator("li").nth(0)).to_contain_text("added to the library")
    await expect(section.locator("li").nth(1)).to_contain_text("its licence")
    await expect(section.get_by_role("link", name="Online 2 · 2024")).to_have_attribute(
        "href", "https://openalex.org/W902"
    )


async def test_model_text_not_recorded_message(page: Page, ui_server: UIServer) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")
    call = (
        page.locator("li.model")
        .filter(has_text="Judged whether the evidence was enough")
        .locator("details")
    )
    await call.get_by_text("Prompt, thinking and output").click()
    await expect(call.get_by_text("Model text was not recorded")).to_be_visible()


async def test_cancel_a_running_run(page: Page, ui_server: UIServer) -> None:
    ui_server.executor.step_seconds = 5.0
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/new")
    await page.locator("#run-question").fill("zq7731 cancellation journey")
    await page.locator("#start-run").click()
    await expect(page).to_have_url(re.compile(r"#/runs/([0-9a-f-]{36})$"), timeout=5000)
    run_id = page.url.rsplit("/", 1)[1]
    await page.get_by_role("button", name="Cancel run").click()
    await page.get_by_role("button", name="Cancel run").last.click()
    await expect(page.get_by_text("cancelled", exact=True)).to_be_visible(timeout=5000)
    response = await page.request.get(
        f"{ui_server.base_url}/v1/research/{run_id}",
        headers={"Authorization": f"Bearer {ui_server.keys['alice']}"},
    )
    assert response.status == 200
    body = await response.json()
    assert body["failure_category"] == "cancelled_by_principal"


async def test_run_form_disabled_without_model(page: Page, ui_server: UIServer) -> None:
    ui_server.set_model_available(False)
    try:
        await _connect(page, ui_server)
        await page.goto(f"{ui_server.base_url}/#/new")
        await expect(page.locator("#start-run")).to_be_disabled()
        await expect(
            page.get_by_text("Research runs need the local model")
        ).to_be_visible()
    finally:
        ui_server.set_model_available(True)


async def test_read_only_key_cannot_start_runs(page: Page, ui_server: UIServer) -> None:
    await _connect(page, ui_server, "reader")
    await page.goto(f"{ui_server.base_url}/#/new")
    await expect(page.locator("#start-run")).to_be_disabled()
    await expect(page.get_by_text("cannot start them")).to_be_visible()


async def test_runs_list_links_to_runs(page: Page, ui_server: UIServer) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs")
    await page.locator(f'a[href="#/runs/{run_id}"]').click()
    await expect(page).to_have_url(f"{ui_server.base_url}/#/runs/{run_id}")
    await expect(
        page.get_by_role("heading", name="zq7731 seeded research question", level=1)
    ).to_be_visible()


async def test_old_run_links_still_work(page: Page, ui_server: UIServer) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#run={run_id}")
    await expect(page).to_have_url(f"{ui_server.base_url}/#/runs/{run_id}")
    await expect(
        page.get_by_role("heading", name="zq7731 seeded research question")
    ).to_be_visible()


async def test_phone_width_has_no_sideways_scroll(
    page: Page, ui_server: UIServer
) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.set_viewport_size({"width": 400, "height": 800})
    await page.goto(f"{ui_server.base_url}/#/search")
    await expect(
        page.get_by_role("heading", name="Search the collection")
    ).to_be_visible()
    assert await page.evaluate("document.scrollingElement.scrollWidth") <= 400
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")
    await expect(
        page.get_by_role("heading", name="zq7731 seeded research question")
    ).to_be_visible()
    assert await page.evaluate("document.scrollingElement.scrollWidth") <= 400


async def test_no_console_errors(
    page: Page, ui_server: UIServer, console_errors: list[str]
) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await _papers_search(page)
    await page.get_by_role("link", name="Retrieval paper A").click()
    await expect(page.get_by_role("heading", name="References")).to_be_visible()
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")
    await expect(
        page.get_by_role("heading", name="Claims and their sources")
    ).to_be_visible()
    assert console_errors == []


async def test_activity_page_shows_the_machine_and_recent_runs(
    page: Page, ui_server: UIServer, console_errors: list[str]
) -> None:
    _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.get_by_role("link", name="Activity", exact=True).click()

    await expect(page.get_by_text("Database: working")).to_be_visible()
    await expect(page.get_by_text("Quick, typical time")).to_be_visible()
    row = page.get_by_role("row", name="Read one passage")
    await expect(row).to_be_visible()
    await expect(
        page.get_by_role("heading", name="Slowest finished runs")
    ).to_be_visible()

    await page.get_by_role("button", name="24 hours").click()
    await expect(page.get_by_role("button", name="24 hours")).to_have_attribute(
        "aria-pressed", "true"
    )
    await expect(row).to_be_visible()
    assert console_errors == []


async def test_run_page_shows_where_the_time_went(
    page: Page, ui_server: UIServer
) -> None:
    run_id = _seed_completed(ui_server)
    await _connect(page, ui_server)
    await page.goto(f"{ui_server.base_url}/#/runs/{run_id}")

    await expect(
        page.get_by_role("heading", name="Where the time went")
    ).to_be_visible()
    # The two passages read in a row share one line.
    await expect(page.get_by_role("row", name="Read one passage × 2")).to_be_visible()
