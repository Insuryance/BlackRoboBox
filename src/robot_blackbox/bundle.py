"""Write and read incident bundles.

An incident bundle is a folder::

    20261210T031502Z_collision_3f9a1c/
      recording.mcap   # every buffered channel, pre + post window (open in Foxglove, PlotJuggler, ...)
      incident.json    # manifest in the open incident schema, hashed and (optionally) signed
      report.html      # human-readable report with plots
      report.md        # paste-able summary for tickets

The manifest pins the recording with a SHA-256 hash and links to the previous
incident on the same robot (a hash chain), so edits and deletions are detectable.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from mcap.reader import make_reader
from mcap.writer import CompressionType, Writer

from . import __version__
from .buffer import Record, iter_window
from .signing import manifest_digest, sha256_file, sign_manifest

SCHEMA_VERSION = "0.1"
SCHEMA_URL = "https://github.com/Insuryance/BlackRoboBox/blob/main/schema/incident-0.1.schema.json"
CHAIN_FILE = ".rbb-chain.json"
MANIFEST = "incident.json"
RECORDING = "recording.mcap"

_JSON_SCHEMA = json.dumps({"type": "object"}).encode()


def iso(t_ns: int) -> str:
    return datetime.fromtimestamp(t_ns / 1e9, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_incident_id(t_ns: int, name: str) -> str:
    stamp = datetime.fromtimestamp(t_ns / 1e9, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in name)[:40]
    return f"{stamp}_{safe}_{secrets.token_hex(3)}"


def _read_chain(out_dir: Path) -> Dict[str, Any]:
    """Current head of the hash chain, recovering from a crash mid-commit.

    Commit order for a bundle: write it into ``.tmp-<id>``, record it as ``pending``
    in the chain file, rename the folder, then make it the new head. Whatever step a
    crash interrupts, the next write either rolls the pending bundle forward or
    discards it, so the chain never silently breaks.
    """
    p = out_dir / CHAIN_FILE
    chain: Dict[str, Any] = {"sequence": 0, "last_manifest_sha256": None}
    if p.exists():
        try:
            chain = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            chain = _rebuild_chain(out_dir)
    else:
        chain = _rebuild_chain(out_dir)
    pend = chain.pop("pending", None)
    if pend:
        final, tmp = out_dir / pend["name"], out_dir / f".tmp-{pend['name']}"
        if not final.exists() and tmp.exists() and (tmp / MANIFEST).exists():
            os.replace(tmp, final)  # roll forward: the bundle was complete when we crashed
        if final.exists():
            chain = {"sequence": pend["sequence"], "last_manifest_sha256": pend["manifest_sha256"]}
        _write_chain(out_dir, chain)
    return chain


def _rebuild_chain(out_dir: Path) -> Dict[str, Any]:
    """No (readable) chain file: continue from the newest bundle on disk."""
    chain: Dict[str, Any] = {"sequence": 0, "last_manifest_sha256": None}
    for b in find_bundles(out_dir):
        try:
            m = load_manifest(b)
        except (OSError, ValueError):
            continue
        seq = m.get("chain", {}).get("sequence", 0)
        if seq > chain["sequence"]:
            chain = {"sequence": seq, "last_manifest_sha256": manifest_digest(m)}
    return chain


def _write_chain(out_dir: Path, chain: Dict[str, Any]) -> None:
    tmp = out_dir / (CHAIN_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(chain, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, out_dir / CHAIN_FILE)


@dataclass
class PendingIncident:
    """Everything the writer needs, captured at finalize time."""

    incident_id: str
    events: List[Dict[str, Any]]
    window: Dict[str, Any]
    robot: Dict[str, Any]
    context: Dict[str, Any]
    snapshot: Dict[str, List[Tuple[Record, ...]]]  # raw buffer segments per channel
    encodings: Dict[str, str]
    dropped: Dict[str, int]
    recorder_stats: Optional[Dict[str, Any]] = None


def write_bundle(inc: PendingIncident, out_dir: Path, signing_key: Any = None,
                 make_reports: Any = True, compression: str = "zstd") -> Path:
    """Write one incident bundle atomically. On any error the half-written temp folder is removed."""
    out_dir = Path(out_dir)
    tmp = out_dir / f".tmp-{inc.incident_id}"
    try:
        return _write_bundle(inc, out_dir, signing_key, make_reports, compression)
    except BaseException:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _write_bundle(
    inc: PendingIncident,
    out_dir: Path,
    signing_key: Any = None,
    make_reports: Any = True,
    compression: str = "zstd",
) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # the raw buffer segments are trimmed to the capture window while writing (off the control loop)
    w0, w1 = inc.window["start_ns"], inc.window["end_ns"]
    # Write into a hidden temp folder and rename at the end: a crash or power loss
    # mid-write never leaves a half bundle that looks real.
    final = out_dir / inc.incident_id
    folder = out_dir / f".tmp-{inc.incident_id}"
    folder.mkdir(parents=True, exist_ok=False)
    rec_path = folder / RECORDING

    comp = {"zstd": CompressionType.ZSTD, "lz4": CompressionType.LZ4, "none": CompressionType.NONE}.get(
        compression, CompressionType.ZSTD
    )
    channels_meta = []
    with open(rec_path, "wb") as f:
        try:
            writer = Writer(f, compression=comp, chunk_size=256 * 1024)
        except Exception:  # zstd/lz4 not installed -> uncompressed
            writer = Writer(f, compression=CompressionType.NONE)
        writer.start(profile="", library=f"robot-blackbox {__version__}")
        schema_id = writer.register_schema(name="json", encoding="jsonschema", data=_JSON_SCHEMA)
        for name in sorted(inc.snapshot):
            enc = inc.encodings.get(name, "json")
            ch_id = None
            count, first, last = 0, None, None
            for r in iter_window(inc.snapshot[name], w0, w1):
                if ch_id is None:
                    ch_id = writer.register_channel(topic=name, message_encoding=enc,
                                                    schema_id=schema_id if enc == "json" else 0)
                writer.add_message(channel_id=ch_id, log_time=r[0], publish_time=r[0], data=r[1], sequence=count)
                if first is None:
                    first = r[0]
                last = r[0]
                count += 1
                if count % 64 == 0:
                    time.sleep(0)  # hand the GIL back so the robot's control loop is not stalled
            if count:
                channels_meta.append(
                    {
                        "name": name,
                        "encoding": enc,
                        "messages": count,
                        "first_ns": first,
                        "last_ns": last,
                        "dropped_by_memory_limit": inc.dropped.get(name, 0),
                    }
                )
        inc.snapshot = {}  # release the buffer copy early
        primary = inc.events[0]
        writer.add_metadata(
            "incident",
            {
                "incident_id": inc.incident_id,
                "trigger": primary["name"],
                "category": primary["category"],
                "severity": primary["severity"],
                "robot_id": str(inc.robot.get("id", "")),
            },
        )
        writer.finish()

    chain = _read_chain(out_dir)
    severity_rank = {"info": 0, "minor": 1, "major": 2, "critical": 3}
    worst = max(inc.events, key=lambda e: severity_rank.get(e["severity"], 0))
    manifest: Dict[str, Any] = {
        "$schema": SCHEMA_URL,
        "schema_version": SCHEMA_VERSION,
        "incident_id": inc.incident_id,
        "created_at": iso(time.time_ns()),
        "occurred_at": iso(primary["time_ns"]),
        "category": primary["category"],
        "severity": worst["severity"],
        "title": _title(primary, inc.robot),
        "robot": inc.robot,
        "trigger": {**primary, "time": iso(primary["time_ns"])},
        "events": [{**e, "time": iso(e["time_ns"])} for e in inc.events],
        "window": {
            **inc.window,
            "start": iso(inc.window["start_ns"]),
            "end": iso(inc.window["end_ns"]),
        },
        "context": inc.context,
        "channels": channels_meta,
        "files": {
            "recording": {
                "path": RECORDING,
                "format": "mcap",
                "bytes": rec_path.stat().st_size,
                "sha256": sha256_file(rec_path),
            }
        },
        "chain": {
            "sequence": chain["sequence"] + 1,
            "previous_manifest_sha256": chain["last_manifest_sha256"],
        },
        "recorder": {"name": "robot-blackbox", "version": __version__, **(inc.recorder_stats or {})},
    }
    if signing_key is not None:
        sign_manifest(manifest, signing_key)
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    _fsync_dir_files(folder)
    head = {"sequence": chain["sequence"] + 1, "last_manifest_sha256": manifest_digest(manifest)}
    _write_chain(out_dir, {**chain, "pending": {"name": inc.incident_id, **{
        "sequence": head["sequence"], "manifest_sha256": head["last_manifest_sha256"]}}})
    os.replace(folder, final)
    _write_chain(out_dir, head)
    folder = final

    if make_reports == "inline" or make_reports is True and not _subprocess_ok():
        from .report import write_reports

        try:
            write_reports(folder)
        except Exception as e:  # a report failure must never lose the evidence
            (folder / "report_error.txt").write_text(repr(e), encoding="utf-8")
    elif make_reports:
        _spawn_report(folder)
    return folder


def _fsync_dir_files(folder: Path) -> None:
    for p in folder.iterdir():
        try:
            fd = os.open(p, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as e:  # e.g. a filesystem without fsync; the data is still written, just not forced to disk
            logging.getLogger("robot_blackbox").debug("fsync %s failed: %s", p, e)


def _subprocess_ok() -> bool:
    return os.environ.get("RBB_INLINE_REPORTS") is None


_REPORT_PROCS: List[Any] = []


def _spawn_report(folder: Path) -> None:
    """Render reports in a low-priority child process so they never compete with the robot for the GIL."""
    import subprocess  # nosec B404 - runs our own report module with a fixed argv, no shell
    import sys

    kw: Dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "posix":
        kw["preexec_fn"] = lambda: os.nice(10)
    try:
        _REPORT_PROCS.append(subprocess.Popen(  # nosec B603 - fixed argv: this interpreter, our module, our folder
            [sys.executable, "-m", "robot_blackbox.report", "--write", str(folder)], **kw))
    except OSError:
        from .report import write_reports

        write_reports(folder)


def wait_for_reports(timeout: float = 60.0) -> None:
    """Block until report subprocesses started by this process have finished."""
    deadline = time.time() + timeout
    while _REPORT_PROCS:
        p = _REPORT_PROCS.pop()
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except Exception as e:  # the evidence is already safe; only the report is late
            logging.getLogger("robot_blackbox").warning(
                "report still rendering after %.0f s (%s); regenerate it with `rbb report`", timeout, e)


def find_partial(root: Path) -> List[Path]:
    """Half-written bundles left by a crash (hidden ``.tmp-*`` folders)."""
    root = Path(root)
    return sorted(root.glob(".tmp-*")) if root.exists() else []


def _title(primary: Dict[str, Any], robot: Dict[str, Any]) -> str:
    who = robot.get("id") or "robot"
    what = primary["category"].replace("_", " ")
    title = f"{what.capitalize()} on {who}"
    if primary["name"].replace("_", " ").lower() != what.lower():
        title += f": {primary['name']}"
    return title


# ---------------------------------------------------------------- reading


def load_manifest(folder: Path) -> Dict[str, Any]:
    return json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8"))


def iter_messages(folder: Path) -> Iterator[Tuple[str, int, Any]]:
    """Yield ``(channel, t_ns, decoded)`` from a bundle's recording."""
    with open(Path(folder) / RECORDING, "rb") as f:
        reader = make_reader(f)
        for _schema, channel, message in reader.iter_messages(log_time_order=True):
            if channel.message_encoding == "json":
                try:
                    data = json.loads(message.data)
                except ValueError:
                    data = None
            else:
                data = None
            yield channel.topic, message.log_time, data


def find_bundles(root: Path) -> List[Path]:
    root = Path(root)
    if (root / MANIFEST).exists():
        return [root]
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if not p.name.startswith(".") and (p / MANIFEST).exists()),
                  key=lambda p: p.name)
