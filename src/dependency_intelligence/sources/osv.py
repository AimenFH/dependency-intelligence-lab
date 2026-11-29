"""OSV vulnerability adapter — student implementation seam."""

from __future__ import annotations

from dependency_intelligence.advisories import merge_advisories
from dependency_intelligence.domain import DependencyCoordinate, ServiceName, Vulnerability
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import OSVResponse, parse_response


class OSVClient:
    service_name = ServiceName.OSV

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://api.osv.dev") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_vulnerabilities(
        self, coordinate: DependencyCoordinate
    ) -> tuple[Vulnerability, ...]:
        """Implement SPEC 4.2 and AC-02, including transitive alias merging."""
        url = f"{self._base_url}/v1/query"
        data = await self._http.request_json(
            self.service_name,
            "POST",
            url,
            json={
                "package": {"name": coordinate.name, "ecosystem": coordinate.ecosystem},
                "version": coordinate.version,
            },
        )
        response = parse_response(OSVResponse, data, self.service_name)
        entries = response.vulns or []
        vulnerabilities = [
            Vulnerability(entry.id, tuple(entry.aliases), entry.summary) for entry in entries
        ]
        return merge_advisories(vulnerabilities)
