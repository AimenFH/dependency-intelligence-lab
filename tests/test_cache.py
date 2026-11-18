from __future__ import annotations

import asyncio

import pytest

from dependency_intelligence.cache import AsyncTTLCache

from .fakes import FakeClock

pytestmark = pytest.mark.cache


def test_cache_rejects_non_positive_bounds() -> None:
    with pytest.raises(ValueError):
        AsyncTTLCache[str, str](ttl_seconds=0, max_entries=1)
    with pytest.raises(ValueError):
        AsyncTTLCache[str, str](ttl_seconds=1, max_entries=0)


async def test_reads_do_not_extend_expiry() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=5, clock=clock)
    await cache.put("a", "A")
    clock.advance(9)
    assert await cache.get("a") == "A"
    clock.advance(1)
    assert await cache.get("a") is None


async def test_rewriting_a_key_restarts_its_expiry_and_keeps_one_entry() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=5, clock=clock)
    await cache.put("a", "old")
    clock.advance(6)
    await cache.put("a", "new")
    clock.advance(6)
    assert await cache.get("a") == "new"
    assert await cache.size() == 1


async def test_expired_entries_are_dropped_before_live_ones_are_evicted() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=2, clock=clock)
    await cache.put("old", "O")
    clock.advance(5)
    await cache.put("live", "L")
    assert await cache.get("old") == "O"  # "live" is now the least recently used
    clock.advance(5)  # "old" has expired, "live" has not
    await cache.put("new", "N")
    assert await cache.get("live") == "L"
    assert await cache.get("new") == "N"
    assert await cache.size() == 2


async def test_size_counts_only_live_entries() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=5, clock=clock)
    await cache.put("a", "A")
    clock.advance(4)
    await cache.put("b", "B")
    clock.advance(6)
    assert await cache.size() == 1


async def test_concurrent_writers_never_exceed_capacity() -> None:
    cache = AsyncTTLCache[int, int](ttl_seconds=60, max_entries=10)
    await asyncio.gather(*(cache.put(index, index) for index in range(100)))
    assert await cache.size() == 10
    assert await cache.get(99) == 99
    assert await cache.get(0) is None
