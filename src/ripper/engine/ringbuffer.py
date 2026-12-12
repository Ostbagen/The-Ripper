"""Preallocated single-producer / single-consumer byte ring."""

from __future__ import annotations


class RingBuffer:
    """One thread writes, one thread reads. Counters only ever increase."""

    def __init__(self, capacity: int) -> None:
        self._view = memoryview(bytearray(capacity))
        self.capacity = capacity
        self._written = 0
        self._read = 0

    @property
    def available(self) -> int:
        return self._written - self._read

    def write(self, data) -> bool:
        """Store all of ``data`` or nothing. Returns False when there is no room."""
        src = memoryview(data).cast("B")
        size = len(src)
        if size > self.capacity - self.available:
            return False
        start = self._written % self.capacity
        first = min(size, self.capacity - start)
        self._view[start : start + first] = src[:first]
        self._view[: size - first] = src[first:]
        self._written += size
        return True

    def read_into(self, out) -> int:
        dst = memoryview(out).cast("B")
        size = min(len(dst), self.available)
        start = self._read % self.capacity
        first = min(size, self.capacity - start)
        dst[:first] = self._view[start : start + first]
        dst[first:size] = self._view[: size - first]
        self._read += size
        return size

    def read(self, limit: int | None = None) -> bytes:
        size = self.available if limit is None else min(limit, self.available)
        out = bytearray(size)
        self.read_into(out)
        return bytes(out)
