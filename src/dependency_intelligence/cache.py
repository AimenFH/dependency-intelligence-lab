"""Async TTL/LRU cache — student implementation seam."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Awaitable, Hashable
from collections import OrderedDict
from typing import TypeVar, Tuple, Optional

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class AsyncTTLCache[K, V]:
    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._cache: OrderedDict[K, Tuple[V, float]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: K) -> Optional[V]:
        """Implement concurrency-safe hit, expiry, and LRU access behavior."""
        async with self._lock:
            if key not in self._cache:
                return None
            value, inserted_at = self._cache[key]
            if self._clock() >= inserted_at + self._ttl_seconds:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return value

    async def put(self, key: K, value: V) -> None:
        """Implement insertion-time TTL and bounded LRU eviction."""
        async with self._lock:
            if key in self._cache:
                del self._cache[key]
            self._cache[key] = (value, self._clock())
            if len(self._cache) > self._max_entries:
                self._cache.popitem(last=False)

    async def size(self) -> int:
        """Return the number of live entries after removing expired entries."""
        async with self._lock:
            current_time = self._clock()
            while self._cache and current_time >= self._cache.peekitem(0)[1] + self._ttl_seconds:
                expired_key, _ = self._cache.peekitem(0)
                del self._cache[expired_key]
            return len(self._cache)
