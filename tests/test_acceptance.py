"""End-to-end acceptance checks through the real adapters, scanner, cache, and transports."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from dependency_intelligence.agent_tool import DependencyScanTool
from dependency_intelligence.api import create_app
from dependency_intelligence.bootstrap import Settings, build_scanner
from dependency_intelligence.service import DependencyScanner

from .fakes import FakeMetadataSource, FakeSupplyChainSource, FakeVulnerabilitySource, StartGate
from .test_contract import scanner_with

pytestmark = pytest.mark.transport


class Upstreams:
    """In-memory PyPI, OSV, and deps.dev that count requests and can take a service down."""

    def __init__(self, *, down: frozenset[str] = frozenset()) -> None:
        self.down = down
        self.calls: Counter[str] = Counter()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body: dict[str, Any]
        if path.startswith("/pypi/"):
            service, body = "pypi", {"info": {"version": "2.0.0", "requires_python": ">=3.10"}}
        elif path == "/v1/query":
            service, body = "osv", {}
        else:
            name, version = (
                path.split("/packages/")[1].removesuffix(":dependencies").split("/versions/")
            )
            key = {"system": "PYPI", "name": name, "version": version}
            service = "deps.dev"
            if path.endswith(":dependencies"):
                body = {"nodes": [{"versionKey": key, "relation": "SELF"}]}
            else:
                body = {"versionKey": key, "licenses": ["MIT"]}
        self.calls[service] += 1
        if service in self.down:
            return httpx.Response(503, json={"detail": "upstream-secret-body"})
        return httpx.Response(200, json=body)

    @property
    def total(self) -> int:
        return sum(self.calls.values())


@asynccontextmanager
async def real_scanner(upstreams: Upstreams) -> AsyncIterator[DependencyScanner]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstreams)) as client:
        yield build_scanner(client, Settings())


@asynccontextmanager
async def api_client(
    scanner: DependencyScanner, *, scan_timeout_seconds: float = 30.0
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(scanner=scanner, scan_timeout_seconds=scan_timeout_seconds)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def body_for(*names: str) -> dict[str, Any]:
    return {
        "dependencies": [{"name": name, "version": "1.0", "ecosystem": "PyPI"} for name in names]
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"dependencies": []},
        {"dependencies": [{"name": "not a package", "version": "1.0"}]},
        {"dependencies": [{"name": "demo", "version": ">=1.0"}]},
        {"dependencies": [{"name": "demo", "version": "1.*"}]},
        {"dependencies": [{"name": "demo", "version": "1.0", "ecosystem": "npm"}]},
        {
            "dependencies": [
                {"name": "Demo_Pkg", "version": "1.0"},
                {"name": "demo-pkg", "version": "2.0"},
            ]
        },
        {"dependencies": [{"name": f"pkg-{n}", "version": "1.0"} for n in range(201)]},
    ],
)
async def test_ac01_invalid_input_is_rejected_before_upstream_work(payload: dict[str, Any]) -> None:
    upstreams = Upstreams()
    async with real_scanner(upstreams) as scanner, api_client(scanner) as client:
        response = await client.post("/v1/scans", json=payload)
    assert response.status_code == 422
    assert upstreams.total == 0


async def test_ac05_second_identical_scan_is_served_from_cache() -> None:
    upstreams = Upstreams()
    async with real_scanner(upstreams) as scanner, api_client(scanner) as client:
        first = await client.post("/v1/scans", json=body_for("alpha", "beta"))
        calls_after_first = upstreams.total
        second = await client.post("/v1/scans", json=body_for("alpha", "beta"))
    assert first.status_code == second.status_code == 200
    assert [item["cache_status"] for item in first.json()["dependencies"]] == ["miss", "miss"]
    assert [item["cache_status"] for item in second.json()["dependencies"]] == ["hit", "hit"]
    assert calls_after_first == 8  # two packages x (PyPI + OSV + two deps.dev requests)
    assert upstreams.total == calls_after_first


async def test_ac06_osv_outage_gives_an_uncached_partial_report() -> None:
    upstreams = Upstreams(down=frozenset({"osv"}))
    async with real_scanner(upstreams) as scanner, api_client(scanner) as client:
        first = await client.post("/v1/scans", json=body_for("demo"))
        osv_calls_after_first = upstreams.calls["osv"]
        second = await client.post("/v1/scans", json=body_for("demo"))

    report = first.json()
    dependency = report["dependencies"][0]
    assert first.status_code == 200
    assert report["status"] == "partial"
    assert dependency["latest_version"] == "2.0.0"
    assert dependency["licenses"] == ["MIT"]
    assert dependency["direct_dependency_count"] == 0
    assert dependency["vulnerabilities"] is None
    assert dependency["complete"] is False
    assert report["summary"]["vulnerable_dependencies"] == 0
    assert report["failures"] == [
        {
            "dependency": "demo==1.0",
            "service": "osv",
            "kind": "unavailable",
            "retryable": True,
            "detail": "service returned HTTP 503",
            "status_code": 503,
        }
    ]
    assert "upstream-secret-body" not in json.dumps(report)
    assert second.json()["dependencies"][0]["cache_status"] == "miss"
    assert upstreams.calls["osv"] > osv_calls_after_first


async def test_ac07_total_outage_returns_503_with_every_failure_attributed() -> None:
    upstreams = Upstreams(down=frozenset({"pypi", "osv", "deps.dev"}))
    async with real_scanner(upstreams) as scanner, api_client(scanner) as client:
        response = await client.post("/v1/scans", json=body_for("demo"))
    report = response.json()
    assert response.status_code == 503
    assert report["status"] == "failed"
    assert [failure["service"] for failure in report["failures"]] == ["pypi", "osv", "deps.dev"]
    assert report["summary"]["failure_count"] == 3
    assert report["dependencies"][0]["update_status"] == "unknown"


async def test_ac08_deadline_returns_504_and_cancels_the_sources() -> None:
    gate = StartGate(3)
    scanner = scanner_with(
        FakeMetadataSource(gate=gate),
        FakeVulnerabilitySource(gate=gate),
        FakeSupplyChainSource(gate=gate),
    )
    async with api_client(scanner, scan_timeout_seconds=0.05) as client:
        response = await client.post("/v1/scans", json=body_for("demo"))
    assert response.status_code == 504
    assert response.json()["code"] == "scan_timeout"
    assert gate.starts == 3
    assert gate.cancelled == 3


def make_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "service").mkdir(parents=True)
    (workspace / "service" / "requirements.lock").write_text(
        "# pinned\nAlpha==1.0\nbeta==1.0  # trailing comment\n", encoding="utf-8"
    )
    return workspace


async def test_ac09_tool_report_has_the_same_shape_as_the_api(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    upstreams = Upstreams()
    async with real_scanner(upstreams) as scanner:
        tool = DependencyScanTool(workspace_root=workspace, scanner=scanner)
        tool_report = await tool.execute("service/requirements.lock")
        async with api_client(scanner) as client:
            api_report = (await client.post("/v1/scans", json=body_for("alpha", "beta"))).json()
    assert tool_report["status"] == "complete"
    assert [item["name"] for item in tool_report["dependencies"]] == ["alpha", "beta"]
    assert tool_report.keys() == api_report.keys()
    assert tool_report["dependencies"][0].keys() == api_report["dependencies"][0].keys()
    assert [item["cache_status"] for item in api_report["dependencies"]] == ["hit", "hit"]


class MustNotScan:
    async def scan(self, dependencies: object) -> Any:
        raise AssertionError("rejection must happen before scanning")


async def test_ac09_tool_rejects_paths_outside_the_allowed_boundary(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "requirements.lock").write_text("secret==1.0\n", encoding="utf-8")
    (workspace / "linked").symlink_to(outside, target_is_directory=True)
    (workspace / ".hidden").mkdir()
    (workspace / ".hidden" / "requirements.lock").write_text("demo==1.0\n", encoding="utf-8")
    (workspace / "requirements.txt").write_text("demo==1.0\n", encoding="utf-8")

    tool = DependencyScanTool(workspace_root=workspace, scanner=MustNotScan())  # type: ignore[arg-type]
    rejected = [
        str(outside / "requirements.lock"),
        "../outside/requirements.lock",
        "service/../../outside/requirements.lock",
        ".hidden/requirements.lock",
        "requirements.txt",
        "linked/requirements.lock",
        "missing/requirements.lock",
    ]
    for path in rejected:
        result = await tool.execute(path)
        assert result["status"] == "invalid_manifest_path", path
        assert "secret" not in json.dumps(result)


async def test_ac09_tool_reports_unsupported_manifest_syntax(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "requirements.lock").write_text(
        "demo>=1.0\nextra[speed]==1.0\nsite @ https://example.test/site.whl\n"
        "marked==1.0; python_version > '3'\nwild==1.*\nDemo_Two==1.0\ndemo-two==2.0\n",
        encoding="utf-8",
    )
    tool = DependencyScanTool(workspace_root=workspace, scanner=MustNotScan())  # type: ignore[arg-type]
    result = await tool.execute()
    assert result["status"] == "invalid_manifest"
    assert [issue["line_number"] for issue in result["issues"]] == [1, 2, 3, 4, 5, 7]
