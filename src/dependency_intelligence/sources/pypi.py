"""PyPI package-metadata adapter — student implementation seam."""

from __future__ import annotations

from dependency_intelligence.domain import DependencyCoordinate, PackageMetadata, ServiceName
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import parse_response, PyPIResponse


class PyPIClient:
    service_name = ServiceName.PYPI

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://pypi.org") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        """Implement SPEC 4.1 and AC-02 without weakening source validation."""
        url = f"{self._base_url}/pypi/{coordinate.name}/json"
        response_data = await self._http.request_json(self.service_name, "GET", url)
        parsed_response = parse_response(PyPIResponse, response_data, self.service_name)
        info = parsed_response.info
        return PackageMetadata(
            latest_version=info.version,
            requires_python=info.requires_python,
        )
