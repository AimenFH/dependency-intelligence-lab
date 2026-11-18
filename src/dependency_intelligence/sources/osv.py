"""OSV vulnerability adapter."""

from __future__ import annotations

from typing import Any

from dependency_intelligence.advisories import merge_advisories
from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    ServiceName,
    Vulnerability,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import OSVResponse, parse_response

# A single package version has far fewer advisories than one OSV page holds, so
# more than a few pages means the upstream answer cannot be trusted as complete.
MAX_PAGES = 5


class OSVClient:
    service_name = ServiceName.OSV

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://api.osv.dev") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_vulnerabilities(
        self, coordinate: DependencyCoordinate
    ) -> tuple[Vulnerability, ...]:
        """Return every advisory for the exact coordinate, merged across aliases."""
        url = f"{self._base_url}/v1/query"
        query: dict[str, Any] = {
            "package": {"name": coordinate.name, "ecosystem": coordinate.ecosystem},
            "version": coordinate.version,
        }
        candidates: list[Vulnerability] = []
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            body = query if page_token is None else {**query, "page_token": page_token}
            data = await self._http.request_json(self.service_name, "POST", url, json=body)
            page = parse_response(OSVResponse, data, self.service_name)
            candidates.extend(
                Vulnerability(entry.id, tuple(entry.aliases), entry.summary) for entry in page.vulns
            )
            page_token = self._next_page_token(data)
            if page_token is None:
                return merge_advisories(candidates)
        raise SourceRequestError(
            self.service_name,
            FailureKind.INVALID_RESPONSE,
            "response exceeded the supported number of result pages",
            retryable=False,
        )

    def _next_page_token(self, data: Any) -> str | None:
        token = data.get("next_page_token") if isinstance(data, dict) else None
        if token is None or token == "":
            return None
        if not isinstance(token, str):
            raise SourceRequestError(
                self.service_name,
                FailureKind.INVALID_RESPONSE,
                "response did not match the expected source schema",
                retryable=False,
            )
        return token
