"""In-memory TTL/LRU cache for safe retrieval query results.

Keys always include the collection (embedding model + dimension), embedding
identity, instructor scope, course, filters, retrieval plan, normalized query
hash and an index generation counter. Any indexing or deletion bumps the
generation, so cached results can never outlive a source change.
"""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Hashable


@dataclass
class CacheStats:
    enabled: bool
    ttl_seconds: float
    max_size: int
    size: int = 0
    generation: int = 0
    hits: int = 0
    misses: int = 0
    sets: int = 0
    evictions: int = 0
    invalidations: int = 0
    expired: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "ttl_seconds": self.ttl_seconds,
            "max_size": self.max_size,
            "size": self.size,
            "generation": self.generation,
            "hits": self.hits,
            "misses": self.misses,
            "sets": self.sets,
            "evictions": self.evictions,
            "invalidations": self.invalidations,
            "expired": self.expired,
        }


@dataclass
class _Entry:
    value: Any
    expires_at: float
    created_at: float = field(default_factory=time.monotonic)


class RetrievalCache:
    """Thread-safe bounded cache with lazy TTL expiry and generation resets."""

    def __init__(self, *, enabled: bool = True, ttl_seconds: float = 60.0, max_size: int = 256) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_size = max(0, int(max_size))
        self.enabled = bool(enabled and self.ttl_seconds > 0 and self.max_size > 0)
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()
        self._lock = threading.RLock()
        self._stats = CacheStats(
            enabled=self.enabled,
            ttl_seconds=self.ttl_seconds,
            max_size=self.max_size,
        )

    @property
    def generation(self) -> int:
        with self._lock:
            return self._stats.generation

    def key(self, parts: tuple[Any, ...]) -> tuple[Any, ...]:
        with self._lock:
            return (*parts, self._stats.generation)

    def get(self, key: Hashable) -> Any | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._stats.misses += 1
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                self._stats.expired += 1
                self._stats.misses += 1
                self._stats.size = len(self._entries)
                return None
            self._entries.move_to_end(key)
            self._stats.hits += 1
            return copy.deepcopy(entry.value)

    def set(self, key: Hashable, value: Any) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            if key in self._entries:
                self._entries.pop(key)
            while len(self._entries) >= self.max_size:
                self._entries.popitem(last=False)
                self._stats.evictions += 1
            self._entries[key] = _Entry(
                value=copy.deepcopy(value),
                expires_at=now + self.ttl_seconds,
                created_at=now,
            )
            self._stats.sets += 1
            self._stats.size = len(self._entries)

    def invalidate(self) -> None:
        with self._lock:
            self._entries.clear()
            self._stats.generation += 1
            self._stats.invalidations += 1
            self._stats.size = 0

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._stats.size = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            self._stats.size = len(self._entries)
            data = self._stats.as_dict()
        data["hit_rate"] = (
            round(data["hits"] / (data["hits"] + data["misses"]), 4)
            if (data["hits"] + data["misses"])
            else None
        )
        return data


__all__ = ["CacheStats", "RetrievalCache"]
