from __future__ import annotations

from typing import Any

import httpx
import pytest

from dependency_intelligence.domain import DependencyCoordinate, FailureKind, ServiceName
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import PyPIClient

pytestmark = pytest.mark.sources


async def fetch(payload: Any, *, status: int = 200, name: str = "demo") -> tuple[Any, list[str]]:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(f"{request.method} {request.url.path}")
        return httpx.Response(status, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = PyPIClient(JsonHttpClient(client, max_attempts=1), base_url="https://fixture/")
        return await source.fetch_metadata(DependencyCoordinate(name, "1.0")), paths


async def test_pypi_requests_the_normalized_name_and_translates_the_answer() -> None:
    metadata, paths = await fetch(
        {"info": {"version": "2.5.1", "requires_python": ">=3.9"}}, name="Demo_Package"
    )
    assert paths == ["GET /pypi/demo-package/json"]
    assert metadata.latest_version == "2.5.1"
    assert metadata.requires_python == ">=3.9"


@pytest.mark.parametrize(
    "info",
    [
        {"version": "2.0"},
        {"version": "2.0", "requires_python": None},
        {"version": "2.0", "requires_python": ""},
        {"version": "2.0", "requires_python": "  "},
    ],
)
async def test_pypi_accepts_an_absent_python_requirement(info: dict[str, Any]) -> None:
    metadata, _ = await fetch({"info": info})
    assert metadata.requires_python is None


async def test_pypi_accepts_the_requested_package_under_another_spelling() -> None:
    metadata, _ = await fetch(
        {"info": {"name": "Demo.Package", "version": "2.0"}}, name="demo-package"
    )
    assert metadata.latest_version == "2.0"


@pytest.mark.parametrize(
    "payload",
    [
        {"unexpected": True},
        {"info": {}},
        {"info": {"version": ""}},
        {"info": {"version": "not a version"}},
        {"info": {"version": 2}},
        {"info": {"name": "another-package", "version": "2.0"}},
        {"info": {"name": 7, "version": "2.0"}},
        ["not", "an", "object"],
    ],
)
async def test_pypi_malformed_answers_are_attributed_invalid_responses(payload: Any) -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(payload)
    failure = captured.value.failure
    assert failure.service is ServiceName.PYPI
    assert failure.kind is FailureKind.INVALID_RESPONSE
    assert not failure.retryable


async def test_pypi_passes_http_policy_failures_through() -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch({"message": "Not Found"}, status=404)
    failure = captured.value.failure
    assert (failure.service, failure.kind, failure.status_code) == (
        ServiceName.PYPI,
        FailureKind.NOT_FOUND,
        404,
    )
