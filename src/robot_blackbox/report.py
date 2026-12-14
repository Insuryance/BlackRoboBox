"""Auto-drafted incident reports (HTML with plots, and Markdown for tickets).

No model calls, no network: the report is computed from the recording, so it
works offline on the robot and is reproducible.
"""

from __future__ import annotations

import bisect
import html
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .bundle import RECORDING, iter_messages, load_manifest
from .signing import sha256_file, verify_signature

MAX_LIST = 16
MAX_FIELDS_PER_CHANNEL = 64
LOOKBACK_S = 5.0
RECENT_S = 2.0


# ------------------------------------------------------------------ analysis


def flatten(data: Any, prefix: str = "") -> Iterable[Tuple[str, float]]:
    if isinstance(data, bool):
        yield prefix or "value", float(data)
    elif isinstance(data, (int, float)):
        if not (isinstance(data, float) and (math.isnan(data) or math.isinf(data))):
            yield prefix or "value", float(data)
    elif isinstance(data, dict):
        for k, v in data.items():
            yield from flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(data, (list, tuple)) and len(data) <= MAX_LIST:
        for i, v in enumerate(data):
            yield from flatten(v, f"{prefix}[{i}]")


Series = Dict[str, Dict[str, Tuple[List[float], List[float]]]]


def load_series(folder: Path, trigger_ns: int) -> Tuple[Series, Dict[str, int]]:
    series: Series = defaultdict(dict)
    counts: Dict[str, int] = defaultdict(int)
    for channel, t_ns, data in iter_messages(folder):
        counts[channel] += 1
        if data is None:
            continue
        rel = (t_ns - trigger_ns) / 1e9
        fields = series[channel]
        for name, v in flatten(data):
            if name not in fields:
                if len(fields) >= MAX_FIELDS_PER_CHANNEL:
                    continue
                fields[name] = ([], [])
            ts, vs = fields[name]
            ts.append(rel)
            vs.append(v)
    return series, counts


def _mean_std(xs: List[float]) -> Tuple[float, float]:
    m = sum(xs) / len(xs)
    var = sum((x - m) ** 2 for x in xs) / max(1, len(xs) - 1)
    return m, math.sqrt(var)


def _roughness(vs: List[float]) -> float:
    """Median absolute sample-to-sample change: grows with oscillation amplitude, ignores steps and ramps."""
    if len(vs) < 3:
        return 0.0
    d = sorted(abs(b - a) for a, b in zip(vs, vs[1:]))
    return d[len(d) // 2]


def _baseline_windows(ts: List[float], vs: List[float]) -> Tuple[float, List[float], List[float]]:
    """Look at the baseline in RECENT_S-long windows, like the recent window.

    Returns ``(drift, plain_stds, rough_stds)``: the RMS change between non-overlapping
    window means (how much a 2 s average wanders on its own), the standard deviation of
    every 2 s window, and the roughness (median sample-to-sample change) of every window.
    """
    pts = [(t, v) for t, v in zip(ts, vs) if t < -RECENT_S]
    if len(pts) < 20:
        return 0.0, [], []
    t_start, t_end = pts[0][0], pts[-1][0]
    step = RECENT_S / 4
    means, plain, detr = [], [], []
    k = 0
    while t_start + k * step + RECENT_S <= t_end + 1e-9:
        lo, hi = t_start + k * step, t_start + k * step + RECENT_S
        w = [v for t, v in pts if lo <= t < hi]
        if len(w) >= 3:
            m, sd = _mean_std(w)
            means.append(m)
            plain.append(sd)
            detr.append(_roughness(w))
        k += 1
    lag = 4  # windows that do not overlap
    diffs = [means[i + lag] - means[i] for i in range(len(means) - lag)]
    drift = math.sqrt(sum(d * d for d in diffs) / len(diffs)) if diffs else 0.0
    return drift, plain, detr


def _window_means(ts: List[float], vs: List[float]) -> List[float]:
    pts = [(t, v) for t, v in zip(ts, vs) if t < -RECENT_S]
    if len(pts) < 20:
        return []
    t0, t1 = pts[0][0], pts[-1][0]
    out, k, step = [], 0, RECENT_S / 4
    while t0 + k * step + RECENT_S <= t1 + 1e-9:
        w = [v for t, v in pts if t0 + k * step <= t < t0 + k * step + RECENT_S]
        if len(w) >= 3:
            out.append(sum(w) / len(w))
        k += 1
    return out


def _outside(x: float, normal: List[float]) -> float:
    """How far ``x`` sits outside the range of normal values, as a ratio (1.0 = inside)."""
    hi, lo = max(normal), min(normal)
    if x > hi:
        return (x + 1e-12) / (hi + 1e-12)
    if x < lo:
        return (lo + 1e-12) / (x + 1e-12)
    return 1.0


Indicator = Dict[str, Any]
"""One leading indicator: channel, field, baseline, recent, change, kind, spread_ratio, score, onset_s."""

MIN_SCORE = 3.0          # a change must score at least this to be reported
RELATIVE_FLOOR = 0.1     # ...and be at least this fraction of the strongest change


def leading_indicators(series: Series, top: int = 6, trigger: Optional[Dict[str, Any]] = None) -> List[Indicator]:
    """Fields whose last ``RECENT_S`` seconds before the trigger differ most from their baseline.

    Each field gets a *level* score (did its average move?) and a *spread* score (does it swing
    wider or go quiet?), see :func:`score_field`. Pass the manifest's ``trigger`` to drop the
    trigger signal's own jump at the trigger moment, which is the event, not a clue.
    """
    found: List[Indicator] = []
    for ch, fields in series.items():
        for name, (ts, vs) in fields.items():
            d = score_field(ts, vs)
            if d is not None:
                found.append({"channel": ch, "field": name, **d})
    if trigger:
        found = [d for d in found if not _is_trigger_itself(d, trigger)]
    found.sort(key=lambda d: float(d["score"]), reverse=True)
    if found:
        # a clue far weaker than the strongest one is usually background drift, not a cause
        floor = RELATIVE_FLOOR * float(found[0]["score"])
        found = [d for d in found if float(d["score"]) >= floor]
    return found[:top]


def score_field(ts: List[float], vs: List[float]) -> Optional[Indicator]:
    """Score one signal (times relative to the trigger, in seconds). ``None`` if it barely changed."""
    base = [v for t, v in zip(ts, vs) if t < -RECENT_S]
    recent = [v for t, v in zip(ts, vs) if -RECENT_S <= t <= 0]
    if len(base) < 10 or len(recent) < 3:
        return None
    mb, sb = _mean_std(base)
    mr, sr_plain = _mean_std(recent)
    scale = sb + 1e-3 * abs(mb) + 1e-9
    drift, plain_stds, rough_stds = _baseline_windows(ts, vs)
    z_level = _level_score(mr - mb, mr, scale, drift, _window_means(ts, vs))
    z_spread, ratio, shape_changed = _spread_score(recent, sr_plain, plain_stds, rough_stds)
    score = min(max(z_level, z_spread), 999.0)
    if score < MIN_SCORE:
        return None
    return {
        "baseline": mb, "recent": mr, "change": mr - mb,
        # a step or ramp widens the spread too; call it "spread" only if the oscillation itself changed
        "kind": "spread" if (z_spread > z_level and shape_changed) else "level",
        "spread_ratio": ratio, "score": score, "onset_s": _onset_time(ts, vs, mb, scale),
    }


def _level_score(delta: float, recent_mean: float, scale: float, drift: float, window_means: List[float]) -> float:
    """How far the average moved, in units the signal's own behaviour makes meaningful.

    Signals that wander on their own (temperatures, batteries) are judged against how much their
    2 s average normally moves (``drift``), not just their sample noise. A move also counts if the
    recent average sits clearly outside every normal 2 s window average.
    """
    z = abs(delta) / max(scale, 1.5 * drift)
    if len(window_means) >= 3:
        hi, lo = max(window_means), min(window_means)
        outside = recent_mean - hi if recent_mean > hi else (lo - recent_mean if recent_mean < lo else 0.0)
        z = max(z, 3.0 * outside / ((hi - lo) + scale))
    return z


def _spread_score(recent: List[float], recent_std: float, plain_stds: List[float],
                  rough_stds: List[float]) -> Tuple[float, float, bool]:
    """Did the signal swing wider (or go quieter) than in EVERY normal 2 s window?

    Returns ``(z_spread, ratio, shape_changed)``. ``shape_changed`` uses roughness (sample-to-sample
    change), which tells an oscillation that changed amplitude apart from a step or ramp.
    """
    if not plain_stds or len(recent) < 8 or max(plain_stds) <= 1e-12:
        return 0.0, 1.0, False
    z, ratio = 0.0, 1.0
    r = _outside(recent_std, plain_stds)
    if r > 1.0:
        z = 3.0 * (r - 1.0)
        ratio = r if recent_std > max(plain_stds) else 1.0 / r
    shape_changed = bool(rough_stds) and max(rough_stds) > 1e-12 and _outside(_roughness(recent), rough_stds) > 1.25
    return z, ratio, shape_changed


def _onset_time(ts: List[float], vs: List[float], baseline: float, scale: float) -> Optional[float]:
    """First time in the last ``LOOKBACK_S`` seconds the signal left its baseline by 3 sigma."""
    for t, v in zip(ts, vs):
        if -LOOKBACK_S <= t <= 0 and abs(v - baseline) > 3 * scale:
            return t
    return None


def _is_trigger_itself(d: Indicator, trigger: Dict[str, Any]) -> bool:
    tch, tf = trigger.get("channel"), trigger.get("field")
    same_signal = d["channel"] == tch and (not tf or d["field"] == tf or str(d["field"]).startswith(str(tf)))
    return bool(same_signal) and (d["onset_s"] is None or float(d["onset_s"]) > -0.1)


def describe_change(d: Dict[str, Any]) -> str:
    if d.get("kind") == "spread":
        r = d["spread_ratio"]
        return f"swung {r:.1f}x wider than baseline" if r >= 1 else f"went {1 / r:.1f}x quieter than baseline"
    verb = "rose" if d["change"] > 0 else "fell"
    return f"{verb} from {_fmt(d['baseline'])} to {_fmt(d['recent'])}"


def integrity(folder: Path, manifest: Dict[str, Any]) -> Dict[str, Any]:
    rec = manifest.get("files", {}).get("recording", {})
    actual = sha256_file(folder / RECORDING)
    hash_ok = actual == rec.get("sha256")
    sig_ok, sig_msg = verify_signature(manifest)
    return {"hash_ok": hash_ok, "sha256": actual, "signed": "signature" in manifest,
            "signature_ok": sig_ok, "signature_msg": sig_msg}


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        if v == 0:
            return "0"
        if abs(v) >= 1e4 or abs(v) < 1e-3:
            return f"{v:.3e}"
        return f"{v:.4g}"
    return str(v)


def _onset(d: Dict[str, Any], unit: str = "") -> str:
    return "" if d.get("onset_s") is None else f"{d['onset_s']:+.2f}{unit}"


def narrative(m: Dict[str, Any], indicators: List[Dict[str, Any]]) -> List[str]:
    trig = m["trigger"]
    robot = m.get("robot", {})
    who = robot.get("id", "the robot")
    model = robot.get("model")
    t0 = trig["time_ns"]
    lines = [
        f"At {trig['time'].replace('T', ' ').replace('Z', ' UTC')}, trigger `{trig['name']}` fired on "
        f"{who}{f' ({model})' if model else ''}: {trig.get('message') or trig['category']}."
    ]
    others = [e for e in m.get("events", []) if not (e["name"] == trig["name"] and e["time_ns"] == t0)]
    if others:
        parts = [f"`{e['name']}` at {(e['time_ns'] - t0) / 1e9:+.2f} s" for e in others]
        noun = "event followed" if len(others) == 1 else "events followed"
        lines.append(f"{len(others)} more {noun} in the capture window: " + ", ".join(parts) + ".")
    if indicators:
        parts = []
        for d in indicators[:3]:
            when = f", starting {abs(d['onset_s']):.2f} s before" if d["onset_s"] is not None else ""
            parts.append(f"`{d['field']}` on {d['channel']} {describe_change(d)}{when}")
        lines.append(f"In the {RECENT_S:g} s before the trigger, the largest shifts from baseline were: "
                     + "; ".join(parts) + ".")
    else:
        lines.append("No recorded signal shifted strongly before the trigger, which points to a sudden "
                     "external cause or a signal that is not being recorded.")
    ctx = m.get("context") or {}
    if ctx:
        lines.append("Operating context: " + ", ".join(f"{k} = {v}" for k, v in ctx.items()) + ".")
    return lines


# ------------------------------------------------------------------ markdown


def render_markdown(m: Dict[str, Any], indicators: List[Dict[str, Any]], integ: Dict[str, Any],
                    counts: Dict[str, int]) -> str:
    t0 = m["trigger"]["time_ns"]
    robot = m.get("robot", {})
    out = [
        f"# {m['title']}",
        "",
        f"**Severity:** {m['severity']} · **Category:** {m['category']} · **Incident:** `{m['incident_id']}`",
        "",
        "## What happened",
        "",
        *[f"{line}" for line in narrative(m, indicators)],
        "",
        "## Robot",
        "",
        "| Field | Value |",
        "| --- | --- |",
        *[f"| {k} | {v} |" for k, v in robot.items()],
        "",
        "## Timeline",
        "",
        "| t (s) | Event | Severity | Detail |",
        "| --- | --- | --- | --- |",
        *[f"| {(e['time_ns'] - t0) / 1e9:+.3f} | {e['name']} | {e['severity']} | {e.get('message', '')} |"
          for e in m.get("events", [])],
        "",
    ]
    if indicators:
        out += [
            "## Leading indicators",
            "",
            "| Channel | Field | Change | Baseline | Last 2 s | Onset (s) | Score |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            *[f"| {d['channel']} | {d['field']} | {describe_change(d)} | {_fmt(d['baseline'])} | {_fmt(d['recent'])} | "
              f"{_onset(d)} | "
              f"{d['score']:.1f} |" for d in indicators],
            "",
        ]
    out += [
        "## Channels",
        "",
        "| Channel | Messages |",
        "| --- | --- |",
        *[f"| {c} | {n} |" for c, n in sorted(counts.items())],
        "",
        "## Integrity",
        "",
        f"- Recording SHA-256: `{integ['sha256']}` ({'matches manifest' if integ['hash_ok'] else 'DOES NOT MATCH'})",
        f"- Signature: {integ['signature_msg']}",
        f"- Chain sequence: {m.get('chain', {}).get('sequence')}",
        "",
        f"Open `{RECORDING}` in any MCAP viewer (Foxglove, PlotJuggler) to replay every channel.",
        "",
    ]
    return "\n".join(out)


# ------------------------------------------------------------------ html


def _downsample(ts: List[float], vs: List[float], n: int = 600) -> Tuple[List[float], List[float]]:
    if len(ts) <= n:
        return ts, vs
    step = len(ts) / n
    idx = [int(i * step) for i in range(n)] + [len(ts) - 1]
    return [ts[i] for i in idx], [vs[i] for i in idx]


def svg_chart(ts: List[float], vs: List[float], t_min: float, t_max: float, post_end: float,
              events: List[Tuple[float, str]], accent: bool, label: str = "signal") -> str:
    W, H, L, R, T, B = 560, 150, 52, 12, 12, 26
    ts, vs = _downsample(ts, vs)
    lo, hi = min(vs), max(vs)
    if hi - lo < 1e-12:
        lo, hi = lo - 1, hi + 1
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    span = max(t_max - t_min, 1e-9)

    def X(t: float) -> float:
        return L + (t - t_min) / span * (W - L - R)

    def Y(v: float) -> float:
        return T + (hi - v) / (hi - lo) * (H - T - B)

    pts = " ".join(f"{X(t):.1f},{Y(v):.1f}" for t, v in zip(ts, vs))
    parts = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="{html.escape(label)}">']
    parts.append(f'<rect x="{X(0):.1f}" y="{T}" width="{max(0.0, X(post_end) - X(0)):.1f}" '
                 f'height="{H - T - B}" class="post"/>')
    for frac in (0, 0.5, 1):
        y = T + frac * (H - T - B)
        val = hi - frac * (hi - lo)
        parts.append(f'<line x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{L - 6}" y="{y + 4:.1f}" class="tick" text-anchor="end">{html.escape(_fmt(val))}</text>')
    step = _nice_step(span)
    t = math.ceil(t_min / step) * step
    while t <= t_max + 1e-9:
        parts.append(f'<text x="{X(t):.1f}" y="{H - 8}" class="tick" text-anchor="middle">{t:+g}s</text>')
        t += step
    for et, label in events:
        if t_min <= et <= t_max:
            parts.append(f'<line x1="{X(et):.1f}" x2="{X(et):.1f}" y1="{T}" y2="{H - B}" class="ev"><title>{html.escape(label)}</title></line>')
    parts.append(f'<line x1="{X(0):.1f}" x2="{X(0):.1f}" y1="{T}" y2="{H - B}" class="trig"/>')
    parts.append(f'<polyline points="{pts}" class="{"line accent" if accent else "line"}"/>')
    parts.append("</svg>")
    return "".join(parts)


def _nice_step(span: float) -> float:
    raw = span / 6
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


_COUNTER_NAMES = ("seq", "sequence", "stamp", "sec", "nanosec", "frame_id", "id")


def _informative(name: str, vs: List[float]) -> bool:
    if len(vs) < 2 or max(vs) - min(vs) < 1e-12:
        return False  # flat line
    leaf = name.rsplit(".", 1)[-1].split("[")[0].lower()
    if leaf in _COUNTER_NAMES or leaf.endswith("_seq") or leaf.endswith("stamp"):
        return False  # counters and timestamps say nothing about the incident
    return True


def _cv(vs: List[float]) -> float:
    m, sd = _mean_std(vs)
    return sd / (abs(m) + sd + 1e-9)


def _pick_fields(series: Series, indicators: List[Dict[str, Any]], trig: Dict[str, Any],
                 limit: int = 12) -> List[Tuple[str, str, bool]]:
    chosen: List[Tuple[str, str, bool]] = []
    seen = set()

    def add(ch: str, f: str, accent: bool) -> None:
        if (ch, f) not in seen and ch in series and f in series[ch]:
            seen.add((ch, f))
            chosen.append((ch, f, accent))

    tch, tf = trig.get("channel"), trig.get("field")
    if tch in series:
        if tf and tf in series[tch]:
            add(tch, tf, True)
        else:
            for f in series[tch]:
                if tf and (f == tf or f.startswith(tf + "[") or f.startswith(tf + ".")):
                    add(tch, f, True)
    for d in indicators:
        add(d["channel"], d["field"], True)
    # fill with the most variable, informative fields of each remaining channel
    for ch, fields in sorted(series.items()):
        useful = [(f, v) for f, v in fields.items() if _informative(f, v[1])]
        best = sorted(useful, key=lambda kv: -_cv(kv[1][1]))
        for f, _ in best[:2]:
            add(ch, f, False)
    return chosen[:limit]


_CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#16181d;--muted:#5d6470;--line:#e4e4e0;--acc:#2563eb;--crit:#dc2626;--maj:#ea580c;--min:#ca8a04;--ok:#16a34a;--post:rgba(220,38,38,.06)}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#171a21;--ink:#e8eaee;--muted:#9aa3b2;--line:#2a2f3a;--acc:#60a5fa;--post:rgba(248,113,113,.08)}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:24px;margin:6px 0 4px}h2{font-size:15px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:30px 0 10px}
.sub{color:var(--muted)}.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;color:#fff;text-transform:uppercase;letter-spacing:.05em}
.critical{background:var(--crit)}.major{background:var(--maj)}.minor{background:var(--min)}.info{background:#64748b}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:18px}
.kpi,.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.kpi b{display:block;font-size:20px}.kpi span{color:var(--muted);font-size:12px}
.story p{margin:6px 0}code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;background:rgba(127,127,127,.12);padding:1px 5px;border-radius:5px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);font-size:13px}th{color:var(--muted);font-weight:600}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(520px,1fr));gap:12px}
.chart{width:100%;height:auto;display:block}.chart .grid{stroke:var(--line)}.chart .tick{fill:var(--muted);font-size:10.5px}
.chart .line{fill:none;stroke:var(--muted);stroke-width:1.4}.chart .accent{stroke:var(--acc);stroke-width:1.8}
.chart .trig{stroke:var(--crit);stroke-width:1.5}.chart .ev{stroke:var(--maj);stroke-dasharray:3 3}.chart .post{fill:var(--post)}
.ctitle{font-size:12.5px;margin-bottom:4px}.ctitle small{color:var(--muted)}
.ok{color:var(--ok);font-weight:600}.bad{color:var(--crit);font-weight:600}
footer{margin-top:40px;color:var(--muted);font-size:12px}
@media print{:root{--bg:#fff;--card:#fff;--ink:#000;--muted:#444;--line:#ccc;--acc:#1d4ed8;--post:rgba(220,38,38,.08)}
body{font-size:11pt}main{max-width:none;padding:0}.grid2{grid-template-columns:1fr 1fr}.card,.kpi,tr{break-inside:avoid}
h2{break-after:avoid}.badge{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
@media (max-width:600px){.grid2{grid-template-columns:1fr}}
"""


def _kpi_label(trig: Dict[str, Any]) -> str:
    msg = str(trig.get("message") or "")
    if " = " in msg and trig.get("threshold") is not None:
        return f"{msg.split(' = ')[0]} {trig['threshold']}"
    return f"{trig.get('field') or trig.get('name', 'trigger')} {trig.get('threshold', '')}".strip()


def _value_at(ts: List[float], vs: List[float], t: float = 0.0) -> Optional[float]:
    """The last value at or before ``t`` (seconds relative to the trigger)."""
    i = bisect.bisect_right(ts, t) - 1
    return vs[i] if i >= 0 else None


def _md_inline(s: str) -> str:
    """Escape, then turn `backticks` into <code>."""
    parts = html.escape(s).split("`")
    return "".join(f"<code>{p}</code>" if i % 2 else p for i, p in enumerate(parts))


def _rows(cells: Iterable[Iterable[str]]) -> str:
    return "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in cells)


def _kv_table(d: Dict[str, Any], empty: str) -> str:
    e = html.escape
    rows = "".join(f"<tr><th>{e(str(k))}</th><td>{e(str(v))}</td></tr>" for k, v in d.items())
    return f'<div class="card"><table>{rows or f"<tr><td>{empty}</td></tr>"}</table></div>'


def _table(title: str, headers: List[str], body: str) -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    return f'<h2>{title}</h2><div class="card"><table><tr>{head}</tr>{body}</table></div>'


def _html_header(m: Dict[str, Any], trig: Dict[str, Any], robot: Dict[str, Any]) -> str:
    e = html.escape
    when = trig["time"].replace("T", " ").replace("Z", " UTC")
    sub = " · ".join(e(str(x)) for x in (when, robot.get("model"), robot.get("site")) if x)
    return (f'<span class="badge {e(m["severity"])}">{e(m["severity"])}</span> '
            f'<span class="sub">{e(m["category"].replace("_", " "))} · {e(m["incident_id"])}</span>'
            f'<h1>{e(m["title"])}</h1><div class="sub">{sub}</div>')


def _html_kpis(m: Dict[str, Any], trig: Dict[str, Any], counts: Dict[str, int]) -> str:
    e, w = html.escape, m["window"]
    kpis = [
        (e(_fmt(trig.get("value", "—"))), e(_kpi_label(trig))),
        (f"{w['pre_seconds']:g}s + {w['post_seconds']:g}s", "captured before + after"),
        (str(len(counts)), "channels"),
        (f"{sum(counts.values()):,}", "messages"),
        (str(len(m.get("events", []))), "events in window"),
    ]
    return '<div class="kpis">' + "".join(f'<div class="kpi"><b>{v}</b><span>{lbl}</span></div>'
                                          for v, lbl in kpis) + "</div>"


def _html_charts(m: Dict[str, Any], series: Series, indicators: List[Dict[str, Any]]) -> str:
    e, trig, w = html.escape, m["trigger"], m["window"]
    t0 = trig["time_ns"]
    t_min, t_max = (w["start_ns"] - t0) / 1e9, (w["end_ns"] - t0) / 1e9
    events = [((ev["time_ns"] - t0) / 1e9, ev["name"]) for ev in m.get("events", [])]
    cards = []
    for ch, f, accent in _pick_fields(series, indicators, trig):
        ts, vs = series[ch][f]
        if len(ts) < 2:
            continue
        at = _value_at(ts, vs)
        facts = f"{len(ts)} pts · range {_fmt(min(vs))}…{_fmt(max(vs))}"
        if at is not None:
            facts = f"at trigger <b>{e(_fmt(at))}</b> · " + facts
        label = f"{f} on {ch} from {t_min:+g} s to {t_max:+g} s"
        cards.append(f'<div class="card"><div class="ctitle"><b>{e(f)}</b> <small>{e(ch)} · {facts}</small></div>'
                     f"{svg_chart(ts, vs, t_min, t_max, t_max, events, accent, label)}</div>")
    return "".join(cards)


def _html_tables(m: Dict[str, Any], indicators: List[Dict[str, Any]]) -> str:
    e, t0 = html.escape, m["trigger"]["time_ns"]
    timeline = _rows(
        (f"{(ev['time_ns'] - t0) / 1e9:+.3f} s", f"<b>{e(ev['name'])}</b>",
         f"<span class='badge {e(ev['severity'])}'>{e(ev['severity'])}</span>", e(ev["category"]),
         e(ev.get("message", "")))
        for ev in m.get("events", []))
    out = _table("Timeline", ["t", "Event", "Severity", "Category", "Detail"], timeline)
    if indicators:
        rows = _rows(
            (e(d["channel"]), f"<code>{e(d['field'])}</code>", e(describe_change(d)), _fmt(d["baseline"]),
             _fmt(d["recent"]), _onset(d, " s"), f"{d['score']:.1f}")
            for d in indicators)
        out += _table("Leading indicators",
                      ["Channel", "Field", "Change", "Baseline", f"Last {RECENT_S:g} s", "Onset", "Score"], rows)
    return out


def _html_integrity(m: Dict[str, Any], integ: Dict[str, Any]) -> str:
    e = html.escape
    hash_part = ('<span class="ok">✓ recording hash matches</span>' if integ["hash_ok"]
                 else '<span class="bad">✗ recording was modified</span>')
    if integ["signature_ok"]:
        sig_cls, sig_mark = "ok", "✓ signed: "
    elif integ["signed"]:
        sig_cls, sig_mark = "bad", "✗ "
    else:
        sig_cls, sig_mark = "", ""
    seq = m.get("chain", {}).get("sequence")
    return (f'<h2>Integrity</h2><div class="card">{hash_part} · '
            f'<span class="{sig_cls}">{sig_mark}{e(integ["signature_msg"])}</span><br>'
            f'<span class="sub">SHA-256 <code>{integ["sha256"]}</code> · chain #{seq}</span></div>')


def render_html(m: Dict[str, Any], series: Series, indicators: List[Dict[str, Any]],
                integ: Dict[str, Any], counts: Dict[str, int]) -> str:
    """A self-contained, single-file HTML report (no scripts, no external assets)."""
    e, trig = html.escape, m["trigger"]
    robot = m.get("robot", {})
    channels = _rows(
        (f"<code>{e(c['name'])}</code>", f"{c['messages']:,}", e(c["encoding"]), str(c.get("dropped_by_memory_limit", 0)))
        for c in m.get("channels", []))
    story = "".join(f"<p>{_md_inline(s)}</p>" for s in narrative(m, indicators))
    version = e(m.get("recorder", {}).get("version", ""))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(m['title'])}</title><style>{_CSS}</style></head>
<body><main>
{_html_header(m, trig, robot)}
{_html_kpis(m, trig, counts)}
<h2>What happened</h2><div class="card story">{story}</div>
{_html_tables(m, indicators)}
<h2>Signals</h2><p class="sub">Red line = trigger. Shaded = post-trigger capture. Dashed = other events.</p><div class="grid2">{_html_charts(m, series, indicators)}</div>
<h2>Robot and context</h2><div class="grid2">{_kv_table(robot, "not set")}{_kv_table(m.get("context") or {}, "no context set")}</div>
{_table("Channels", ["Channel", "Messages", "Encoding", "Dropped (memory cap)"], channels)}
{_html_integrity(m, integ)}
<footer>Generated by robot-blackbox {version}. Replay every channel by opening <code>{RECORDING}</code> in an MCAP viewer such as Foxglove or PlotJuggler. Verify with <code>rbb verify {e(m['incident_id'])}</code>.</footer>
</main></body></html>"""


def write_reports(folder: Path) -> Tuple[Path, Path]:
    folder = Path(folder)
    m = load_manifest(folder)
    series, counts = load_series(folder, m["trigger"]["time_ns"])
    ind = leading_indicators(series, trigger=m["trigger"])
    integ = integrity(folder, m)
    md = folder / "report.md"
    md.write_text(render_markdown(m, ind, integ, counts), encoding="utf-8")
    hp = folder / "report.html"
    hp.write_text(render_html(m, series, ind, integ, counts), encoding="utf-8")
    return hp, md


def summary_json(folder: Path) -> Dict[str, Any]:
    m = load_manifest(folder)
    series, counts = load_series(folder, m["trigger"]["time_ns"])
    return {"manifest": m, "leading_indicators": leading_indicators(series, trigger=m["trigger"]),
            "integrity": integrity(folder, m), "messages": dict(counts)}


if __name__ == "__main__":  # pragma: no cover
    import sys

    if len(sys.argv) > 2 and sys.argv[1] == "--write":
        try:
            write_reports(Path(sys.argv[2]))
        except Exception as exc:
            (Path(sys.argv[2]) / "report_error.txt").write_text(repr(exc), encoding="utf-8")
    else:
        print(json.dumps(summary_json(Path(sys.argv[1])), indent=2, default=str))
