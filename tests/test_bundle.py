"""Bundle commit, crash recovery, naming and chain rebuilding (unit level).

The validation suite kills real processes mid-write; these tests pin the same
logic fast enough to run on every change.
"""

import json

from helpers import T0, make_bb
from mcap.reader import make_reader

from robot_blackbox import Threshold
from robot_blackbox.bundle import (
    CHAIN_FILE,
    MANIFEST,
    _read_chain,
    find_bundles,
    find_partial,
    load_manifest,
    new_incident_id,
)
from robot_blackbox.cli import main as cli


def _record(tmp_path, n=1, **kw):
    bb = make_bb(tmp_path, **kw)
    bb.add_trigger(Threshold("hit", "/w", field="f", op=">", value=5, cooldown=0))
    for i in range(400 * n):
        bb.log("/w", {"f": 9.0 if i % 400 == 300 else 1.0}, t=T0 + i / 100)
    return bb.close()


def test_incident_id_is_filesystem_safe():
    iid = new_incident_id(int(T0 * 1e9), "a/b c:d*e" + "x" * 80)
    assert "/" not in iid and " " not in iid and ":" not in iid and "*" not in iid
    name = iid.split("_", 1)[1].rsplit("_", 1)[0]
    assert len(name) <= 40
    assert name.startswith("a-b-c-d-e")  # letters kept, unsafe characters replaced


def test_title_wording(tmp_path):
    m = load_manifest(_record(tmp_path)[0])
    assert m["title"] == "Other on r1: hit"
    bb = make_bb(tmp_path / "b")
    bb.add_trigger(Threshold("collision", "/w", field="f", op=">", value=5, category="collision"))
    for i in range(400):
        bb.log("/w", {"f": 9.0 if i == 300 else 1.0}, t=T0 + i / 100)
    assert load_manifest(bb.close()[0])["title"] == "Collision on r1"  # no "collision: collision"


def test_hidden_partial_folders_are_not_bundles(tmp_path):
    folder = _record(tmp_path)[0]
    tmp = folder.parent / f".tmp-{folder.name}x"
    tmp.mkdir()
    (tmp / MANIFEST).write_text("{}", encoding="utf-8")
    assert find_bundles(folder.parent) == [folder]
    assert find_partial(folder.parent) == [tmp]


def test_roll_forward_of_a_complete_pending_bundle(tmp_path):
    out = tmp_path / "inc"
    first = _record(tmp_path)[0]
    head = json.loads((out / CHAIN_FILE).read_text(encoding="utf-8"))
    # simulate power loss after the journal entry but before the rename
    hidden = out / f".tmp-{first.name}"
    first.rename(hidden)
    (out / CHAIN_FILE).write_text(json.dumps({"sequence": 0, "last_manifest_sha256": None, "pending": {
        "name": first.name, "sequence": head["sequence"], "manifest_sha256": head["last_manifest_sha256"]}}),
        encoding="utf-8")
    chain = _read_chain(out)
    assert first.exists() and not hidden.exists()           # rolled forward
    assert chain == {"sequence": head["sequence"], "last_manifest_sha256": head["last_manifest_sha256"]}


def test_pending_bundle_that_never_finished_is_discarded(tmp_path):
    out = tmp_path / "inc"
    _record(tmp_path)
    head = json.loads((out / CHAIN_FILE).read_text(encoding="utf-8"))
    (out / CHAIN_FILE).write_text(json.dumps({**head, "pending": {
        "name": "20990101T000000Z_ghost_000000", "sequence": head["sequence"] + 1, "manifest_sha256": "f" * 64}}),
        encoding="utf-8")
    assert _read_chain(out) == head                          # the ghost is ignored, head unchanged


def test_chain_rebuilt_when_chain_file_is_lost(tmp_path):
    out = tmp_path / "inc"
    _record(tmp_path, n=2)
    (out / CHAIN_FILE).unlink()
    _record(tmp_path)                                        # the robot keeps recording
    seqs = sorted(load_manifest(b)["chain"]["sequence"] for b in find_bundles(out))
    assert seqs == [1, 2, 3]
    assert cli(["verify", str(out)]) == 0


def test_raw_bytes_channels_are_not_labelled_json(tmp_path):
    with make_bb(tmp_path) as bb:
        for i in range(100):
            bb.log("/cam/jpeg", b"\xff\xd8\xff" + bytes([i]), t=T0 + i / 10)
            bb.log("/j", {"q": i}, t=T0 + i / 10)
        bb.trigger("t", t=T0 + 9.9)
    folder = bb.incidents[0]
    with open(folder / "recording.mcap", "rb") as f:
        summary = make_reader(f).get_summary()
    enc = {ch.topic: ch.message_encoding for ch in summary.channels.values()}
    schema = {ch.topic: (summary.schemas[ch.schema_id].encoding if ch.schema_id else None)
              for ch in summary.channels.values()}
    assert enc == {"/cam/jpeg": "raw", "/j": "json"}
    assert schema == {"/cam/jpeg": None, "/j": "jsonschema"}  # opaque bytes carry no JSON schema
    m = load_manifest(folder)
    assert {c["name"]: c["encoding"] for c in m["channels"]} == enc
    assert (folder / "report.html").exists()                 # reports skip opaque channels gracefully


def test_inline_reports_exist_before_the_incident_callback(tmp_path):
    seen = []
    bb = make_bb(tmp_path, reports="inline", on_incident=lambda f: seen.append((f / "report.html").exists()))
    bb.add_trigger(Threshold("hit", "/w", field="f", op=">", value=5))
    for i in range(400):
        bb.log("/w", {"f": 9.0 if i == 300 else 1.0}, t=T0 + i / 100)
    bb.close()
    assert seen == [True]  # rendered on the writer thread, before on_incident runs


def test_default_reports_render_in_a_child_process(tmp_path, monkeypatch):
    import robot_blackbox.bundle as B

    spawned = []
    monkeypatch.setattr(B, "_spawn_report", lambda folder: spawned.append(folder))
    folder = _record(tmp_path)[0]
    assert spawned == [folder] and not (folder / "report.html").exists()
    monkeypatch.setenv("RBB_INLINE_REPORTS", "1")  # opt out of the child process
    folder2 = _record(tmp_path / "b")[0]
    assert (folder2 / "report.html").exists() and spawned == [folder]
