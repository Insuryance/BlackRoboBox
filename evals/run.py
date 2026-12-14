"""Run the eval suite and print a scorecard.

    python evals/run.py              # all suites, writes docs/EVALS.md
    python evals/run.py -k equals    # only cases whose name contains "equals"
    python evals/run.py --no-write   # don't touch docs/EVALS.md

Exit code 1 if any case fails that isn't marked ``known_gap``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cases import ALL_CASES, T0, Case  # noqa: E402

from robot_blackbox import BlackBox  # noqa: E402
from robot_blackbox.bundle import load_manifest  # noqa: E402
from robot_blackbox.report import leading_indicators, load_series, narrative  # noqa: E402


def run_case(case: Case) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as d:
        bb = BlackBox(robot={"id": "eval"}, out_dir=d, pre_seconds=case.pre_seconds, post_seconds=case.post_seconds,
                      background=False, auto_tick=False, reports=False)
        for trig in case.triggers():
            bb.add_trigger(trig)
        if case.context:
            bb.set_context(**case.context)
        stream = case.build()
        manual_done = case.manual_trigger_at is None
        last = 0.0
        next_tick = 0.0
        for ch, t, data in stream:
            while next_tick < t:  # tick every 10 ms of robot time, as the background ticker does
                bb.tick(T0 + next_tick)
                next_tick += 0.01
            if not manual_done and t >= case.manual_trigger_at:
                bb.trigger("manual", t=T0 + case.manual_trigger_at)
                manual_done = True
            bb.log(ch, data, t=T0 + t)
            last = max(last, t)
        bb.tick(T0 + last)
        folders = bb.close()  # finishes any capture still open at the end of the stream
        incidents = [load_manifest(f) for f in folders]
        got = [(m["trigger"]["name"], round(m["trigger"]["time_ns"] / 1e9 - T0, 3)) for m in incidents]
        out: Dict[str, Any] = {"incidents": got}
        checks: List[str] = []

        if case.expect_incidents is not None:
            exp = case.expect_incidents
            if len(got) != len(exp):
                checks.append(f"expected {len(exp)} incident(s) {exp}, got {len(got)} {got}")
            else:
                for (gn, gt), (en, et) in zip(got, exp):
                    if gn != en or abs(gt - et) > case.tolerance_s:
                        checks.append(f"expected {en}@{et}s, got {gn}@{gt}s")
        if case.expect_events_in_first is not None and incidents:
            names = [e["name"] for e in incidents[0]["events"]]
            if names != case.expect_events_in_first:
                checks.append(f"events {names} != {case.expect_events_in_first}")

        if case.suite in ("indicators", "narrative"):
            if not folders:
                checks.append("no incident recorded")
            else:
                m = incidents[0]
                series, _ = load_series(folders[0], m["trigger"]["time_ns"])
                ind = leading_indicators(series, trigger=m["trigger"])
                trig_ch = m["trigger"].get("channel")
                # the trigger's own signal is always listed; evaluate what the report adds beyond it
                others = [i for i in ind if i["channel"] != trig_ch]
                out["indicators"] = [(i["channel"], i["field"], round(i["score"], 1), i.get("kind")) for i in others[:4]]
                if case.suite == "indicators":
                    if case.expect_abstain:
                        if others:
                            checks.append(f"should abstain, blamed {others[0]['channel']} {others[0]['field']}")
                    elif not others or (others[0]["channel"], others[0]["field"]) != case.expect_top:
                        top = (others[0]["channel"], others[0]["field"]) if others else None
                        checks.append(f"top indicator {top}, expected {case.expect_top}")
                    bad = [i["channel"] for i in others[:3] if i["channel"] in case.forbid_in_top3]
                    if bad:
                        checks.append(f"distractor in top 3: {bad}")
                text = " ".join(narrative(m, ind))
                out["narrative"] = text
                for s in case.must_say:
                    if s not in text:
                        checks.append(f"report should say {s!r}")
                for s in case.must_not_say:
                    if s in text:
                        checks.append(f"report must not say {s!r}")
        out["pass"] = not checks
        out["problems"] = checks
        return out


def main() -> int:
    k = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else None
    cases = [c for c in ALL_CASES if not k or k in c.name]
    started = time.time()
    results = []
    for c in cases:
        try:
            r = run_case(c)
        except Exception as e:  # an eval that crashes is a failed eval
            r = {"pass": False, "problems": [f"crashed: {e!r}"], "incidents": []}
        r.update({"suite": c.suite, "name": c.name, "why": c.why, "known_gap": c.known_gap})
        results.append(r)
        mark = "PASS" if r["pass"] else ("GAP " if c.known_gap else "FAIL")
        print(f"  {mark}  {c.suite:<11} {c.name:<34} {'; '.join(r['problems'])[:110]}")
    suites: Dict[str, Dict[str, int]] = {}
    for r in results:
        s = suites.setdefault(r["suite"], {"cases": 0, "passed": 0, "known_gaps": 0, "failed": 0})
        s["cases"] += 1
        if r["pass"]:
            s["passed"] += 1
        elif r["known_gap"]:
            s["known_gaps"] += 1
        else:
            s["failed"] += 1
    failed = sum(s["failed"] for s in suites.values())
    print()
    for name, s in suites.items():
        print(f"  {name:<12} {s['passed']}/{s['cases']} passed, {s['known_gaps']} known gap(s), {s['failed']} failed")
    print(f"  {time.time() - started:.1f} s")
    if "--no-write" not in sys.argv and not k:
        res_dir = HERE / "results"
        res_dir.mkdir(exist_ok=True)
        (res_dir / "latest.json").write_text(json.dumps({"suites": suites, "cases": results}, indent=2, default=str),
                                             encoding="utf-8")
        write_md(suites, results, HERE.parent / "docs" / "EVALS.md")
        sys.path.insert(0, str(HERE.parent / "quality"))
        from readme_sync import set_badge

        total = sum(x["cases"] for x in suites.values())
        ok = sum(x["passed"] for x in suites.values())
        set_badge(HERE.parent / "README.md", "evals", "evals", f"{ok}/{total} cases",
                  "brightgreen" if not failed else "red", "https://github.com/Insuryance/BlackRoboBox/blob/main/docs/EVALS.md")
    return 1 if failed else 0


def write_md(suites: Dict[str, Dict[str, int]], results: List[Dict[str, Any]], path: Path) -> None:
    import robot_blackbox

    total = sum(s["cases"] for s in suites.values())
    passed = sum(s["passed"] for s in suites.values())
    gaps = sum(s["known_gaps"] for s in suites.values())
    L = [
        "# Evals",
        "",
        f"**{passed} of {total} eval cases pass** ({gaps} known gap{'s' if gaps != 1 else ''} documented below) "
        f"on robot-blackbox {robot_blackbox.__version__}. Run them with `python evals/run.py` (a few seconds). "
        "CI fails any pull request that breaks a passing case.",
        "",
        "Evals are small, hand-labelled cases with a known right answer, run through the real `BlackBox`. They "
        "complement [VALIDATION.md](VALIDATION.md), which runs large physics simulations and stress tests. Cases live "
        "in [`evals/cases.py`](../evals/cases.py).",
        "",
        "| Suite | What it checks | Passed | Known gaps |",
        "| --- | --- | ---: | ---: |",
    ]
    what = {"triggers": "Triggers fire exactly when they should, once, at the right time, and never on noise or bad input",
            "indicators": "The report blames the real precursor, ignores distractors, and abstains when there is no clue",
            "narrative": "The auto-drafted summary states the facts correctly and honestly"}
    for name, s in suites.items():
        L.append(f"| {name} | {what.get(name, '')} | {s['passed']} / {s['cases']} | {s['known_gaps']} |")
    for suite in suites:
        L += ["", f"## {suite.capitalize()}", "", "| Case | Checks that | Result |", "| --- | --- | --- |"]
        for r in [r for r in results if r["suite"] == suite]:
            res = "✅ pass" if r["pass"] else ("🟡 known gap: " if r["known_gap"] else "❌ ") + "; ".join(r["problems"])
            L.append(f"| `{r['name']}` | {r['why']} | {res} |")
    L += [
        "",
        "## Adding a case",
        "",
        "1. Add a `Case` to `evals/cases.py`: a stream builder (plain Python, deterministic), the triggers, and the expected outcome.",
        "2. Run `python evals/run.py -k <name>`.",
        "3. If it shows a real weakness you can't fix yet, mark it `known_gap=True` and describe it. That's a useful contribution on its own.",
    ]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
