import json

import pytest
from helpers import T0, make_bb, run_collision  # noqa: F401

from robot_blackbox import BlackBox, Threshold, blackbox_from_config
from robot_blackbox.bundle import find_bundles, load_manifest
from robot_blackbox.cli import main as cli


def test_config_file(tmp_path):
    cfg = tmp_path / "bb.yaml"
    cfg.write_text(f"""
robot: {{id: amr-1, model: TestBot}}
buffer: {{pre_seconds: 2, post_seconds: 1}}
output: {{dir: {tmp_path / 'out'}}}
triggers:
  - {{name: collision, type: threshold, channel: /wrench, field: force, reduce: norm, op: ">", value: 50,
      category: collision, severity: critical}}
""")
    bb = blackbox_from_config(cfg, background=False, auto_tick=False)
    folders = run_collision(bb)
    assert load_manifest(folders[0])["robot"]["id"] == "amr-1"


def test_unknown_config_section(tmp_path):
    cfg = tmp_path / "bb.yaml"
    cfg.write_text("robots: {}\n")
    with pytest.raises(ValueError):
        blackbox_from_config(cfg)


def test_cli_demo_and_tools(tmp_path, capsys):
    out = tmp_path / "demo"
    assert cli(["demo", "--out", str(out)]) == 0
    folder = find_bundles(out)[0]
    m = load_manifest(folder)
    assert m["category"] == "collision"
    assert [e["name"] for e in m["events"]] == ["collision", "e_stop"]
    assert cli(["verify", str(out)]) == 0
    assert cli(["ls", str(out)]) == 0
    capsys.readouterr()
    assert cli(["show", str(folder), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["integrity"]["hash_ok"] and summary["leading_indicators"]
    assert cli(["report", str(folder)]) == 0
    assert cli(["pack", str(folder), "--out", str(tmp_path / "pack")]) == 0
    assert (tmp_path / "pack.zip").exists()
    report = (folder / "report.html").read_text()
    assert "Leading indicators" in report and "confidence" in report


def test_cli_pipe(tmp_path, monkeypatch, capsys):
    import io

    cfg = tmp_path / "bb.yaml"
    cfg.write_text("""
buffer: {pre_seconds: 1, post_seconds: 0.5}
triggers:
  - {name: overheat, type: threshold, channel: /motor, field: temp_c, op: ">", value: 90, category: fault}
""")
    lines = [json.dumps({"channel": "/motor", "t": T0 + i / 10, "data": {"temp_c": 60 + i}}) for i in range(40)]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(lines) + "\n"))
    assert cli(["pipe", "--config", str(cfg), "--out", str(tmp_path / "o")]) == 0
    folder = find_bundles(tmp_path / "o")[0]
    assert load_manifest(folder)["trigger"]["name"] == "overheat"


def test_ros2_helpers_without_ros():
    from types import SimpleNamespace

    from robot_blackbox.ros2 import shrink, stamp_ns

    assert shrink({"data": list(range(1000)), "k": [1, 2]}, 256) == {"data": {"_truncated_len": 1000}, "k": [1, 2]}
    msg = SimpleNamespace(header=SimpleNamespace(stamp=SimpleNamespace(sec=5, nanosec=7)))
    assert stamp_ns(msg) == 5_000_000_007
    assert stamp_ns(SimpleNamespace()) is None


def test_stats_groups_and_rates(tmp_path, capsys):
    from robot_blackbox.stats import group, load_all, parse_hours

    for policy, hits in (("v3.1", (300, 700)), ("v3.2", (300,))):
        bb = BlackBox(robot={"id": f"r-{policy}", "policy_version": policy}, out_dir=tmp_path / policy, pre_seconds=1,
                      post_seconds=0.5, background=False, auto_tick=False, reports=False)
        bb.add_trigger(Threshold("hit", "/w", field="f", op=">", value=5, category="collision", cooldown=0))
        for i in range(1000):
            bb.log("/w", {"f": 9.0 if i in hits else 1.0}, t=T0 + i / 100)
        bb.close()
    ms = load_all([tmp_path / "v3.1", tmp_path / "v3.2"])
    rows = {r["policy_version"]: r for r in group(ms, "policy_version", parse_hours("v3.1=100,v3.2=100"))}
    assert rows["v3.1"]["incidents"] == 2 and rows["v3.1"]["per_1000_h"] == 20.0
    assert rows["v3.2"]["per_1000_h"] == 10.0
    assert cli(["stats", str(tmp_path / "v3.1"), str(tmp_path / "v3.2"), "--by", "policy_version", "--format", "csv"]) == 0
    assert "policy_version,incidents" in capsys.readouterr().out


def test_config_mistakes_give_clear_errors(tmp_path, capsys):
    cases = {
        "robot: [1, 2]\n": "'robot' must be a mapping",
        "robots: {}\n": "did you mean 'robot'",
        "buffer: {pre_seconds: -3}\n": "buffer.pre_seconds must be a non-negative number",
        "triggers: {name: x}\n": "'triggers' must be a list",
        "triggers:\n  - {name: x, type: thresold, channel: /a}\n": "did you mean 'threshold'",
        "triggers:\n  - {name: x, channel: /a, field: f, op: '>', value: 1, colur: red}\n": "unknown option 'colur'",
        "triggers:\n  - {name: x, channel: /a, field: f, op: '>'}\n": "missing 1 required positional argument: 'value'",
    }
    for text, expected in cases.items():
        cfg = tmp_path / "bb.yaml"
        cfg.write_text(text, encoding="utf-8")
        assert cli(["pipe", "--config", str(cfg)]) == 2, text
        err = capsys.readouterr().err
        assert expected in err, (text, err)
        assert "Traceback" not in err


def test_pipe_skips_bad_lines_and_keeps_recording(tmp_path, monkeypatch, capsys):
    import io

    cfg = tmp_path / "bb.yaml"
    cfg.write_text("buffer: {pre_seconds: 1, post_seconds: 0.2}\n"
                   "triggers:\n  - {name: hot, channel: /m, field: t, op: '>', value: 90}\n", encoding="utf-8")
    good = [json.dumps({"channel": "/m", "t": T0 + i / 10, "data": {"t": 60 + i}}) for i in range(40)]
    junk = ['{"oops": 1}', "not json", '{"channel": "/m", "t": "abc"}', "[1, 2]", '{"channel": "/m", "t": true}']
    lines = good[:20] + junk + good[20:]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(lines) + "\n"))
    assert cli(["pipe", "--config", str(cfg), "--out", str(tmp_path / "o")]) == 0
    err = capsys.readouterr().err
    assert "read 40 messages (5 skipped)" in err
    assert len(find_bundles(tmp_path / "o")) == 1


def test_missing_incident_is_a_clean_error(tmp_path, capsys):
    import pytest as _pytest

    with _pytest.raises(SystemExit) as e:
        cli(["show", "nope", "--dir", str(tmp_path)])
    assert "no incident bundle found" in str(e.value)


def test_stats_formats_and_edge_cases(tmp_path, capsys):
    import pytest as _pytest

    from robot_blackbox.stats import group, load_all, parse_hours, to_csv, to_table

    assert to_table([]) == "no incidents" and to_csv([]) == ""
    assert parse_hours(None) is None and parse_hours("1200") == {"*": 1200.0}
    assert parse_hours("v1=10, v2=20") == {"v1": 10.0, "v2": 20.0}
    with _pytest.raises(ValueError):
        group([], "colour")
    ms = [{"category": "collision", "severity": "critical", "robot": {"id": "a"}, "occurred_at": "2026-12-01T00:00:00Z"},
          {"category": "fall", "severity": "major", "robot": {"id": "a"}, "occurred_at": "2026-12-02T00:00:00Z"},
          {"category": "fall", "severity": "major", "robot": {}, "occurred_at": "2026-12-02T01:00:00Z"}]
    rows = group(ms, "robot", parse_hours("500"))
    assert [(r["robot"], r["incidents"], r["per_1000_h"]) for r in rows] == [("a", 2, 4.0), ("(unset)", 1, 2.0)]
    by_day = group(ms, "day")
    assert [(r["day"], r["incidents"]) for r in by_day] == [("2026-12-02", 2), ("2026-12-01", 1)]
    table = to_table(rows)
    assert table.splitlines()[0].split()[:3] == ["robot", "incidents", "critical"] and "(unset)" in table
    assert load_all([tmp_path / "missing"]) == []
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "x").mkdir()
    (tmp_path / "broken" / "x" / "incident.json").write_text("{bad", encoding="utf-8")
    assert load_all([tmp_path / "broken"]) == []
    assert cli(["stats", str(tmp_path / "missing"), "--format", "json"]) == 0
    assert capsys.readouterr().out.strip() == "[]"
