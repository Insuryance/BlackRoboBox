"""Keep generated numbers in README.md in sync (used by evals/run.py and validation/run_all.py). Dev tool, not shipped."""

from __future__ import annotations

import re
from pathlib import Path


def replace_block(readme: Path, name: str, content: str) -> bool:
    """Replace the text between ``<!-- name:start ... -->`` and ``<!-- name:end -->``."""
    if not readme.exists():
        return False
    text = readme.read_text(encoding="utf-8")
    pat = re.compile(r"(<!-- " + re.escape(name) + r":start[^>]*-->\n)(.*?)(\n<!-- " + re.escape(name) + r":end -->)", re.S)
    if not pat.search(text):
        return False
    readme.write_text(pat.sub(lambda m: m.group(1) + content + m.group(3), text), encoding="utf-8")
    return True


def set_badge(readme: Path, name: str, label: str, value: str, color: str, link: str) -> bool:
    if not readme.exists():
        return False
    text = readme.read_text(encoding="utf-8")
    enc = value.replace("/", "%2F").replace(" ", "%20").replace("-", "--")
    badge = (f'<a href="{link}"><img src="https://img.shields.io/badge/{label}-{enc}-{color}.svg" '
             f'alt="{label}: {value}"></a>')
    pat = re.compile(r"<!-- badge:" + re.escape(name) + r" -->.*?<!-- /badge:" + re.escape(name) + r" -->", re.S)
    if not pat.search(text):
        return False
    readme.write_text(pat.sub(f"<!-- badge:{name} -->{badge}<!-- /badge:{name} -->", text), encoding="utf-8")
    return True
