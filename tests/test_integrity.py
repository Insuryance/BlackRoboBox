import json
import shutil
from pathlib import Path

import pytest
from helpers import T0, make_bb, run_collision  # noqa: F401

from robot_blackbox import Threshold
from robot_blackbox.bundle import load_manifest
from robot_blackbox.cli import main as cli
from robot_blackbox.signing import generate_keypair, verify_signature


def test_schema_validates(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    schema = json.loads((Path(__file__).parents[1] / "src/robot_blackbox/schema/incident-0.1.schema.json").read_text())
    jsonschema.validate(load_manifest(folder), schema)


def test_signing_and_tamper_detection(tmp_path):
    key, pub = generate_keypair(tmp_path / "k.pem")
    bb = make_bb(tmp_path, signing_key=str(key))
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    m = load_manifest(folder)
    assert verify_signature(m)[0]
    assert cli(["verify", str(folder), "--pubkey", str(pub)]) == 0

    # edit the manifest -> signature fails
    m["severity"] = "info"
    (folder / "incident.json").write_text(json.dumps(m))
    assert cli(["verify", str(folder)]) == 2


def test_recording_tamper_detected(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    data = bytearray((folder / "recording.mcap").read_bytes())
    data[len(data) // 2] ^= 0xFF
    (folder / "recording.mcap").write_bytes(bytes(data))
    assert cli(["verify", str(folder)]) == 2


def test_hash_chain_detects_deleted_incident(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50, cooldown=0))
    for i in range(1500):
        t = T0 + i / 100
        bb.log("/wrench", {"force": [200.0 if i in (300, 700, 1100) else 1.0]}, t=t)
    folders = bb.close()
    assert len(folders) == 3
    root = tmp_path / "inc"
    assert cli(["verify", str(root)]) == 0
    shutil.rmtree(folders[1])
    assert cli(["verify", str(root)]) == 2


def test_published_schema_copy_in_sync():
    root = Path(__file__).parents[1]
    assert (root / "schema/incident-0.1.schema.json").read_text() == \
        (root / "src/robot_blackbox/schema/incident-0.1.schema.json").read_text()


def test_verify_rejects_hostile_manifest(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    m = load_manifest(folder)
    m["files"]["recording"]["path"] = "../../../etc/passwd"   # path traversal
    (folder / "incident.json").write_text(json.dumps(m))
    assert cli(["verify", str(folder)]) == 2
    (folder / "incident.json").write_text("{not json")          # garbage
    assert cli(["verify", str(folder)]) == 2


def test_verify_catches_duplicated_bundle(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50, cooldown=0))
    for i in range(1100):
        bb.log("/wrench", {"force": [200.0 if i in (300, 700) else 1.0]}, t=T0 + i / 100)
    folders = bb.close()
    shutil.copytree(folders[0], folders[0].parent / (folders[0].name + "_copy"))
    assert cli(["verify", str(tmp_path / "inc")]) == 2
