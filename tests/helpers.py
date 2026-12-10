"""Shared helpers for the tests."""

from robot_blackbox import BlackBox

T0 = 1_760_000_000.0  # seconds


def make_bb(tmp_path, **kw):
    kw.setdefault("background", False)
    kw.setdefault("auto_tick", False)
    kw.setdefault("pre_seconds", 2)
    kw.setdefault("post_seconds", 1)
    return BlackBox(robot={"id": "r1", "model": "test"}, out_dir=tmp_path / "inc", **kw)


def run_collision(bb, n=500, hz=100, spike_at=300):
    for i in range(n):
        t = T0 + i / hz
        f = 200.0 if i == spike_at else 1.0
        bb.log("/wrench", {"force": [f, 0.0, 0.0]}, t=t)
        bb.log("/joints", {"effort": [i * 0.01, 2.0]}, t=t)
    return bb.close()
