"""Dependency scan orchestration: concurrency, single-flight, and cache policy."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

from .domain import (
    CacheStatus,
    DependencyCoordinate,
    DependencyScanResult,
    FailureKind,
    PackageAssessment,
    ProjectScanReport,
    ServiceName,
    SourceFailure,
)
from .errors import SourceRequestError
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
        # One limit per scanner, so it also holds across simultaneous scans (DECISIONS.md 1).
        self._package_slots = asyncio.Semaphore(max_concurrent_packages)
        self._flights: SingleFlight[str, DependencyScanResult] = SingleFlight()
        # Running loads by cache key, so a cancelled waiter can await the one it cancelled.
        self._loads: dict[str, asyncio.Task[DependencyScanResult]] = {}

    async def scan(
        self, dependencies: tuple[DependencyCoordinate, ...] | list[DependencyCoordinate]
    ) -> ProjectScanReport:
        """Assess every dependency with bounded concurrency, keeping the requested order."""
        # Leaving the group on cancellation cancels and awaits every package task.
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(self.assess(item)) for item in dependencies]
        return ProjectScanReport(tuple(task.result() for task in tasks))

    async def assess(self, coordinate: DependencyCoordinate) -> DependencyScanResult:
        """Return a cached assessment, or share one in-flight load per coordinate."""
        key = coordinate.cache_key
        cached = await self._cache.get(key)
        if cached is not None:
            return DependencyScanResult(coordinate, cached, (), CacheStatus.HIT)
        try:
            result, joined = await self._flights.run(key, lambda: self._load(coordinate))
        except asyncio.CancelledError:
            # The single-flight cancels a load whose last waiter has left but does not
            # await it. Wait here so the source calls have unwound before we return.
            load = self._loads.get(key)
            if load is not None and load.cancelling():
                await asyncio.wait({load})
            raise
        if joined and result.cache_status is CacheStatus.MISS:
            return replace(result, cache_status=CacheStatus.COALESCED)
        return result

    async def _load(self, coordinate: DependencyCoordinate) -> DependencyScanResult:
        key = coordinate.cache_key
        task = asyncio.current_task()
        assert task is not None
        self._loads[key] = task
        try:
            # A package slot is held only while this load works. Callers that wait on
            # a shared load, or are answered from the cache, do not take one.
            async with self._package_slots:
                return await self._load_from_sources(coordinate)
        finally:
            if self._loads.get(key) is task:
                del self._loads[key]

    async def _load_from_sources(self, coordinate: DependencyCoordinate) -> DependencyScanResult:
        key = coordinate.cache_key
        # A load that finished between the caller's cache check and this flight starting
        # has already stored its answer; reuse it instead of calling upstream again.
        cached = await self._cache.get(key)
        if cached is not None:
            return DependencyScanResult(coordinate, cached, (), CacheStatus.HIT)

        async with asyncio.TaskGroup() as group:
            metadata_task = group.create_task(
                _attempt(
                    self._metadata_source.service_name,
                    self._metadata_source.fetch_metadata,
                    coordinate,
                )
            )
            vulnerabilities_task = group.create_task(
                _attempt(
                    self._vulnerability_source.service_name,
                    self._vulnerability_source.fetch_vulnerabilities,
                    coordinate,
                )
            )
            supply_chain_task = group.create_task(
                _attempt(
                    self._supply_chain_source.service_name,
                    self._supply_chain_source.fetch_supply_chain,
                    coordinate,
                )
            )
        metadata = metadata_task.result()
        vulnerabilities = vulnerabilities_task.result()
        supply_chain = supply_chain_task.result()

        failures = tuple(
            answer
            for answer in (metadata, vulnerabilities, supply_chain)
            if isinstance(answer, SourceFailure)
        )
        if len(failures) == 3:
            return DependencyScanResult(coordinate, None, failures, CacheStatus.MISS)

        assessment = PackageAssessment(
            coordinate=coordinate,
            metadata=None if isinstance(metadata, SourceFailure) else metadata,
            vulnerabilities=None if isinstance(vulnerabilities, SourceFailure) else vulnerabilities,
            supply_chain=None if isinstance(supply_chain, SourceFailure) else supply_chain,
        )
        if assessment.complete:
            await self._cache.put(key, assessment)
        return DependencyScanResult(coordinate, assessment, failures, CacheStatus.MISS)


async def _attempt[T](
    service: ServiceName,
    fetch: Callable[[DependencyCoordinate], Awaitable[T]],
    coordinate: DependencyCoordinate,
) -> T | SourceFailure:
    """Run one source call and turn any error into a failure attributed to that source."""
    try:
        return await fetch(coordinate)
    except SourceRequestError as error:
        return error.failure
    except Exception as error:
        # Only the exception type is reported: its message may quote an upstream body.
        return SourceFailure(
            service,
            FailureKind.UNEXPECTED,
            retryable=False,
            detail=f"source raised an unexpected {type(error).__name__}",
        )
