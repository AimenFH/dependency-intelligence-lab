from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
import pytest

from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    ServiceName,
    SupplyChainInformation,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import DepsDevClient

pytestmark = pytest.mark.sources

COORDINATE = DependencyCoordinate("demo", "1.0")


def key(name: str = "demo", version: str = "1.0") -> dict[str, str]:
    return {"system": "PYPI", "name": name, "version": version}


def node(relation: str, name: str = "demo", **extra: Any) -> dict[str, Any]:
    return {"versionKey": key(name), "relation": relation, **extra}


METADATA: dict[str, Any] = {
    "versionKey": key(),
    "licenses": ["MIT", "Apache-2.0"],
    "publishedAt": "2024-01-01T00:00:00Z",
}
GRAPH: dict[str, Any] = {
    "nodes": [node("SELF"), node("DIRECT", "a"), node("DIRECT", "b"), node("INDIRECT", "c")]
}


async def fetch(
    metadata: Any = METADATA,
    graph: Any = GRAPH,
    *,
    metadata_status: int = 200,
    graph_status: int = 200,
    coordinate: DependencyCoordinate = COORDINATE,
) -> tuple[SupplyChainInformation, list[str]]:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.raw_path.decode())
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(graph_status, json=graph)
        return httpx.Response(metadata_status, json=metadata)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = DepsDevClient(JsonHttpClient(client, max_attempts=1), base_url="https://fixture")
        return await source.fetch_supply_chain(coordinate), paths


async def test_deps_dev_combines_metadata_and_direct_dependency_count() -> None:
    result, paths = await fetch()
    assert result == SupplyChainInformation(("MIT", "Apache-2.0"), 2, "2024-01-01T00:00:00Z")
    assert sorted(paths) == [
        "/v3/systems/PYPI/packages/demo/versions/1.0",
        "/v3/systems/PYPI/packages/demo/versions/1.0:dependencies",
    ]


async def test_deps_dev_percent_encodes_versions_in_the_path() -> None:
    coordinate = DependencyCoordinate("demo", "1!2.0+local")
    metadata = {"versionKey": key(version="1!2.0+local")}
    graph = {"nodes": [{"versionKey": key(version="1!2.0+local"), "relation": "SELF"}]}
    _, paths = await fetch(metadata, graph, coordinate=coordinate)
    assert sorted(paths)[0] == "/v3/systems/PYPI/packages/demo/versions/1%212.0%2Blocal"


async def test_deps_dev_missing_repeated_fields_are_valid_empty_answers() -> None:
    result, _ = await fetch({"versionKey": key()}, {"nodes": [node("SELF")]})
    assert result == SupplyChainInformation((), 0, None)


async def test_deps_dev_accepts_an_equivalent_spelling_of_the_same_coordinate() -> None:
    metadata = {"versionKey": key("Demo", "1.0.0")}
    graph = {"nodes": [{"versionKey": key("DEMO", "1.0.0"), "relation": "SELF"}]}
    result, _ = await fetch(metadata, graph)
    assert result.direct_dependency_count == 0


@pytest.mark.parametrize(
    ("metadata", "graph"),
    [
        ({"licenses": "invalid"}, GRAPH),
        ({"licenses": ["MIT"]}, GRAPH),  # required versionKey is missing
        ({"versionKey": key("other")}, GRAPH),
        ({"versionKey": key(version="9.9")}, GRAPH),
        (METADATA, {}),
        (METADATA, {"nodes": []}),
        (METADATA, {"nodes": [node("DIRECT", "a")]}),
        (METADATA, {"nodes": [node("SELF"), node("SELF", "again")]}),
        (METADATA, {"nodes": [node("SELF")], "error": "graph was truncated"}),
        (METADATA, {"nodes": [node("SELF"), node("DIRECT", "a", errors=["unresolved"])]}),
        (METADATA, {"nodes": [node("SELF", "other")]}),
        ({**METADATA, "publishedAt": "yesterday"}, GRAPH),
        ({**METADATA, "publishedAt": ""}, GRAPH),
    ],
)
async def test_deps_dev_untrustworthy_answers_are_attributed_invalid_responses(
    metadata: Any, graph: Any
) -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(metadata, graph)
    failure = captured.value.failure
    assert failure.service is ServiceName.DEPS_DEV
    assert failure.kind is FailureKind.INVALID_RESPONSE
    assert not failure.retryable


async def test_deps_dev_reports_the_metadata_failure_when_both_requests_fail() -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(metadata_status=404, graph_status=503)
    assert captured.value.failure.kind is FailureKind.NOT_FOUND
    assert captured.value.failure.service is ServiceName.DEPS_DEV


class OneFailsOneWaits:
    """The metadata request fails while the graph request is still in flight."""

    def __init__(self) -> None:
        self.graph_started = asyncio.Event()
        self.graph_cancelled = False

    async def request_json(
        self,
        service: ServiceName,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if url.endswith(":dependencies"):
            self.graph_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.graph_cancelled = True
                raise
        await self.graph_started.wait()
        raise SourceRequestError(service, FailureKind.TIMEOUT, "request timed out", retryable=True)


async def test_deps_dev_failure_cancels_the_sibling_request_and_raises_one_error() -> None:
    fake = OneFailsOneWaits()
    source = DepsDevClient(cast(JsonHttpClient, fake), base_url="https://fixture")
    with pytest.raises(SourceRequestError) as captured:
        await asyncio.wait_for(source.fetch_supply_chain(COORDINATE), timeout=1)
    assert captured.value.failure.kind is FailureKind.TIMEOUT
    assert fake.graph_cancelled
