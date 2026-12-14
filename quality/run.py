"""Quality assessment: run every code-quality check and write docs/QUALITY.md.

    pip install -e ".[dev]" bandit pip-audit radon build twine
    python quality/run.py                  # static checks, tests, coverage, packaging (~1 min)
    python quality/run.py --mutation       # also mutation testing (~30 min)

Mutation results from an earlier run (quality/results/mutation_*.json) are reused if present.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "quality" / "results"
PKG = "src/robot_blackbox"
CORE = ["triggers", "signing", "buffer", "bundle", "recorder"]


def sh(cmd: List[str], **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kw)


def tests_and_coverage() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as d:
        cov = Path(d) / "cov.json"
        r = sh([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--cov={PKG.replace('src/', '')}",
                f"--cov-report=json:{cov}"])
        m = re.search(r"(\d+) passed", r.stdout)
        failed = re.search(r"(\d+) failed", r.stdout)
        data = json.loads(cov.read_text()) if cov.exists() else {"files": {}, "totals": {}}
    per_file = {Path(f).stem: round(v["summary"]["percent_covered"], 1) for f, v in data["files"].items()}
    return {"passed": int(m.group(1)) if m else 0, "failed": int(failed.group(1)) if failed else 0,
            "coverage_total": round(data["totals"].get("percent_covered", 0), 1), "coverage_by_module": per_file}


def evals() -> Dict[str, Any]:
    r = sh([sys.executable, "evals/run.py", "--no-write"])
    suites = re.findall(r"(\w+)\s+(\d+)/(\d+) passed, (\d+) known gap", r.stdout)
    return {"exit_code": r.returncode,
            "suites": {s: {"passed": int(p), "cases": int(c), "known_gaps": int(g)} for s, p, c, g in suites}}


def lint() -> Dict[str, Any]:
    r = sh(["ruff", "check", "src", "tests", "evals", "validation", "examples", "quality", "--output-format", "concise"])
    issues = [line for line in r.stdout.splitlines() if re.match(r".+:\d+:\d+:", line)]
    return {"issues": len(issues), "exit_code": r.returncode}


def types() -> Dict[str, Any]:
    r = sh([sys.executable, "-m", "mypy", PKG])
    m = re.search(r"Found (\d+) error", r.stdout)
    return {"errors": int(m.group(1)) if m else 0, "summary": r.stdout.strip().splitlines()[-1] if r.stdout else ""}


def security() -> Dict[str, Any]:
    r = sh([sys.executable, "-m", "bandit", "-q", "-r", "src", "-f", "json"])
    try:
        issues = json.loads(r.stdout or "{}").get("results", [])
    except ValueError:
        issues = []
    sev: Dict[str, int] = {}
    for i in issues:
        sev[i["issue_severity"]] = sev.get(i["issue_severity"], 0) + 1
    nosec = sum(1 for f in (ROOT / PKG).glob("*.py") for line in f.read_text(encoding="utf-8").splitlines() if "# nosec" in line)
    a = sh([sys.executable, "-m", "pip_audit", "--skip-editable", "--progress-spinner", "off", "-f", "json"])
    try:
        deps = json.loads(a.stdout or "{}").get("dependencies", [])
        vulns = sum(len(d.get("vulns", [])) for d in deps)
        audited = len(deps)
    except ValueError:
        vulns, audited = None, 0
    return {"bandit_issues": sev, "bandit_suppressed_with_reason": nosec, "dependency_vulns": vulns,
            "dependencies_audited": audited}


def complexity() -> Dict[str, Any]:
    r = sh([sys.executable, "-m", "radon", "cc", PKG, "-j"])
    blocks: List[Tuple[str, str, int, str]] = []
    for f, items in json.loads(r.stdout or "{}").items():
        for it in items:
            blocks.append((Path(f).stem, it["name"], it["complexity"], it["rank"]))
    worst = sorted(blocks, key=lambda b: -b[2])[:5]
    ranks: Dict[str, int] = {}
    for b in blocks:
        ranks[b[3]] = ranks.get(b[3], 0) + 1
    mi = sh([sys.executable, "-m", "radon", "mi", PKG, "-j"])
    mis = {Path(f).stem: round(v["mi"], 1) for f, v in json.loads(mi.stdout or "{}").items()}
    return {"functions": len(blocks), "by_rank": dict(sorted(ranks.items())), "worst": worst, "maintainability": mis}


def packaging() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as d:
        b = sh([sys.executable, "-m", "build", "-o", d])
        files = sorted(Path(d).glob("*"))
        t = sh([sys.executable, "-m", "twine", "check", *map(str, files)]) if files else None
        sizes = {f.suffix if f.suffix != ".gz" else ".tar.gz": round(f.stat().st_size / 1024) for f in files}
        whl = next((f for f in files if f.suffix == ".whl"), None)
        smoke = False
        if whl:
            env = Path(d) / "venv"
            sh([sys.executable, "-m", "venv", str(env)])
            py = env / ("Scripts" if os.name == "nt" else "bin")
            if sh([str(py / "pip"), "install", "-q", str(whl)]).returncode == 0:
                out = Path(d) / "demo"
                r1 = subprocess.run([str(py / "rbb"), "demo", "--no-sign", "--out", str(out)], capture_output=True)
                r2 = subprocess.run([str(py / "rbb"), "verify", str(out)], capture_output=True)
                smoke = r1.returncode == 0 and r2.returncode == 0 and any(out.glob("*/report.html"))
    return {"built": b.returncode == 0, "twine_check": bool(t and t.returncode == 0), "size_kb": sizes,
            "clean_install_demo_verify": smoke}


def mutation(run: bool) -> Dict[str, Any]:
    if run:
        for m in CORE:
            sh([sys.executable, "quality/mutate.py", ".", f"{PKG}/{m}.py", "40", "7"], timeout=7200)
    out = {}
    for m in CORE:
        p = RES / f"mutation_{m}.json"
        if p.exists():
            d = json.loads(p.read_text())
            out[m] = {"sampled": d["sampled"], "killed": d["killed"]}
    return out


def write_md(r: Dict[str, Any]) -> None:
    t, ev, li, ty, se, cx, pk, mu = (r[k] for k in ("tests", "evals", "lint", "types", "security", "complexity",
                                                       "packaging", "mutation"))
    before = r.get("mutation_before") or {}
    ev_pass = sum(s["passed"] for s in ev["suites"].values())
    ev_total = sum(s["cases"] for s in ev["suites"].values())
    ev_gaps = sum(s["known_gaps"] for s in ev["suites"].values())
    mk, ms = sum(v["killed"] for v in mu.values()), sum(v["sampled"] for v in mu.values())
    rows = [
        ("Unit tests", f"{t['passed']} passed, {t['failed']} failed", t["failed"] == 0),
        ("Line coverage", f"{t['coverage_total']}% (CI gate: 85%)", t["coverage_total"] >= 85),
        ("Evals", f"{ev_pass}/{ev_total} pass, {ev_gaps} documented known gaps", ev["exit_code"] == 0),
        ("Lint (ruff)", f"{li['issues']} issues", li["issues"] == 0),
        ("Type check (mypy)", f"{ty['errors']} errors", ty["errors"] == 0),
        ("Security scan (bandit)", (", ".join(f"{n} {s.lower()}" for s, n in se["bandit_issues"].items()) or "0 issues")
         + f"; {se['bandit_suppressed_with_reason']} reviewed and annotated", not se["bandit_issues"]),
        ("Dependency vulnerabilities (pip-audit)", f"{se['dependency_vulns']} known, {se['dependencies_audited']} packages audited",
         se["dependency_vulns"] == 0),
        ("Package build + metadata (twine)", "passes" if pk["twine_check"] else "fails", pk["twine_check"]),
        ("Clean install, run demo, verify", "passes" if pk["clean_install_demo_verify"] else "fails", pk["clean_install_demo_verify"]),
    ]
    if ms:
        bk, bs = sum(v["killed"] for v in before.values()), sum(v["sampled"] for v in before.values())
        txt = f"{mk}/{ms} planted bugs caught ({100 * mk / ms:.0f}%)"
        if bs:
            txt += f", up from {bk}/{bs} ({100 * bk / bs:.0f}%)"
        rows.append(("Mutation testing (core modules)", txt, mk / ms >= 0.7))
    L = ["# Quality report", "",
         f"Generated {r['generated_at']} for robot-blackbox {r['version']}. Reproduce with `python quality/run.py` "
         "(add `--mutation` for mutation testing). Everything except mutation testing also runs in CI on every push.", "",
         "| Check | Result | |", "| --- | --- | :---: |"]
    L += [f"| {a} | {b} | {'✅' if ok else '⚠️'} |" for a, b, ok in rows]
    L += ["", "## Coverage by module", "", "| Module | Line coverage |", "| --- | ---: |"]
    L += [f"| `{m}` | {c}% |" for m, c in sorted(t["coverage_by_module"].items(), key=lambda kv: kv[1])]
    L += ["", "`ros2`: the node itself needs a ROS 2 install and is excluded from line coverage here; CI imports it "
          "inside the official `ros:jazzy` image, and it has not yet run on a live robot (help wanted)."]
    if ms:
        L += ["", "## Mutation testing", "",
              "Mutation testing plants one small bug at a time (flip `>` to `>=`, `and` to `or`, `True` to `False`, drop a "
              "`not`) and checks that the unit tests or evals fail. A sample of 40 sites per module, fixed seed. Survivors are "
              "listed in `quality/results/`; some are *equivalent* (performance-tuning constants that change no behaviour).", "",
              "| Module | Caught now | Caught before this review |", "| --- | ---: | ---: |"]
        for m, v in mu.items():
            b = before.get(m)
            prev = f"{b['killed']}/{b['sampled']}" if b else "n/a"
            L.append(f"| `{m}` | {v['killed']}/{v['sampled']} | {prev} |")
    L += ["", "## Complexity", "",
          f"{cx['functions']} functions; cyclomatic-complexity ranks: "
          + ", ".join(f"{k}: {v}" for k, v in cx["by_rank"].items()) + " (A is simplest).", "",
          "| Most complex | Module | Complexity |", "| --- | --- | ---: |"]
    L += [f"| `{name}` | `{mod}` | {c} ({rank}) |" for mod, name, c, rank in cx["worst"]]
    L += ["", "Maintainability index by module (0 to 100, higher is easier to change): "
          + ", ".join(f"`{m}` {v}" for m, v in sorted(cx["maintainability"].items(), key=lambda kv: kv[1])) + ".", "",
          "## Package", "",
          f"Wheel {pk['size_kb'].get('.whl', '?')} KB, source package {pk['size_kb'].get('.tar.gz', '?')} KB. "
          "Screenshots and raw benchmark output stay on GitHub. The README uses absolute links so it renders on PyPI too.", ""]
    (ROOT / "docs" / "QUALITY.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> int:
    import robot_blackbox

    RES.mkdir(parents=True, exist_ok=True)
    r: Dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "version": robot_blackbox.__version__}
    for name, fn in [("tests", tests_and_coverage), ("evals", evals), ("lint", lint), ("types", types),
                     ("security", security), ("complexity", complexity), ("packaging", packaging)]:
        print(f"  {name} ...", flush=True)
        r[name] = fn()
    print("  mutation ...", flush=True)
    r["mutation"] = mutation("--mutation" in sys.argv)
    before = RES / "mutation_before.json"
    r["mutation_before"] = json.loads(before.read_text()) if before.exists() else {}
    (RES / "quality.json").write_text(json.dumps(r, indent=2), encoding="utf-8")
    write_md(r)
    print(json.dumps({k: v for k, v in r.items() if k not in ("complexity",)}, indent=1)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
