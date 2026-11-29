"""deps.dev supply-chain adapter — student implementation seam."""

from __future__ import annotations

import asyncio

from dependency_intelligence.domain import (
    DependencyCoordinate,
    ServiceName,
    SupplyChainInformation,
)
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import (
    DepsMetadata,
    DepsGraph,
    parse_response,
)


class DepsDevClient:
    service_name = ServiceName.DEPS_DEV

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://api.deps.dev") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_supply_chain(self, coordinate: DependencyCoordinate) -> SupplyChainInformation:
        """Implement SPEC 4.3 and AC-02/03 with concurrent endpoint calls."""
        metadata_url = f"{self._base_url}/v3/systems/PYPI/packages/{coordinate.name}/versions/{coordinate.version}"
        graph_url = f"{metadata_url}:dependencies"

        tasks = [
            self._http.request_json(self.service_name, "GET", metadata_url),
            self._http.request_json(self.service_name, "GET", graph_url),
        ]

        metadata_data, graph_data = await asyncio.gather(*tasks)

        metadata = parse_response(DepsMetadata, metadata_data, self.service_name)
        graph = parse_response(DepsGraph, graph_data, self.service_name)

        direct_dependency_count = sum(1 for node in graph.nodes if node.relation == "DIRECT")

        return SupplyChainInformation(
            licenses=tuple(metadata.licenses),
            direct_dependency_count=direct_dependency_count,
            published_at=metadata.published_at,
        )
