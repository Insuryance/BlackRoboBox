"""Regenerate the README report screenshots from the demo incident (needs playwright + chromium)."""

import glob
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
work = Path(tempfile.mkdtemp())
env = {**os.environ, "RBB_INLINE_REPORTS": "1"}
subprocess.run([sys.executable, "-m", "robot_blackbox.cli", "demo", "--out", str(work / "incidents")],
               check=True, env=env, cwd=work, capture_output=True)
report = Path(glob.glob(str(work / "incidents" / "*" / "report.html"))[0])
with sync_playwright() as p:
    browser = p.chromium.launch()
    for scheme, name in (("light", "report.png"), ("dark", "report-dark.png")):
        page = browser.new_page(viewport={"width": 960, "height": 1110}, device_scale_factor=2, color_scheme=scheme)
        page.goto(report.as_uri())
        page.screenshot(path=str(ROOT / "docs" / "images" / name))
        print("wrote docs/images/" + name)
    browser.close()
