"""Performance validation: log() latency, throughput, memory accounting, soak.

Run directly to print JSON, or through ``run_all.py``. Every benchmark runs the
real ``BlackBox`` with a background writer, the same way it runs on a robot.
"""

from __future__ import annotations

import gc
import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

import psutil

T0 = 1_765_000_000.0
JOINT7 = {"name": [f"joint_{j}" for j in range(7)], "position": [0.1] * 7, "velocity": [0.2] * 7, "effort": [1.5] * 7}
SIZES = {
    "small (wrench, ~60 B)": {"force": [1.0, 2.0, 3.0], "torque": [0.1, 0.2, 0.3]},
    "medium (7-DoF JointState, ~200 B)": JOINT7,
    "large (512-float array, ~3 KB)": {"scan": [round(random.random(), 4) for _ in range(512)]},
}


def _pcts(lat_ns: List[int]) -> Dict[str, float]:
    lat_ns = sorted(lat_ns)
    n = len(lat_ns)

    def q(p: float) -> float:
        return lat_ns[min(n - 1, int(n * p))] / 1e3

    return {"p50_us": q(0.5), "p99_us": q(0.99), "p99_9_us": q(0.999), "p99_99_us": q(0.9999),
            "max_ms": lat_ns[-1] / 1e6, "calls": n}


def throughput_matrix(seconds_of_data: float = 20.0) -> List[Dict[str, Any]]:
    from robot_blackbox import BlackBox

    rows = []
    for label, msg in SIZES.items():
        for channels in (1, 10, 50):
            with tempfile.TemporaryDirectory() as d:
                bb = BlackBox(out_dir=d, auto_tick=False, pre_seconds=20, post_seconds=5, reports=False)
                rate = 1000 if channels <= 10 else 200
                n = int(seconds_of_data * rate)
                names = [f"/ch{c}" for c in range(channels)]
                lat = []
                start = time.perf_counter()
                for i in range(n):
                    t = T0 + i / rate
                    for ch in names:
                        s = time.perf_counter_ns()
                        bb.log(ch, msg, t=t)
                        lat.append(time.perf_counter_ns() - s)
                el = time.perf_counter() - start
                bb.close()
                p = _pcts(lat)
                rows.append({"message": label, "channels": channels, "rate_hz_per_channel": rate,
                             "msgs_per_s": round(len(lat) / el), "p50_us": round(p["p50_us"], 1),
                             "p99_us": round(p["p99_us"], 1)})
    return rows


def latency_under_incidents(seconds: int = 60, channels: int = 10, rate: int = 1000,
                            incident_every_s: int = 10, reports: Any = True) -> Dict[str, Any]:
    """The control-loop question: how long can log() block while incidents are being saved?"""
    from robot_blackbox import BlackBox, Threshold

    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, auto_tick=False, background=True, pre_seconds=20, post_seconds=5, reports=reports)
        bb.add_trigger(Threshold("t", "/ch0", field="v", op=">", value=0.5, cooldown=0))
        lat: List[int] = []
        period = incident_every_s * rate
        for i in range(seconds * rate):
            t = T0 + i / rate
            for c in range(channels):
                msg = {"v": 1.0 if (c == 0 and i % period == period // 2) else 0.0, **JOINT7}
                s = time.perf_counter_ns()
                bb.log(f"/ch{c}", msg, t=t)
                lat.append(time.perf_counter_ns() - s)
        bb.close()
        out = _pcts(lat)
        out["stalls_over_2ms_per_min"] = sum(1 for x in lat if x > 2e6) / (seconds / 60)
        out["stalls_over_5ms_per_min"] = sum(1 for x in lat if x > 5e6) / (seconds / 60)
        out["incidents"] = len(bb.incidents)
        out["setup"] = (f"{channels} channels x {rate} Hz, 7-DoF JointState messages, 20 s + 5 s window, "
                        f"an incident every {incident_every_s} s, {seconds} s run")
        return out


def machine_noise(calls: int = 600_000) -> Dict[str, Any]:
    """Same loop doing only json.dumps: shows how noisy the host itself is."""
    lat = []
    for _ in range(calls):
        s = time.perf_counter_ns()
        json.dumps({"v": 0.0, **JOINT7})
        lat.append(time.perf_counter_ns() - s)
    out = _pcts(lat)
    out["stalls_over_2ms_per_min_equiv"] = sum(1 for x in lat if x > 2e6) / (calls / 600_000)
    return out


def memory_accounting(cap_mb: int = 64, seconds: int = 120, channels: int = 10, rate: int = 1000) -> Dict[str, Any]:
    """Does max_memory_mb hold in real process memory? Runs in a fresh process so earlier tests can't hide growth."""
    if os.environ.get("RBB_MEM_CHILD") != "1":
        import subprocess

        code = (f"import sys, json; sys.path.insert(0, {str(Path(__file__).parent)!r}); import perf; "
                f"print(json.dumps(perf.memory_accounting({cap_mb}, {seconds}, {channels}, {rate})))")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env={**os.environ, "RBB_MEM_CHILD": "1"}, timeout=3600)
        return json.loads(r.stdout.strip().splitlines()[-1])
    return _memory_accounting(cap_mb, seconds, channels, rate)


def _memory_accounting(cap_mb: int, seconds: int, channels: int, rate: int) -> Dict[str, Any]:
    from robot_blackbox import BlackBox

    gc.collect()
    proc = psutil.Process(os.getpid())
    base = proc.memory_info().rss
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, auto_tick=False, pre_seconds=60, post_seconds=5, max_memory_mb=cap_mb, reports=False)
        peak = 0
        for i in range(seconds * rate):
            t = T0 + i / rate
            for c in range(channels):
                bb.log(f"/ch{c}", JOINT7, t=t)
            if i % 5000 == 0:
                peak = max(peak, proc.memory_info().rss - base)
        st = bb.status()
        accounted = sum(ch["bytes"] for ch in st["channels"].values())
        held_s = min(ch["seconds"] for ch in st["channels"].values())
        dropped = sum(b.dropped_messages for b in bb.buffers.channels.values())
        gc.collect()
        peak = max(peak, proc.memory_info().rss - base)
        bb.close()
    return {"cap_mb": cap_mb, "accounted_mb": round(accounted / 2**20, 1), "rss_growth_mb": round(peak / 2**20, 1),
            "rss_over_cap": round(peak / (cap_mb * 2**20), 2), "seconds_held": held_s,
            "dropped_by_cap": dropped, "setup": f"{channels} ch x {rate} Hz JointState for {seconds} s, 60 s requested"}


def soak(sim_minutes: int = 30, channels: int = 8, rate: int = 500, incident_every_s: int = 60) -> Dict[str, Any]:
    """Long run: memory must stay flat, every incident written, chain intact."""
    from robot_blackbox import BlackBox, Threshold
    from robot_blackbox.cli import main as cli

    proc = psutil.Process(os.getpid())
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, auto_tick=False, pre_seconds=20, post_seconds=5, reports=False)
        bb.add_trigger(Threshold("t", "/ch0", field="v", op=">", value=0.5, cooldown=0))
        rss = []
        period = incident_every_s * rate
        start = time.perf_counter()
        for i in range(sim_minutes * 60 * rate):
            t = T0 + i / rate
            for c in range(channels):
                bb.log(f"/ch{c}", {"v": 1.0 if (c == 0 and i % period == period // 2) else 0.0, **JOINT7}, t=t)
            if i % (60 * rate) == 0:
                # data is simulated ~30x faster than real time; let the writer catch up the way
                # a minute of real time would, so the test measures leaks rather than backlog
                bb.wait_until_written()
                rss.append(round(proc.memory_info().rss / 2**20, 1))
        bb.close()
        wall = time.perf_counter() - start
        devnull = open(os.devnull, "w")
        old = sys.stdout
        sys.stdout = devnull
        try:
            verify = cli(["verify", d])
        finally:
            sys.stdout = old
            devnull.close()
        expected = sim_minutes * 60 // incident_every_s
        return {"simulated_minutes": sim_minutes, "messages": sim_minutes * 60 * rate * channels,
                "wall_s": round(wall, 1), "incidents_expected": expected, "incidents_written": len(bb.incidents),
                "write_errors": bb.write_errors, "verify_exit_code": verify,
                "rss_mb_per_minute": rss, "rss_growth_after_warmup_mb": round(max(rss[2:]) - rss[2], 1) if len(rss) > 3 else None}


def run_all(quick: bool = False) -> Dict[str, Any]:
    print("  throughput matrix ...", flush=True)
    res: Dict[str, Any] = {"throughput": throughput_matrix(5 if quick else 20)}
    print("  latency under incidents ...", flush=True)
    res["latency_under_incidents"] = latency_under_incidents(seconds=20 if quick else 60)
    print("  machine noise ...", flush=True)
    res["machine_noise"] = machine_noise(200_000 if quick else 600_000)
    print("  memory ...", flush=True)
    res["memory"] = memory_accounting(seconds=40 if quick else 120)
    print("  soak ...", flush=True)
    res["soak"] = soak(sim_minutes=5 if quick else 30)
    res["host"] = {"cpus": os.cpu_count(), "python": sys.version.split()[0]}
    return res


if __name__ == "__main__":
    print(json.dumps(run_all(quick="--quick" in sys.argv), indent=2))
