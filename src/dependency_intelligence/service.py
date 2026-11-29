"""Dependency scan orchestration — student implementation seam."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Any, Tuple

from .domain import (
    CacheStatus,
    DependencyCoordinate,
    DependencyScanResult,
    FailureKind,
    PackageAssessment,
    ProjectScanReport,
    ServiceName,
    SourceFailure,
    UpdateStatus,
)
from .ports import AssessmentCache, PackageMetadataSource, SupplyChainSource, VulnerabilitySource
from .singleflight import SingleFlight


class DependencyScanner:
    def __init__(
        self,
        *,
        metadata_source: PackageMetadataSource,
        vulnerability_source: VulnerabilitySource,
        supply_chain_source: SupplyChainSource,
        cache: AssessmentCache,
        max_concurrent_packages: int = 8,
    ) -> None:
        if max_concurrent_packages <= 0:
            raise ValueError("max_concurrent_packages must be positive")
        self._metadata_source = metadata_source
        self._vulnerability_source = vulnerability_source
        self._supply_chain_source = supply_chain_source
        self._cache = cache
        self._max_concurrent_packages = max_concurrent_packages
        self._flights: SingleFlight[str, DependencyScanResult] = SingleFlight()

    async def scan(
        self, dependencies: tuple[DependencyCoordinate, ...] | list[DependencyCoordinate]
    ) -> ProjectScanReport:
        """Implement bounded package concurrency, cancellation, and stable order."""
        semaphore = asyncio.Semaphore(self._max_concurrent_packages)
        tasks = []
        results: list[DependencyScanResult] = []

        for dependency in dependencies:
            task = asyncio.create_task(self.assess(dependency, semaphore))
            tasks.append(task)

        for task in tasks:
            result = await task
            results.append(result)

        return ProjectScanReport(tuple(results))

    async def assess(
        self, coordinate: DependencyCoordinate, semaphore: asyncio.Semaphore
    ) -> DependencyScanResult:
        key = coordinate.cache_key
        cached = await self._cache.get(key)
        if cached is not None:
            return DependencyScanResult(coordinate, cached, (), CacheStatus.HIT)

        result, joined = await self._flights.run(key, lambda: self._load(coordinate, semaphore))
        if joined:
            return replace(result, cache_status=CacheStatus.COALESCED)

        return result

    async def _load(
        self, coordinate: DependencyCoordinate, semaphore: asyncio.Semaphore
    ) -> DependencyScanResult:
        key = coordinate.cache_key  # Define key here
        metadata_task = asyncio.create_task(self._metadata_source.fetch_metadata(coordinate))
        vulnerability_task = asyncio.create_task(
            self._vulnerability_source.fetch_vulnerabilities(coordinate)
        )
        supply_chain_task = asyncio.create_task(
            self._supply_chain_source.fetch_supply_chain(coordinate)
        )

        metadata, vulnerability, supply_chain = await asyncio.gather(
            metadata_task, vulnerability_task, supply_chain_task
        )

        failures = []
        assessment = PackageAssessment(
            coordinate=coordinate,
            metadata=metadata,
            vulnerabilities=vulnerability,
            supply_chain=supply_chain,
        )

        if not assessment.complete:
            failures = [
                SourceFailure(
                    service=ServiceName.PYPI,
                    kind=FailureKind.INVALID_RESPONSE,
                    retryable=False,
                    detail="One or more sources failed",
                )
            ]

        if assessment.complete:
            await self._cache.put(key, assessment)

        return DependencyScanResult(coordinate, assessment, tuple(failures), CacheStatus.MISS)
