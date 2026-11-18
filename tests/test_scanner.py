from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from dependency_intelligence.cache import AsyncTTLCache
from dependency_intelligence.domain import (
    CacheStatus,
    DependencyCoordinate,
    FailureKind,
    PackageAssessment,
    PackageMetadata,
    ScanStatus,
    ServiceName,
)
from dependency_intelligence.service import DependencyScanner

from .fakes import (
    FakeClock,
    FakeMetadataSource,
    FakeSupplyChainSource,
    FakeVulnerabilitySource,
    MemoryCache,
    StartGate,
    source_failure,
)

pytestmark = pytest.mark.orchestration

DEMO = DependencyCoordinate("demo", "1.0")


def build(
    metadata: FakeMetadataSource | None = None,
    vulnerabilities: FakeVulnerabilitySource | None = None,
    supply_chain: FakeSupplyChainSource | None = None,
    *,
    cache: MemoryCache | AsyncTTLCache[str, PackageAssessment] | None = None,
    max_concurrent_packages: int = 8,
) -> DependencyScanner:
    return DependencyScanner(
        metadata_source=metadata or FakeMetadataSource(),
        vulnerability_source=vulnerabilities or FakeVulnerabilitySource(),
        supply_chain_source=supply_chain or FakeSupplyChainSource(),
        cache=cache or MemoryCache(),
        max_concurrent_packages=max_concurrent_packages,
    )


async def test_all_sources_failing_leaves_no_assessment_and_ordered_failures() -> None:
    cache = MemoryCache()
    scanner = build(
        FakeMetadataSource(failure=source_failure(ServiceName.PYPI, FailureKind.NOT_FOUND)),
        FakeVulnerabilitySource(failure=source_failure(ServiceName.OSV)),
        FakeSupplyChainSource(failure=source_failure(ServiceName.DEPS_DEV)),
        cache=cache,
    )
    report = await scanner.scan([DEMO])
    result = report.results[0]
    assert report.status is ScanStatus.FAILED
    assert result.assessment is None
    assert [failure.service for failure in result.failures] == [
        ServiceName.PYPI,
        ServiceName.OSV,
        ServiceName.DEPS_DEV,
    ]
    assert cache.entries == {}


async def test_empty_advisory_list_is_complete_and_differs_from_a_failed_source() -> None:
    succeeded = await build().assess(DEMO)
    failed = await build(
        vulnerabilities=FakeVulnerabilitySource(failure=source_failure(ServiceName.OSV))
    ).assess(DEMO)
    assert succeeded.complete
    assert succeeded.assessment is not None and succeeded.assessment.vulnerabilities == ()
    assert not failed.complete
    assert failed.assessment is not None and failed.assessment.vulnerabilities is None


@dataclass
class ExplodingMetadataSource:
    service_name = ServiceName.PYPI

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        raise RuntimeError("upstream body: secret-token")


async def test_unexpected_source_error_becomes_a_safe_attributed_failure() -> None:
    scanner = DependencyScanner(
        metadata_source=ExplodingMetadataSource(),
        vulnerability_source=FakeVulnerabilitySource(),
        supply_chain_source=FakeSupplyChainSource(),
        cache=MemoryCache(),
    )
    result = await scanner.assess(DEMO)
    assert result.assessment is not None and result.assessment.metadata is None
    (failure,) = result.failures
    assert (failure.service, failure.kind, failure.retryable) == (
        ServiceName.PYPI,
        FailureKind.UNEXPECTED,
        False,
    )
    assert "secret-token" not in failure.detail


@dataclass
class TrackingMetadataSource:
    """Counts how many metadata calls are in flight at the same moment."""

    delays: dict[str, float] = field(default_factory=dict)
    running: int = 0
    peak: int = 0

    service_name = ServiceName.PYPI

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(self.delays.get(coordinate.name, 0.001))
        finally:
            self.running -= 1
        return PackageMetadata("2.0.0", None)


def scanner_tracking(source: TrackingMetadataSource, limit: int) -> DependencyScanner:
    return DependencyScanner(
        metadata_source=source,
        vulnerability_source=FakeVulnerabilitySource(),
        supply_chain_source=FakeSupplyChainSource(),
        cache=MemoryCache(),
        max_concurrent_packages=limit,
    )


async def test_package_limit_is_never_exceeded_and_is_actually_used() -> None:
    source = TrackingMetadataSource()
    scanner = scanner_tracking(source, limit=3)
    report = await scanner.scan([DependencyCoordinate(f"pkg-{n}", "1.0") for n in range(12)])
    assert source.peak == 3
    assert report.total_dependencies == 12


async def test_package_limit_holds_across_simultaneous_scans() -> None:
    source = TrackingMetadataSource()
    scanner = scanner_tracking(source, limit=2)
    first = [DependencyCoordinate(f"a-{n}", "1.0") for n in range(4)]
    second = [DependencyCoordinate(f"b-{n}", "1.0") for n in range(4)]
    await asyncio.gather(scanner.scan(first), scanner.scan(second))
    assert source.peak == 2


@dataclass
class HeldMetadataSource:
    """Blocks the package named "held" until released; every other package answers at once."""

    release: asyncio.Event = field(default_factory=asyncio.Event)
    started: list[str] = field(default_factory=list)

    service_name = ServiceName.PYPI

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        self.started.append(coordinate.name)
        if coordinate.name == "held":
            await self.release.wait()
        return PackageMetadata("2.0.0", None)


async def test_waiting_on_a_shared_load_does_not_hold_a_package_slot() -> None:
    source = HeldMetadataSource()
    scanner = DependencyScanner(
        metadata_source=source,
        vulnerability_source=FakeVulnerabilitySource(),
        supply_chain_source=FakeSupplyChainSource(),
        cache=MemoryCache(),
        max_concurrent_packages=2,
    )
    held = DependencyCoordinate("held", "1.0")
    first = asyncio.create_task(scanner.scan([held]))
    second = asyncio.create_task(scanner.scan([held]))
    for _ in range(10):
        await asyncio.sleep(0)
    assert source.started == ["held"]

    # One load is running for two waiters, so the second slot must still be free.
    other = await asyncio.wait_for(scanner.scan([DependencyCoordinate("other", "1.0")]), timeout=1)
    assert other.status is ScanStatus.COMPLETE

    source.release.set()
    statuses = sorted(
        report.results[0].cache_status.value for report in (await first, await second)
    )
    assert statuses == ["coalesced", "miss"]
    assert source.started.count("held") == 1


async def test_simultaneous_identical_scans_coalesce_at_a_limit_of_one() -> None:
    metadata = FakeMetadataSource()
    scanner = build(metadata, max_concurrent_packages=1)
    reports = await asyncio.gather(scanner.scan([DEMO]), scanner.scan([DEMO]))
    statuses = sorted(report.results[0].cache_status.value for report in reports)
    assert statuses == ["coalesced", "miss"]
    assert metadata.calls == 1


async def test_order_follows_the_request_not_completion() -> None:
    source = TrackingMetadataSource(delays={"slow": 0.03, "fast": 0.0})
    scanner = scanner_tracking(source, limit=8)
    names = ["slow", "fast", "medium"]
    report = await scanner.scan([DependencyCoordinate(name, "1.0") for name in names])
    assert [result.coordinate.name for result in report.results] == names


async def test_cancelling_a_scan_cancels_every_running_source_call() -> None:
    gate = StartGate(6)
    scanner = build(
        FakeMetadataSource(gate=gate),
        FakeVulnerabilitySource(gate=gate),
        FakeSupplyChainSource(gate=gate),
    )
    task = asyncio.create_task(
        scanner.scan([DependencyCoordinate("one", "1.0"), DependencyCoordinate("two", "1.0")])
    )
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.cancelled == 6


@dataclass
class SlowToUnwindMetadataSource:
    """Needs several event-loop steps to clean up after it is cancelled."""

    started: asyncio.Event = field(default_factory=asyncio.Event)
    unwound: bool = False

    service_name = ServiceName.PYPI

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            for _ in range(20):
                await asyncio.sleep(0)
            self.unwound = True
            raise
        raise AssertionError("unreachable")


async def test_a_cancelled_scan_returns_only_after_its_source_calls_have_unwound() -> None:
    source = SlowToUnwindMetadataSource()
    scanner = DependencyScanner(
        metadata_source=source,
        vulnerability_source=FakeVulnerabilitySource(),
        supply_chain_source=FakeSupplyChainSource(),
        cache=MemoryCache(),
    )
    task = asyncio.create_task(scanner.scan([DEMO]))
    await asyncio.wait_for(source.started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert source.unwound


async def test_cancelling_a_scan_with_queued_packages_frees_the_slot() -> None:
    gate = StartGate(3)
    metadata = FakeMetadataSource(gate=gate)
    scanner = build(
        metadata,
        FakeVulnerabilitySource(gate=gate),
        FakeSupplyChainSource(gate=gate),
        max_concurrent_packages=1,
    )
    task = asyncio.create_task(
        scanner.scan(
            [DependencyCoordinate("running", "1.0"), DependencyCoordinate("queued", "1.0")]
        )
    )
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.cancelled == 3
    assert metadata.calls == 1  # the queued package never reached a source

    gate.release.set()
    report = await asyncio.wait_for(scanner.scan([DEMO]), timeout=1)
    assert report.status is ScanStatus.COMPLETE


async def test_cancelling_one_waiter_keeps_the_shared_load_running() -> None:
    gate = StartGate(3)
    metadata = FakeMetadataSource(gate=gate)
    scanner = build(metadata, FakeVulnerabilitySource(gate=gate), FakeSupplyChainSource(gate=gate))
    leader = asyncio.create_task(scanner.assess(DEMO))
    follower = asyncio.create_task(scanner.assess(DEMO))
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)

    leader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leader
    await asyncio.sleep(0)
    assert gate.cancelled == 0

    gate.release.set()
    result = await follower
    assert result.complete
    assert result.cache_status is CacheStatus.COALESCED
    assert metadata.calls == 1


async def test_expired_entry_reloads() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, PackageAssessment](ttl_seconds=10, max_entries=5, clock=clock)
    metadata = FakeMetadataSource()
    scanner = build(metadata, cache=cache)
    statuses = [(await scanner.assess(DEMO)).cache_status]
    statuses.append((await scanner.assess(DEMO)).cache_status)
    clock.advance(10)
    statuses.append((await scanner.assess(DEMO)).cache_status)
    assert statuses == [CacheStatus.MISS, CacheStatus.HIT, CacheStatus.MISS]
    assert metadata.calls == 2


async def test_evicted_entry_reloads() -> None:
    cache = AsyncTTLCache[str, PackageAssessment](ttl_seconds=60, max_entries=1)
    metadata = FakeMetadataSource()
    scanner = build(metadata, cache=cache)
    other = DependencyCoordinate("other", "1.0")
    await scanner.assess(DEMO)
    await scanner.assess(other)
    assert (await scanner.assess(DEMO)).cache_status is CacheStatus.MISS
    assert metadata.calls == 3


async def test_cache_key_separates_versions_of_one_package() -> None:
    metadata = FakeMetadataSource()
    scanner = build(metadata)
    await scanner.assess(DependencyCoordinate("demo", "1.0"))
    newer = await scanner.assess(DependencyCoordinate("demo", "1.1"))
    same = await scanner.assess(DependencyCoordinate("Demo", "1.0"))
    assert newer.cache_status is CacheStatus.MISS
    assert same.cache_status is CacheStatus.HIT
    assert metadata.calls == 2


async def test_load_reuses_an_answer_stored_after_the_callers_cache_check() -> None:
    """A late caller whose first lookup missed must not trigger a second upstream load."""

    class MissesFirstLookup(MemoryCache):
        lookups = 0

        async def get(self, key: str) -> PackageAssessment | None:
            self.lookups += 1
            return None if self.lookups == 1 else await super().get(key)

    warm = build()
    stored = (await warm.assess(DEMO)).assessment
    assert stored is not None
    cache = MissesFirstLookup(entries={DEMO.cache_key: stored})
    metadata = FakeMetadataSource()
    result = await build(metadata, cache=cache).assess(DEMO)
    assert result.cache_status is CacheStatus.HIT
    assert metadata.calls == 0


def test_scanner_rejects_a_non_positive_package_limit() -> None:
    with pytest.raises(ValueError):
        build(max_concurrent_packages=0)
