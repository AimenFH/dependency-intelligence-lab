"""Async TTL/LRU cache with insertion-time expiry and bounded size."""

from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from collections.abc import Callable


class AsyncTTLCache[K, V]:
    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # NaN fails every comparison and an infinite TTL never expires, so reject both.
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be a positive, finite number")
        if not isinstance(max_entries, int) or max_entries <= 0:
            raise ValueError("max_entries must be a positive integer")
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        # Ordered from least to most recently used; each value carries its fixed expiry.
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: K) -> V | None:
        """Return a live value and mark it most recently used; reads never extend expiry."""
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    async def put(self, key: K, value: V) -> None:
        """Store a value whose expiry is fixed now, evicting expired then LRU entries."""
        async with self._lock:
            now = self._clock()
            self._entries[key] = (now + self._ttl_seconds, value)
            self._entries.move_to_end(key)
            if len(self._entries) > self._max_entries:
                self._drop_expired(now)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    async def size(self) -> int:
        """Return the number of live entries after removing expired entries."""
        async with self._lock:
            self._drop_expired(self._clock())
            return len(self._entries)

    def _drop_expired(self, now: float) -> None:
        expired = [key for key, (expires_at, _) in self._entries.items() if now >= expires_at]
        for key in expired:
            del self._entries[key]
