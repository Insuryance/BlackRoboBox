"""Fleet-level statistics over incident bundles (``rbb stats``).

Answers questions like "how many collisions per 1,000 operating hours did
policy v3.2 cause compared with v3.1?" straight from the manifests, which are
small, so this works over thousands of incidents in a second.
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .bundle import find_bundles, load_manifest

GROUPS = {
    "category": lambda m: m.get("category"),
    "severity": lambda m: m.get("severity"),
    "trigger": lambda m: m.get("trigger", {}).get("name"),
    "robot": lambda m: m.get("robot", {}).get("id"),
    "model": lambda m: m.get("robot", {}).get("model"),
    "software_version": lambda m: m.get("robot", {}).get("software_version"),
    "policy_version": lambda m: m.get("robot", {}).get("policy_version"),
    "site": lambda m: m.get("robot", {}).get("site"),
    "mode": lambda m: (m.get("context") or {}).get("mode"),
    "day": lambda m: (m.get("occurred_at") or "")[:10],
}


def load_all(roots: Iterable[Path]) -> List[Dict[str, Any]]:
    """Manifests from one or more incident folders (each may hold many bundles)."""
    out = []
    for root in roots:
        for b in find_bundles(Path(root)):
            try:
                out.append(load_manifest(b))
            except (OSError, ValueError):
                continue
    return out


def group(manifests: List[Dict[str, Any]], by: str, hours: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """Count incidents per value of ``by``, with category and severity breakdowns.

    ``hours`` maps a group value (or ``"*"`` for all) to operating hours, to add
    a rate per 1,000 hours.
    """
    if by not in GROUPS:
        raise ValueError(f"cannot group by {by!r}; choose one of {sorted(GROUPS)}")
    key = GROUPS[by]
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for m in manifests:
        buckets[str(key(m) or "(unset)")].append(m)
    rows = []
    for value, ms in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cats = Counter(m.get("category") for m in ms)
        sev = Counter(m.get("severity") for m in ms)
        row: Dict[str, Any] = {
            by: value,
            "incidents": len(ms),
            "critical": sev.get("critical", 0),
            "major": sev.get("major", 0),
            "top_categories": ", ".join(f"{c} {n}" for c, n in cats.most_common(3)),
        }
        if hours:
            h = hours.get(value, hours.get("*"))
            if h:
                row["operating_hours"] = h
                row["per_1000_h"] = round(len(ms) / h * 1000, 2)
        rows.append(row)
    return rows


def to_table(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "no incidents"
    cols = list(rows[0].keys())
    for r in rows:
        for c in r:
            if c not in cols:
                cols.append(c)
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    lines = ["  ".join(c.ljust(widths[c]) for c in cols)]
    for r in rows:
        lines.append("  ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols))
    return "\n".join(lines)


def to_csv(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return ""
    cols: List[str] = []
    for r in rows:
        cols += [c for c in r if c not in cols]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def parse_hours(spec: Optional[str]) -> Optional[Dict[str, float]]:
    """``"1200"`` (all groups) or ``"v3.1=800,v3.2=950"`` (per group value)."""
    if not spec:
        return None
    if "=" not in spec:
        return {"*": float(spec)}
    out = {}
    for part in spec.split(","):
        k, v = part.split("=", 1)
        out[k.strip()] = float(v)
    return out
