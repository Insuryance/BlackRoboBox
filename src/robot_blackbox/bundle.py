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
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

from mcap.reader import make_reader
from mcap.writer import CompressionType, Writer

from . import __version__
from .buffer import Record
from .signing import manifest_digest, sha256_file, sign_manifest

SCHEMA_VERSION = "0.1"
SCHEMA_URL = "https://github.com/Insuryance/robot-black-box/blob/main/schema/incident-0.1.schema.json"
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
    p = out_dir / CHAIN_FILE
    if p.exists():
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            pass
    return {"sequence": 0, "last_manifest_sha256": None}


def _write_chain(out_dir: Path, chain: Dict[str, Any]) -> None:
    tmp = out_dir / (CHAIN_FILE + ".tmp")
    tmp.write_text(json.dumps(chain, indent=2))
    os.replace(tmp, out_dir / CHAIN_FILE)


@dataclass
class PendingIncident:
    """Everything the writer needs, captured at finalize time."""

    incident_id: str
    events: List[Dict[str, Any]]
    window: Dict[str, Any]
    robot: Dict[str, Any]
    context: Dict[str, Any]
    snapshot: Dict[str, List[Record]]
    encodings: Dict[str, str]
    dropped: Dict[str, int]


def write_bundle(
    inc: PendingIncident,
    out_dir: Path,
    signing_key: Any = None,
    make_reports: bool = True,
    compression: str = "zstd",
) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    folder = out_dir / inc.incident_id
    folder.mkdir(parents=True, exist_ok=False)
    rec_path = folder / RECORDING

    comp = {"zstd": CompressionType.ZSTD, "lz4": CompressionType.LZ4, "none": CompressionType.NONE}.get(
        compression, CompressionType.ZSTD
    )
    channels_meta = []
    with open(rec_path, "wb") as f:
        try:
            writer = Writer(f, compression=comp)
        except Exception:  # zstd/lz4 not installed -> uncompressed
            writer = Writer(f, compression=CompressionType.NONE)
        writer.start(profile="", library=f"robot-blackbox {__version__}")
        schema_id = writer.register_schema(name="json", encoding="jsonschema", data=_JSON_SCHEMA)
        for name in sorted(inc.snapshot):
            recs = inc.snapshot[name]
            enc = inc.encodings.get(name, "json")
            ch_id = writer.register_channel(topic=name, message_encoding=enc, schema_id=schema_id if enc == "json" else 0)
            for seq, r in enumerate(recs):
                writer.add_message(channel_id=ch_id, log_time=r.t_ns, publish_time=r.t_ns, data=r.payload, sequence=seq)
            channels_meta.append(
                {
                    "name": name,
                    "encoding": enc,
                    "messages": len(recs),
                    "first_ns": recs[0].t_ns if recs else None,
                    "last_ns": recs[-1].t_ns if recs else None,
                    "dropped_by_memory_limit": inc.dropped.get(name, 0),
                }
            )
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
        "recorder": {"name": "robot-blackbox", "version": __version__},
    }
    if signing_key is not None:
        sign_manifest(manifest, signing_key)
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    _write_chain(out_dir, {"sequence": chain["sequence"] + 1, "last_manifest_sha256": manifest_digest(manifest)})

    if make_reports:
        from .report import write_reports

        try:
            write_reports(folder)
        except Exception as e:  # a report failure must never lose the evidence
            (folder / "report_error.txt").write_text(repr(e))
    return folder


def _title(primary: Dict[str, Any], robot: Dict[str, Any]) -> str:
    who = robot.get("id") or "robot"
    what = primary["category"].replace("_", " ")
    title = f"{what.capitalize()} on {who}"
    if primary["name"].replace("_", " ").lower() != what.lower():
        title += f": {primary['name']}"
    return title


# ---------------------------------------------------------------- reading


def load_manifest(folder: Path) -> Dict[str, Any]:
    return json.loads((Path(folder) / MANIFEST).read_text())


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
    return sorted((p for p in root.iterdir() if (p / MANIFEST).exists()), key=lambda p: p.name)
