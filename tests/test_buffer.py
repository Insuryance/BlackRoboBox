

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
