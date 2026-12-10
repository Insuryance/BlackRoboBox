"""Robustness validation: crashes, disk failures, tampering, hostile input, threads, file validity."""

from __future__ import annotations

import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List

T0 = 1_765_000_000.0


def _quiet_cli(args: List[str]) -> int:
    from robot_blackbox.cli import main as cli

    with redirect_stdout(io.StringIO()):
        return cli(args)


def _make_incidents(out: Path, n: int, key: Any = None, rate: int = 200) -> List[Path]:
    from robot_blackbox import BlackBox, Threshold

    bb = BlackBox(robot={"id": "r1"}, out_dir=out, pre_seconds=2, post_seconds=1, background=False,
                  auto_tick=False, reports=False, signing_key=key)
    bb.add_trigger(Threshold("c", "/w", field="f", op=">", value=50, cooldown=0))
    for i in range(int((n * 4 + 2) * rate)):
        t = T0 + i / rate
        bb.log("/w", {"f": 99.0 if (i % (4 * rate) == 3 * rate) else 1.0, "i": i}, t=t)
        bb.log("/j", {"q": [math.sin(i / 50), math.cos(i / 50)]}, t=t)
    return bb.close()


# ------------------------------------------------------------------ crashes


CRASH_CHILD = textwrap.dedent('''
    import os, sys
    import robot_blackbox.bundle as B
    from robot_blackbox import BlackBox
    where = sys.argv[2]
    if where == "mid_write":
        B.sha256_file = lambda p: os._exit(9)          # power loss right after the MCAP is written
    elif where == "before_rename":
        _orig_replace = os.replace
        def _crash_on_rename(a, b):
            if ".tmp-" in str(a) and "chain" not in str(a):
                os._exit(9)                                # power loss after the journal entry, before the rename
            return _orig_replace(a, b)
        B.os.replace = _crash_on_rename
    elif where == "before_chain":
        _orig = B._write_chain
        B._write_chain = lambda d, c: _orig(d, c) if "pending" in c else os._exit(9)  # power loss after the rename, before the chain head moves
    bb = BlackBox(out_dir=sys.argv[1], pre_seconds=2, post_seconds=1, background=False, auto_tick=False, reports=False)
    for i in range(600):
        bb.log("/x", {"v": i}, t=1765000000 + i / 100)
    bb.trigger("crash_test", t=1765000000 + 5.99)
    bb.tick(1765000000 + 7.5)
    bb.close()
''')


def crash_recovery() -> Dict[str, Any]:
    from robot_blackbox.bundle import find_bundles, find_partial

    res = {}
    for where in ("mid_write", "before_rename", "before_chain"):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "inc"
            _make_incidents(out, 2)                         # history before the crash
            code = subprocess.run([sys.executable, "-c", CRASH_CHILD, str(out), where]).returncode
            visible = len(find_bundles(out))
            partial = len(find_partial(out))
            _make_incidents(out, 1)                         # robot reboots and records again
            ok = _quiet_cli(["verify", str(out)]) == 0
            res[where] = {"child_exit_code": code, "bundles_visible_after_crash": visible,
                          "hidden_partial_folders": partial, "chain_valid_after_restart": ok,
                          "bundles_after_restart": len(find_bundles(out))}
    return res


def disk_failure() -> Dict[str, Any]:
    import robot_blackbox.bundle as B
    from robot_blackbox import BlackBox

    real = B.sha256_file
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, pre_seconds=2, post_seconds=1, background=True, auto_tick=False, reports=False)
        raised = False
        try:
            B.sha256_file = lambda p: (_ for _ in ()).throw(OSError(28, "No space left on device"))
            for i in range(1000):
                bb.log("/x", {"v": i}, t=T0 + i / 100)
                if i in (300, 700):
                    bb.trigger("disk_full", t=T0 + i / 100)
            bb.flush()
            errors_while_full = bb.write_errors
            B.sha256_file = real
            for i in range(1000, 1600):
                bb.log("/x", {"v": i}, t=T0 + i / 100)
            bb.trigger("after_space_freed", t=T0 + 15.99)
            bb.close()
        except Exception:
            raised = True
        finally:
            B.sha256_file = real
        leftovers = len(list(Path(d).glob(".tmp-*")))
        return {"log_raised": raised, "write_errors_while_full": errors_while_full,
                "incidents_after_space_freed": len(bb.incidents), "temp_folders_left": leftovers}


# ------------------------------------------------------------------ tampering


def tamper_fuzz(byte_flips: int = 400, field_edits: int = 300, seed: int = 7) -> Dict[str, Any]:
    from robot_blackbox.signing import generate_keypair

    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as d:
        key, pub = generate_keypair(Path(d) / "k.pem")
        pristine = Path(d) / "pristine"
        _make_incidents(pristine, 12, key=str(key))
        work = Path(d) / "work"

        def fresh() -> List[Path]:
            shutil.rmtree(work, ignore_errors=True)
            shutil.copytree(pristine, work)
            return sorted(p for p in work.iterdir() if p.is_dir())

        baseline_ok = _quiet_cli(["verify", str(pristine), "--pubkey", str(pub)]) == 0

        # 1) random byte flips / truncation / appends on recordings
        detected = 0
        b = fresh()
        for _k in range(byte_flips):
            target = rng.choice(b) / "recording.mcap"
            data = bytearray(target.read_bytes())
            orig = bytes(data)
            mode = rng.choice(["flip", "flip", "flip", "truncate", "append"])
            if mode == "flip":
                pos = rng.randrange(len(data))
                data[pos] ^= 1 << rng.randrange(8)
            elif mode == "truncate":
                data = data[: rng.randrange(len(data))]
            else:
                data += bytes(rng.randrange(256) for _ in range(rng.randint(1, 64)))
            target.write_bytes(bytes(data))
            if _quiet_cli(["verify", str(target.parent), "--pubkey", str(pub)]) != 0:
                detected += 1
            target.write_bytes(orig)
        flips = {"attempts": byte_flips, "detected": detected}

        # 2) random edits to manifest fields (signed)
        detected = 0
        for _k in range(field_edits):
            folder = rng.choice(b)
            mp = folder / "incident.json"
            orig = mp.read_text(encoding="utf-8")
            m = json.loads(orig)
            path = _random_leaf(m, rng, exclude={"signature"})
            _mutate(m, path, rng)
            mp.write_text(json.dumps(m, indent=2), encoding="utf-8")
            if _quiet_cli(["verify", str(folder), "--pubkey", str(pub)]) != 0:
                detected += 1
            mp.write_text(orig, encoding="utf-8")
        edits = {"attempts": field_edits, "detected": detected}

        # 3) deleting one incident from the middle of the history
        detected = 0
        trials = 10
        for _k in range(trials):
            b = fresh()
            shutil.rmtree(b[rng.randrange(1, len(b) - 1)])
            detected += int(_quiet_cli(["verify", str(work), "--pubkey", str(pub)]) != 0)
        deletions = {"attempts": trials, "detected": detected}

        # 4) re-signing a forged bundle with another key
        b = fresh()
        evil, _ = generate_keypair(Path(d) / "evil.pem")
        from robot_blackbox.bundle import load_manifest
        from robot_blackbox.signing import load_private_key, sign_manifest

        m = load_manifest(b[3])
        m["severity"] = "info"
        m.pop("signature")
        sign_manifest(m, load_private_key(evil))
        (b[3] / "incident.json").write_text(json.dumps(m), encoding="utf-8")
        forged_selfkey = _quiet_cli(["verify", str(b[3])]) != 0
        forged_pinned = _quiet_cli(["verify", str(b[3]), "--pubkey", str(pub)]) != 0

        # 5) a bundle copied in from another robot's history
        b = fresh()
        other = Path(d) / "other"
        ob = _make_incidents(other, 3, key=str(key))
        shutil.copytree(ob[1], work / (ob[1].name + "_x"))
        swapped = _quiet_cli(["verify", str(work), "--pubkey", str(pub)]) != 0

        return {"baseline_verifies": baseline_ok, "recording_corruption": flips, "manifest_edits": edits,
                "deleted_incident": deletions,
                "forged_with_other_key": {"caught_with_self_reported_key": forged_selfkey,
                                          "caught_with_pinned_key": forged_pinned},
                "foreign_bundle_inserted_caught": swapped}


def _random_leaf(obj: Any, rng: random.Random, exclude: set, path=()) -> tuple:
    if isinstance(obj, dict):
        keys = [k for k in obj if not (not path and k in exclude)]
        if not keys:
            return path
        k = rng.choice(keys)
        return _random_leaf(obj[k], rng, exclude, path + (k,))
    if isinstance(obj, list) and obj:
        i = rng.randrange(len(obj))
        return _random_leaf(obj[i], rng, exclude, path + (i,))
    return path


def _mutate(obj: Any, path: tuple, rng: random.Random) -> None:
    parent = obj
    for p in path[:-1]:
        parent = parent[p]
    if not path:
        return
    v = parent[path[-1]]
    if isinstance(v, bool):
        parent[path[-1]] = not v
    elif isinstance(v, (int, float)):
        parent[path[-1]] = v + rng.choice([1, -1, 1000])
    elif isinstance(v, str):
        parent[path[-1]] = v + "x" if v else "x"
    elif v is None:
        parent[path[-1]] = "x"
    else:
        parent[path[-1]] = "x"


# ------------------------------------------------------------------ hostile input


def input_fuzz(examples: int = 3000, seed: int = 11) -> Dict[str, Any]:
    from robot_blackbox import BlackBox, Custom, Delta, Equals, Threshold
    from robot_blackbox.bundle import iter_messages

    rng = random.Random(seed)

    class Weird:
        def __repr__(self):
            return "<weird>"

    class ArrayLike:
        def tolist(self):
            return [1.5, float("nan")]

    def value(depth=0):
        choices = ["int", "float", "nan", "inf", "str", "bytes", "none", "bool", "bigint", "weird", "array"]
        if depth < 3:
            choices += ["dict", "list", "list"]
        c = rng.choice(choices)
        if c == "int":
            return rng.randint(-10**6, 10**6)
        if c == "float":
            return rng.uniform(-1e6, 1e6)
        if c == "nan":
            return float("nan")
        if c == "inf":
            return rng.choice([float("inf"), float("-inf")])
        if c == "str":
            return "".join(rng.choice("abcé中\U0001f916\x00\n\"'\\") for _ in range(rng.randint(0, 12)))
        if c == "bytes":
            return bytes(rng.randrange(256) for _ in range(rng.randint(0, 8)))
        if c == "none":
            return None
        if c == "bool":
            return rng.random() < 0.5
        if c == "bigint":
            return rng.randint(-(10**40), 10**40)
        if c == "weird":
            return Weird()
        if c == "array":
            return ArrayLike()
        if c == "dict":
            return {rng.choice(["force", "v", "x", "a.b", "", "é"]): value(depth + 1) for _ in range(rng.randint(0, 4))}
        return [value(depth + 1) for _ in range(rng.randint(0, 5))]

    errors = []
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, pre_seconds=2, post_seconds=0.5, background=False, auto_tick=False, reports="inline")
        bb.add_trigger(Threshold("th", "/f", field="force", reduce="norm", op=">", value=10, cooldown=0.5))
        bb.add_trigger(Equals("eq", "/f", field="v", value=True, cooldown=0.5))
        bb.add_trigger(Delta("de", "/f", field="x", max_change=5, cooldown=0.5))
        bb.add_trigger(Custom("cu", "/f", fn=lambda m: isinstance(m, dict) and m.get("v") is None, cooldown=0.5))
        for i in range(examples):
            try:
                bb.log(rng.choice(["/f", "/g", "/é", "", "/a b"]), value(), t=T0 + i / 100)
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))
        bb.close()
        readable = 0
        for inc in bb.incidents:
            list(iter_messages(inc))
            readable += int((inc / "report.html").exists())
        verify = _quiet_cli(["verify", d])
    return {"messages": examples, "exceptions_from_log": len(errors), "first_errors": errors[:3],
            "incidents": len(bb.incidents), "incidents_with_report": readable, "verify_exit_code": verify}


# ------------------------------------------------------------------ threads


def concurrency(threads: int = 8, per_thread: int = 30_000) -> Dict[str, Any]:
    from robot_blackbox import BlackBox, Threshold

    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, pre_seconds=5, post_seconds=0.5, background=True, auto_tick=True, reports=False,
                      max_memory_mb=512)
        bb.add_trigger(Threshold("spike", "/t0", field="v", op=">", value=0.5, cooldown=1.0))
        errors: List[str] = []
        start = threading.Barrier(threads + 1)

        def worker(k: int) -> None:
            start.wait()
            try:
                for i in range(per_thread):
                    bb.log(f"/t{k}", {"v": 1.0 if (k == 0 and i % 5000 == 4000) else 0.0, "i": i})
                    if k == 1 and i % 7000 == 0:
                        bb.trigger("from_thread", message="manual trigger from another thread")
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

        ts = [threading.Thread(target=worker, args=(k,)) for k in range(threads)]
        for t in ts:
            t.start()
        start.wait()
        for t in ts:
            t.join()
        totals = {n: b.total_messages for n, b in bb.buffers.channels.items()}
        bb.close()
        verify = _quiet_cli(["verify", d])
        return {"threads": threads, "messages_per_thread": per_thread, "exceptions": len(errors),
                "all_messages_counted": all(v == per_thread for v in totals.values()) and len(totals) == threads,
                "incidents": len(bb.incidents), "write_errors": bb.write_errors, "verify_exit_code": verify}


def incident_storm(seconds: int = 120, rate: int = 1000, channels: int = 10) -> Dict[str, Any]:
    """A trigger firing as often as it can, simulated faster than real time: memory must stay bounded."""
    import psutil

    from robot_blackbox import BlackBox, Threshold

    proc = psutil.Process()
    msg = {"position": [0.1] * 7, "velocity": [0.2] * 7, "effort": [1.5] * 7}
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(out_dir=d, auto_tick=False, pre_seconds=20, post_seconds=1, reports=False, max_pending=4)
        bb.add_trigger(Threshold("storm", "/ch0", field="v", op=">", value=0.5, cooldown=0, repeat_every=0.001))
        base = proc.memory_info().rss
        peak = 0
        for i in range(seconds * rate):
            t = T0 + i / rate
            for c in range(channels):
                bb.log(f"/ch{c}", {"v": 1.0 if c == 0 else 0.0, **msg}, t=t)
            if i % 2000 == 0:
                peak = max(peak, proc.memory_info().rss - base)
        st = bb.status()
        bb.close()
        return {"simulated_s": seconds, "incidents_written": len(bb.incidents), "incidents_dropped": st["incidents_dropped"],
                "peak_rss_growth_mb": round(peak / 2**20, 1), "verify_exit_code": _quiet_cli(["verify", d])}


# ------------------------------------------------------------------ files


def mcap_validity(folders: List[Path]) -> Dict[str, Any]:
    from mcap.reader import make_reader

    from robot_blackbox.bundle import load_manifest

    ok = 0
    problems = []
    total_msgs = 0
    for f in folders:
        try:
            m = load_manifest(f)
            with open(f / "recording.mcap", "rb") as fh:
                reader = make_reader(fh, validate_crcs=True)
                summary = reader.get_summary()
                counts: Dict[str, int] = {}
                for _s, ch, _msg in reader.iter_messages():
                    counts[ch.topic] = counts.get(ch.topic, 0) + 1
                meta = {mm.name for mm in reader.iter_metadata()}
            expected = {c["name"]: c["messages"] for c in m["channels"]}
            assert summary is not None and summary.statistics is not None, "missing summary/index"
            assert counts == expected, f"message counts differ: {counts} vs {expected}"
            assert "incident" in meta
            ok += 1
            total_msgs += sum(counts.values())
        except Exception as e:  # noqa: BLE001
            problems.append(f"{f.name}: {e!r}")
    return {"files": len(folders), "valid": ok, "messages_checked": total_msgs, "problems": problems[:5]}


def schema_validity(folders: List[Path]) -> Dict[str, Any]:
    import jsonschema

    from robot_blackbox.bundle import load_manifest

    schema = json.loads((Path(__file__).parents[1] / "schema" / "incident-0.1.schema.json").read_text(encoding="utf-8"))
    bad = []
    for f in folders:
        try:
            jsonschema.validate(load_manifest(f), schema)
        except jsonschema.ValidationError as e:
            bad.append(f"{f.name}: {e.message}")
    return {"manifests": len(folders), "valid": len(folders) - len(bad), "problems": bad[:5]}


def python_versions() -> Dict[str, Any]:
    """Run the unit tests under every Python that uv can provide here."""
    root = Path(__file__).parents[1]
    out: Dict[str, Any] = {}
    uv = shutil.which("uv")
    if not uv:
        return {"skipped": "uv not installed"}
    for v in ("3.9", "3.10", "3.11", "3.12", "3.13"):
        env_dir = Path(tempfile.gettempdir()) / f"rbb-py{v}"
        try:
            if not (env_dir / "bin" / "python").exists():
                subprocess.run([uv, "venv", "-q", "-p", v, str(env_dir)], check=True, capture_output=True, timeout=600)
            env = {**os.environ, "VIRTUAL_ENV": str(env_dir)}
            subprocess.run([uv, "pip", "install", "-q", "-e", f"{root}[dev]"], check=True, capture_output=True,
                           env=env, timeout=600)
            r = subprocess.run([str(env_dir / "bin" / "python"), "-m", "pytest", "-q", str(root / "tests")],
                               capture_output=True, text=True, timeout=900)
            last = [line for line in r.stdout.splitlines() if line.strip()][-1] if r.stdout.strip() else r.stderr[-200:]
            out[v] = {"exit_code": r.returncode, "summary": last}
        except Exception as e:  # noqa: BLE001
            out[v] = {"exit_code": None, "summary": f"could not set up: {str(e)[:120]}"}
    return out


def run_all(sample_bundles: List[Path] = ()) -> Dict[str, Any]:
    res: Dict[str, Any] = {}
    print("  crash recovery ...", flush=True)
    res["crash_recovery"] = crash_recovery()
    print("  disk failure ...", flush=True)
    res["disk_failure"] = disk_failure()
    print("  tamper fuzz ...", flush=True)
    res["tamper"] = tamper_fuzz()
    print("  input fuzz ...", flush=True)
    res["input_fuzz"] = input_fuzz()
    print("  concurrency ...", flush=True)
    res["concurrency"] = concurrency()
    print("  incident storm ...", flush=True)
    res["incident_storm"] = incident_storm()
    if sample_bundles:
        print("  file validity ...", flush=True)
        res["mcap_validity"] = mcap_validity(list(sample_bundles))
        res["schema_validity"] = schema_validity(list(sample_bundles))
    print("  python versions ...", flush=True)
    res["python_versions"] = python_versions()
    return res


if __name__ == "__main__":
    print(json.dumps(run_all(), indent=2, default=str))
