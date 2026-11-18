"""PyPI package-metadata adapter."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from packaging.utils import canonicalize_name

from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    PackageMetadata,
    ServiceName,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import PyPIResponse, parse_response


class PyPIClient:
    service_name = ServiceName.PYPI

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://pypi.org") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        """Return the latest version and Python requirement published for the package."""
        url = f"{self._base_url}/pypi/{quote(coordinate.name, safe='')}/json"
        data = await self._http.request_json(self.service_name, "GET", url)
        info = parse_response(PyPIResponse, data, self.service_name).info
        self._require_package(data, coordinate)
        return PackageMetadata(
            latest_version=info.version,
            # PyPI sends null or "" for a release that declares no requirement.
            requires_python=(info.requires_python or "").strip() or None,
        )

    def _require_package(self, data: Any, expected: DependencyCoordinate) -> None:
        """Reject an answer that names a different package than the one requested."""
        reported = data["info"].get("name")
        if reported is None:
            return
        if not isinstance(reported, str) or canonicalize_name(reported) != expected.name:
            raise SourceRequestError(
                self.service_name,
                FailureKind.INVALID_RESPONSE,
                "response described a different package than requested",
                retryable=False,
            )
