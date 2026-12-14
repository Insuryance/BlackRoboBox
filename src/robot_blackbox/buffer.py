"""Time- and memory-bounded ring buffers, one per channel.

Messages are stored as plain ``(t_ns, payload)`` tuples, grouped into sealed
segments of ``SEGMENT`` messages. This layout matters for robots:

* plain tuples of an int and bytes are *untracked* by Python's garbage collector;
* a full GC pass still walks every element of a container, so holding millions
  of messages in one deque would cost tens of milliseconds per pass. Grouping
  them into immutable segments cuts that walk by ``SEGMENT``x.

Eviction works on whole segments, so a buffer may hold up to one segment (at
most a quarter of ``max_seconds``) more than ``max_seconds``. Snapshots are trimmed to the exact window later, on the
writer thread.
"""

from __future__ import annotations

import bisect
from collections import deque
from typing import Deque, Dict, Iterator, List, Optional, Tuple

Record = Tuple[int, bytes]
"""One buffered message: ``(t_ns, payload)``."""

SEGMENT = 256
# Python-side cost of one buffered message on top of its payload (tuple + int + bytes
# headers + list slot). Counting it keeps ``max_memory_mb`` close to real memory use.
RECORD_OVERHEAD = 120


def make_record(t_ns: int, payload: bytes) -> Record:
    return (t_ns, payload)


def _cost(rec: Record) -> int:
    return len(rec[1]) + RECORD_OVERHEAD


class ChannelBuffer:
    """Rolling window of the most recent messages on one channel."""

    def __init__(self, name: str, max_seconds: float, max_bytes: int, encoding: str = "json"):
        self.name = name
        self.max_seconds = max_seconds
        self.max_bytes = max_bytes
        self.encoding = encoding
        # sealed segments: (records, nbytes, first_t, last_t) - an untracked tuple of tuples
        self._sealed: Deque[Tuple[Tuple[Record, ...], int, int, int]] = deque()
        self._open: List[Record] = []
        self._open_bytes = 0
        self._sealed_bytes = 0
        self._sealed_count = 0
        self.total_messages = 0
        self.dropped_messages = 0
        self.last_t_ns: Optional[int] = None

    # ----------------------------------------------------------- writing

    def append(self, rec: Record) -> None:
        t = rec[0]
        if self._open and t < self._open[-1][0]:
            bisect.insort(self._open, rec)  # out-of-order: keep the open segment sorted
        else:
            self._open.append(rec)
        self._open_bytes += _cost(rec)
        self.total_messages += 1
        if self.last_t_ns is None or t > self.last_t_ns:
            self.last_t_ns = t
        # seal by count, or by age so slow channels still age out on time
        if len(self._open) >= SEGMENT or t - self._open[0][0] > self.max_seconds * 2.5e8:
            self._seal()
        self._evict()

    def _seal(self) -> None:
        recs = tuple(self._open)
        self._sealed.append((recs, self._open_bytes, recs[0][0], recs[-1][0]))
        self._sealed_bytes += self._open_bytes
        self._sealed_count += len(recs)
        self._open = []
        self._open_bytes = 0

    def _drop_left(self) -> int:
        recs, nb, _, _ = self._sealed.popleft()
        self._sealed_bytes -= nb
        self._sealed_count -= len(recs)
        return len(recs)

    def _evict(self) -> None:
        if self.last_t_ns is None:
            return
        horizon = self.last_t_ns - int(self.max_seconds * 1e9)
        while self._sealed and self._sealed[0][3] < horizon:
            self._drop_left()
        while self._sealed and self.bytes > self.max_bytes:
            self.dropped_messages += self._drop_left()
        if not self._sealed and self._open_bytes > self.max_bytes and len(self._open) > 1:
            # tiny budgets: trim the open segment itself
            keep: List[Record] = []
            budget = self.max_bytes
            for r in reversed(self._open):
                c = _cost(r)
                if budget - c < 0 and keep:
                    break
                keep.append(r)
                budget -= c
            self.dropped_messages += len(self._open) - len(keep)
            self._open = keep[::-1]
            self._open_bytes = sum(_cost(r) for r in self._open)

    # ----------------------------------------------------------- reading

    def raw(self) -> List[Tuple[Record, ...]]:
        """Cheap copy of the buffer as a list of segments (no per-message work).

        Meant to be called under the recorder lock; flatten and trim it later with
        :func:`flatten_window`, off the control loop.
        """
        out = [seg[0] for seg in self._sealed]
        if self._open:
            out.append(tuple(self._open))
        return out

    def snapshot(self, start_ns: int, end_ns: int) -> List[Record]:
        """Records with ``start_ns <= t <= end_ns``, sorted by time."""
        return flatten_window(self.raw(), start_ns, end_ns)

    def __len__(self) -> int:
        return self._sealed_count + len(self._open)

    def __iter__(self) -> Iterator[Record]:
        return iter(flatten_window(self.raw(), -(2**63), 2**63))

    @property
    def bytes(self) -> int:
        return self._sealed_bytes + self._open_bytes

    def first_t_ns(self) -> Optional[int]:
        if self._sealed:
            return self._sealed[0][2]
        return self._open[0][0] if self._open else None

    def span_seconds(self) -> float:
        first = self.first_t_ns()
        if first is None or self.last_t_ns is None:
            return 0.0
        return (self.last_t_ns - first) / 1e9


def flatten_window(segments: List[Tuple[Record, ...]], start_ns: int, end_ns: int) -> List[Record]:
    """Flatten raw segments, sort by time and keep ``start_ns <= t <= end_ns``."""
    recs = [r for seg in segments for r in seg]
    # nearly sorted already (only out-of-order arrivals across segments move), so this is fast
    recs.sort(key=lambda r: r[0])
    lo = bisect.bisect_left(recs, (start_ns,))
    hi = bisect.bisect_left(recs, (end_ns + 1,))
    return recs[lo:hi]


def iter_window(segments: List[Tuple[Record, ...]], start_ns: int, end_ns: int) -> Iterator[Record]:
    """Stream records in time order without building one big list (keeps GC passes short).

    Falls back to a full sort only if segments overlap in time (out-of-order arrivals).
    """
    ordered = all(segments[i][-1][0] <= segments[i + 1][0][0] for i in range(len(segments) - 1) if segments[i] and segments[i + 1])
    if not ordered:
        yield from flatten_window(segments, start_ns, end_ns)
        return
    for seg in segments:
        if not seg or seg[-1][0] < start_ns:
            continue
        if seg[0][0] > end_ns:
            break
        for r in seg:
            if start_ns <= r[0] <= end_ns:
                yield r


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

    def raw(self) -> Dict[str, List[Tuple[Record, ...]]]:
        return {name: buf.raw() for name, buf in self.channels.items()}

    def snapshot(self, start_ns: int, end_ns: int) -> Dict[str, List[Record]]:
        return {name: buf.snapshot(start_ns, end_ns) for name, buf in self.channels.items()}

    def stats(self) -> List[Tuple[str, int, int, float]]:
        return [(n, len(b), b.bytes, b.span_seconds()) for n, b in self.channels.items()]
