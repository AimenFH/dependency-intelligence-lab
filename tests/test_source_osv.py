from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    ServiceName,
    Vulnerability,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import OSVClient

pytestmark = pytest.mark.sources


async def fetch(
    *pages: Any, status: int = 200
) -> tuple[tuple[Vulnerability, ...], list[dict[str, Any]]]:
    """Answer successive requests with the given pages, repeating the last one."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/v1/query")
        bodies.append(json.loads(request.content))
        return httpx.Response(status, json=pages[min(len(bodies), len(pages)) - 1])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = OSVClient(JsonHttpClient(client, max_attempts=1), base_url="https://fixture")
        result = await source.fetch_vulnerabilities(DependencyCoordinate("Demo_Package", "1.0"))
        return result, bodies


async def test_osv_queries_the_exact_coordinate() -> None:
    _, bodies = await fetch({})
    assert bodies == [{"package": {"name": "demo-package", "ecosystem": "PyPI"}, "version": "1.0"}]


@pytest.mark.parametrize("payload", [{}, {"vulns": []}])
async def test_osv_no_advisories_is_a_successful_empty_answer(payload: dict[str, Any]) -> None:
    advisories, _ = await fetch(payload)
    assert advisories == ()


async def test_osv_keeps_unrelated_advisories_separate_and_ordered() -> None:
    advisories, _ = await fetch(
        {
            "vulns": [
                {"id": "PYSEC-9", "summary": "second"},
                {"id": "GHSA-a", "aliases": ["CVE-1"], "summary": "first"},
            ]
        }
    )
    assert advisories == (
        Vulnerability("GHSA-a", ("CVE-1",), "first"),
        Vulnerability("PYSEC-9", (), "second"),
    )


async def test_osv_merge_keeps_aliases_and_an_available_summary() -> None:
    advisories, _ = await fetch(
        {
            "vulns": [
                {"id": "PYSEC-1", "aliases": ["CVE-1"], "summary": "only summary"},
                {"id": "GHSA-1", "aliases": ["CVE-1"]},
            ]
        }
    )
    assert advisories == (Vulnerability("GHSA-1", ("CVE-1", "PYSEC-1"), "only summary"),)


async def test_osv_follows_result_pages_before_merging() -> None:
    advisories, bodies = await fetch(
        {"vulns": [{"id": "GHSA-1", "aliases": ["CVE-1"]}], "next_page_token": "page-2"},
        {"vulns": [{"id": "PYSEC-1", "aliases": ["CVE-1"]}]},
    )
    query = {"package": {"name": "demo-package", "ecosystem": "PyPI"}, "version": "1.0"}
    assert bodies == [query, {**query, "page_token": "page-2"}]
    assert advisories == (Vulnerability("GHSA-1", ("CVE-1", "PYSEC-1"), None),)


def page(number: int, *, last: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"vulns": [{"id": f"GHSA-{number}"}]}
    return body if last else {**body, "next_page_token": f"page-{number + 1}"}


async def test_osv_accepts_exactly_the_supported_number_of_pages() -> None:
    advisories, bodies = await fetch(page(1), page(2), page(3), page(4), page(5, last=True))
    assert len(bodies) == 5
    assert [advisory.identifier for advisory in advisories] == [f"GHSA-{n}" for n in range(1, 6)]


async def test_osv_stops_asking_after_the_page_limit() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=page(len(bodies)))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = OSVClient(JsonHttpClient(client, max_attempts=1), base_url="https://fixture")
        with pytest.raises(SourceRequestError) as captured:
            await source.fetch_vulnerabilities(DependencyCoordinate("demo", "1.0"))
    assert len(bodies) == 5
    assert captured.value.failure.kind is FailureKind.INVALID_RESPONSE
    assert "GHSA" not in captured.value.failure.detail


async def test_osv_treats_an_empty_page_token_as_the_last_page() -> None:
    advisories, bodies = await fetch({"vulns": [{"id": "GHSA-1"}], "next_page_token": ""})
    assert len(bodies) == 1
    assert advisories == (Vulnerability("GHSA-1", (), None),)


@pytest.mark.parametrize(
    "payload",
    [
        {"vulns": "invalid"},
        {"vulns": [{"aliases": ["CVE-1"]}]},
        {"vulns": [{"id": "GHSA-1", "aliases": [" "]}]},
        {"vulns": [], "next_page_token": 7},
        {"vulns": [], "next_page_token": "never-ends"},
    ],
)
async def test_osv_untrustworthy_answers_are_attributed_invalid_responses(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(payload)
    failure = captured.value.failure
    assert failure.service is ServiceName.OSV
    assert failure.kind is FailureKind.INVALID_RESPONSE
    assert not failure.retryable


async def test_osv_passes_http_policy_failures_through() -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch({"message": "down"}, status=503)
    failure = captured.value.failure
    assert (failure.service, failure.kind, failure.retryable, failure.status_code) == (
        ServiceName.OSV,
        FailureKind.UNAVAILABLE,
        True,
        503,
    )
