"""Run the full validation suite and publish the results.

    python validation/run_all.py            # full run (~10 min on 2 vCPUs)
    python validation/run_all.py --quick    # smoke run for CI (~2 min)
    python validation/run_all.py --baseline /path/to/older/src   # add a before/after comparison

Writes ``validation/results/results.json``, charts in ``docs/images/validation/``
and the human-readable ``docs/VALIDATION.md``.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

RESULTS = HERE / "results"
IMG = ROOT / "docs" / "images" / "validation"


def baseline_perf(src: str, quick: bool) -> Optional[Dict[str, Any]]:
    """Run the latency and memory benchmarks against another checkout (e.g. the first release)."""
    code = (
        f"import sys, json; sys.path.insert(0, {src!r}); sys.path.insert(0, {str(HERE)!r}); import perf; "
        f"print(json.dumps({{'latency': perf.latency_under_incidents(seconds={20 if quick else 60}), "
        f"'memory': perf.memory_accounting(seconds={40 if quick else 120})}}))"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=3600,
                       env={**os.environ, "PYTHONPATH": src})
    if r.returncode != 0:
        print(r.stderr[-2000:])
        return None
    return json.loads(r.stdout.strip().splitlines()[-1])


def main() -> int:
    quick = "--quick" in sys.argv
    base_src = sys.argv[sys.argv.index("--baseline") + 1] if "--baseline" in sys.argv else None
    import perf
    import robustness
    import sim_mujoco

    import robot_blackbox

    RESULTS.mkdir(parents=True, exist_ok=True)
    started = time.time()
    res: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "version": robot_blackbox.__version__,
        "quick": quick,
        "host": {"python": platform.python_version(), "cpus": os.cpu_count(), "platform": platform.platform(),
                 "mujoco": __import__("mujoco").__version__},
    }
    with tempfile.TemporaryDirectory() as work:
        print("simulation (MuJoCo) ...", flush=True)
        n = (40, 20, 10) if quick else (300, 150, 60)
        res["simulation"] = sim_mujoco.run_all(n_arm=n[0], n_fall=n[1], n_wear=n[2], work=Path(work))
        bundles = sorted(p for p in Path(work).rglob("incident.json"))
        sample = [b.parent for b in bundles]
        print("robustness ...", flush=True)
        res["robustness"] = robustness.run_all(sample_bundles=sample)
    print("performance ...", flush=True)
    res["performance"] = perf.run_all(quick=quick)
    if base_src:
        print("baseline comparison ...", flush=True)
        res["baseline"] = {"label": "v0.1.0 (first commit)", **(baseline_perf(base_src, quick) or {})}
    res["runtime_s"] = round(time.time() - started)
    import report_md

    if quick:  # smoke runs never overwrite the published full report
        (RESULTS / "quick").mkdir(parents=True, exist_ok=True)
        (RESULTS / "quick" / "results.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
        md, img, rel = RESULTS / "quick" / "VALIDATION.md", RESULTS / "quick" / "images", "images"
    else:
        (RESULTS / "results.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
        md, img, rel = ROOT / "docs" / "VALIDATION.md", IMG, "images/validation"
    report_md.write(res, md, img, rel)
    if not quick:
        report_md.sync_readme(res, ROOT / "README.md")
    print(f"done in {res['runtime_s']} s -> {md.relative_to(ROOT)}")
    failures = report_md.failures(res)
    for f in failures:
        print("FAIL:", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
