"""Time- and memory-bounded ring buffers, one per channel."""

from __future__ import annotations

import bisect
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple


@dataclass
class Record:
    """One message held in the buffer.

    ``t_ns`` is the log time in integer nanoseconds. ``payload`` is the
    already-encoded message bytes; ``data`` keeps the decoded dict for
    reporting (it is dropped once the record leaves the buffer).
    """

    t_ns: int
    payload: bytes
    data: Any = None


@dataclass
class ChannelBuffer:
    """Rolling window of the most recent messages on one channel.

    Messages older than ``max_seconds`` (relative to the newest message) are
    evicted, and so are the oldest messages once ``max_bytes`` is exceeded.
    """

    name: str
    max_seconds: float
    max_bytes: int
    encoding: str = "json"
    _records: Deque[Record] = field(default_factory=deque, repr=False)
    _bytes: int = 0
    total_messages: int = 0
    dropped_messages: int = 0
    last_t_ns: Optional[int] = None

    def append(self, rec: Record) -> None:
        # Out-of-order messages are inserted in place so snapshots stay sorted.
        if self._records and rec.t_ns < self._records[-1].t_ns:
            times = [r.t_ns for r in self._records]
            idx = bisect.bisect_right(times, rec.t_ns)
            self._records.insert(idx, rec)
        else:
            self._records.append(rec)
        self._bytes += len(rec.payload)
        self.total_messages += 1
        if self.last_t_ns is None or rec.t_ns > self.last_t_ns:
            self.last_t_ns = rec.t_ns
        self._evict()

    def _evict(self) -> None:
        if not self._records:
            return
        horizon = self._records[-1].t_ns - int(self.max_seconds * 1e9)
        while self._records and self._records[0].t_ns < horizon:
            self._bytes -= len(self._records.popleft().payload)
        while self._records and self._bytes > self.max_bytes and len(self._records) > 1:
            self._bytes -= len(self._records.popleft().payload)
            self.dropped_messages += 1

    def snapshot(self, start_ns: int, end_ns: int) -> List[Record]:
        """Return the records with ``start_ns <= t <= end_ns`` (a copy)."""
        return [r for r in self._records if start_ns <= r.t_ns <= end_ns]

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[Record]:
        return iter(list(self._records))

    @property
    def bytes(self) -> int:
        return self._bytes

    def span_seconds(self) -> float:
        if len(self._records) < 2:
            return 0.0
        return (self._records[-1].t_ns - self._records[0].t_ns) / 1e9


class BufferSet:
    """All channel buffers, sharing one memory budget."""

    def __init__(self, max_seconds: float, max_bytes_total: int):
        self.max_seconds = max_seconds
        self.max_bytes_total = max_bytes_total
        self.channels: Dict[str, ChannelBuffer] = {}

    def get(self, name: str, encoding: str = "json") -> ChannelBuffer:
        buf = self.channels.get(name)
        if buf is None:
            buf = ChannelBuffer(name, self.max_seconds, self._per_channel_budget(1), encoding)
            self.channels[name] = buf
            self._rebalance()
        return buf

    def _per_channel_budget(self, extra: int = 0) -> int:
        n = max(1, len(self.channels) + extra)
        return max(64 * 1024, self.max_bytes_total // n)

    def _rebalance(self) -> None:
        budget = self._per_channel_budget()
        for buf in self.channels.values():
            buf.max_bytes = budget

    def snapshot(self, start_ns: int, end_ns: int) -> Dict[str, List[Record]]:
        return {name: buf.snapshot(start_ns, end_ns) for name, buf in self.channels.items()}

    def stats(self) -> List[Tuple[str, int, int, float]]:
        return [(n, len(b), b.bytes, b.span_seconds()) for n, b in self.channels.items()]
