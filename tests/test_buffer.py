

from helpers import T0, make_bb, run_collision  # noqa: F401

from robot_blackbox.buffer import ChannelBuffer
from robot_blackbox.buffer import make_record as Record


def test_ring_buffer_evicts_by_time():
    buf = ChannelBuffer("c", max_seconds=1.0, max_bytes=10**9)
    for i in range(1000):
        buf.append(Record(int(i * 1e7), b"x"))  # 100 Hz for 10 s
    # whole segments are evicted: at most a quarter window of extra history
    assert 1.0 <= buf.span_seconds() <= 1.26
    assert len(buf.snapshot(int(9e9), int(10e9))) == 100


def test_slow_channel_ages_out():
    buf = ChannelBuffer("c", max_seconds=10.0, max_bytes=10**9)
    for i in range(600):
        buf.append(Record(int(i * 1e9), b"x"))  # 1 Hz for 10 minutes
    assert buf.span_seconds() <= 12.6


def test_ring_buffer_evicts_by_memory():
    buf = ChannelBuffer("c", max_seconds=100, max_bytes=1000)
    for i in range(100):
        buf.append(Record(i, b"x" * 100))
    assert buf.bytes <= 1000
    assert buf.dropped_messages > 0


def test_out_of_order_messages_are_sorted():
    buf = ChannelBuffer("c", max_seconds=100, max_bytes=10**9)
    for t in (1, 3, 2, 5, 4):
        buf.append(Record(t, b"x"))
    assert [r[0] for r in buf] == [1, 2, 3, 4, 5]


def test_bytes_accounting_and_budget_split():
    from robot_blackbox.buffer import RECORD_OVERHEAD, BufferSet

    buf = ChannelBuffer("c", max_seconds=100, max_bytes=10**9)
    for i in range(600):  # crosses two segment seals
        buf.append(Record(i, b"x" * 10))
    assert buf.bytes == 600 * (10 + RECORD_OVERHEAD)
    assert len(buf) == 600
    bs = BufferSet(max_seconds=10, max_bytes_total=4 * 2**20)
    bs.get("a")
    bs.get("b")
    assert bs.channels["a"].max_bytes == bs.channels["b"].max_bytes == 2 * 2**20


def test_window_edges_are_inclusive_across_segments():
    from robot_blackbox.buffer import iter_window

    buf = ChannelBuffer("c", max_seconds=1000, max_bytes=10**9)
    for i in range(1000):
        buf.append(Record(i * 10, b"x"))
    segs = buf.raw()
    assert len(segs) > 3
    got = [r[0] for r in iter_window(segs, 2560, 5120)]  # both edges sit on segment boundaries
    assert got == list(range(2560, 5121, 10))
    got = [r[0] for r in iter_window(segs, 2550, 5110)]  # start = last of a segment, end = last of the next
    assert got == list(range(2550, 5111, 10))


def test_out_of_order_across_segments_still_sorted():
    from robot_blackbox.buffer import iter_window

    buf = ChannelBuffer("c", max_seconds=1000, max_bytes=10**9)
    for i in range(600):
        buf.append(Record(i * 10, b"x"))
    buf.append(Record(1000, b"late"))  # belongs inside an already sealed segment
    out = [r[0] for r in iter_window(buf.raw(), 0, 10**9)]
    assert out == sorted(out) and len(out) == 601
    assert buf.last_t_ns == 5990  # a late message never moves "now" backwards


def test_memory_cap_on_tiny_budget_keeps_newest():
    buf = ChannelBuffer("c", max_seconds=100, max_bytes=500)
    for i in range(20):
        buf.append(Record(i, b"y" * 50))
    kept = [r[0] for r in buf]
    assert kept == list(range(20 - len(kept), 20)) and buf.bytes <= 500 and buf.dropped_messages == 20 - len(kept)
