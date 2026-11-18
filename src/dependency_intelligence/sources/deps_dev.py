"""deps.dev supply-chain adapter."""

from __future__ import annotations

import asyncio
from datetime import datetime
from urllib.parse import quote

from packaging.version import Version

from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    ServiceName,
    SupplyChainInformation,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import (
    DepsGraph,
    DepsMetadata,
    VersionKey,
    parse_response,
)


class DepsDevClient:
    service_name = ServiceName.DEPS_DEV

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://api.deps.dev") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_supply_chain(self, coordinate: DependencyCoordinate) -> SupplyChainInformation:
        """Fetch version metadata and the dependency graph concurrently and combine them."""
        version_url = (
            f"{self._base_url}/v3/systems/PYPI/packages/{quote(coordinate.name, safe='')}"
            f"/versions/{quote(coordinate.version, safe='')}"
        )
        try:
            # The group cancels and awaits the sibling request when one of them fails.
            async with asyncio.TaskGroup() as group:
                metadata_task = group.create_task(self._fetch_metadata(version_url, coordinate))
                graph_task = group.create_task(self._fetch_graph(version_url, coordinate))
        except ExceptionGroup:
            # Surface one plain error; when both requests failed, report the metadata one.
            for task in (metadata_task, graph_task):
                error = None if task.cancelled() else task.exception()
                if error is not None:
                    raise error from None
            raise
        metadata = metadata_task.result()
        graph = graph_task.result()
        return SupplyChainInformation(
            licenses=tuple(metadata.licenses),
            direct_dependency_count=sum(1 for node in graph.nodes if node.relation == "DIRECT"),
            published_at=metadata.published_at,
        )

    async def _fetch_metadata(self, url: str, coordinate: DependencyCoordinate) -> DepsMetadata:
        data = await self._http.request_json(self.service_name, "GET", url)
        metadata = parse_response(DepsMetadata, data, self.service_name)
        self._require_coordinate(metadata.version_key, coordinate)
        if metadata.published_at is not None:
            try:
                datetime.fromisoformat(metadata.published_at)
            except ValueError:
                raise SourceRequestError(
                    self.service_name,
                    FailureKind.INVALID_RESPONSE,
                    "response carried an unreadable publication timestamp",
                    retryable=False,
                ) from None
        return metadata

    async def _fetch_graph(self, url: str, coordinate: DependencyCoordinate) -> DepsGraph:
        data = await self._http.request_json(self.service_name, "GET", f"{url}:dependencies")
        graph = parse_response(DepsGraph, data, self.service_name)
        self._require_coordinate(graph.nodes[0].version_key, coordinate)
        return graph

    def _require_coordinate(self, key: VersionKey, expected: DependencyCoordinate) -> None:
        """Reject an answer that describes a different package version than requested."""
        try:
            reported = key.coordinate()
            matches = reported.name == expected.name and Version(reported.version) == Version(
                expected.version
            )
        except ValueError:
            matches = False
        if not matches:
            raise SourceRequestError(
                self.service_name,
                FailureKind.INVALID_RESPONSE,
                "response described a different package version than requested",
                retryable=False,
            )
