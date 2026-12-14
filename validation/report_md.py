"""Turn validation results into docs/VALIDATION.md plus charts, and check acceptance criteria."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# reference palette (validated categorical order) and text inks
BLUE, ORANGE = "#257de0", "#f47230"
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
CRIT = "#dc3c3d"


# ------------------------------------------------------------------ acceptance criteria

def criteria(r: Dict[str, Any]) -> List[Dict[str, Any]]:
    sim = r["simulation"]
    arm, fall, wear = sim["arm"], sim["fall"], sim["wear"]
    rob, perf = r["robustness"], r["performance"]
    t = rob["tamper"]
    lat = perf["latency_under_incidents"]
    mem = perf["memory"]
    soak = perf["soak"]
    rows = [
        ("Simulation", "Arm collisions >= 30 N detected", ">= 95%", arm["recall"], lambda v: v is not None and v >= 0.95, "pct"),
        ("Simulation", "False incidents in clear/miss arm runs", "0", arm["fp_incidents"], lambda v: v == 0, "int"),
        ("Simulation", "Collision detection latency p90", "<= 100 ms", (arm["latency_ms"] or {}).get("p90"), lambda v: v is not None and v <= 100, "ms"),
        ("Simulation", "Falls detected", ">= 95%", fall["recall"], lambda v: v is not None and v >= 0.95, "pct"),
        ("Simulation", "False incidents in safe driving runs (with bumps)", "0", fall["fp_incidents"], lambda v: v == 0, "int"),
        ("Simulation", "Fall detection latency p90", "<= 150 ms", (fall["latency_ms"] or {}).get("p90"), lambda v: v is not None and v <= 150, "ms"),
        ("Simulation", "Capture window covers 5 s before the event", "100%", min(arm["pre_window_covers_5s_before"] or 0, fall["pre_window_covers_5s_before"] or 0), lambda v: v >= 1.0, "pct"),
        ("Simulation", "Messages inside the window kept (worst incident)", ">= 99%", min(arm["message_completeness_min"] or 0, fall["message_completeness_min"] or 0), lambda v: v >= 0.99, "pct"),
        ("Simulation", "Report names the worn joint as top leading indicator", ">= 80%", wear["top1_correct_joint"], lambda v: v >= 0.8, "pct"),
        ("Integrity", "Corrupted recordings detected", "100%", t["recording_corruption"]["detected"] / t["recording_corruption"]["attempts"], lambda v: v == 1.0, "pct"),
        ("Integrity", "Edited manifests detected (signed)", "100%", t["manifest_edits"]["detected"] / t["manifest_edits"]["attempts"], lambda v: v == 1.0, "pct"),
        ("Integrity", "Deleted incidents detected (hash chain)", "100%", t["deleted_incident"]["detected"] / t["deleted_incident"]["attempts"], lambda v: v == 1.0, "pct"),
        ("Integrity", "Bundle forged with another key, verifier pins robot key", "caught", t["forged_with_other_key"]["caught_with_pinned_key"], lambda v: v is True, "bool"),
        ("Integrity", "Foreign bundle copied into history", "caught", t["foreign_bundle_inserted_caught"], lambda v: v is True, "bool"),
        ("Reliability", "Chain valid after power loss at 3 crash points", "3 / 3", sum(v["chain_valid_after_restart"] for v in rob["crash_recovery"].values()), lambda v: v == 3, "int"),
        ("Reliability", "Disk full: log() keeps running, no temp files left", "yes", (not rob["disk_failure"]["log_raised"]) and rob["disk_failure"]["temp_folders_left"] == 0, lambda v: v is True, "bool"),
        ("Reliability", "Incident storm: memory bounded, overflow counted, chain valid", "yes",
         rob["incident_storm"]["peak_rss_growth_mb"] < 400 and rob["incident_storm"]["verify_exit_code"] == 0
         and rob["incident_storm"]["incidents_written"] > 0, lambda v: v is True, "bool"),
        ("Reliability", "Exceptions from log() on hostile input", "0", rob["input_fuzz"]["exceptions_from_log"], lambda v: v == 0, "int"),
        ("Reliability", "Exceptions / lost messages with 8 logging threads", "0", rob["concurrency"]["exceptions"] + (0 if rob["concurrency"]["all_messages_counted"] else 1), lambda v: v == 0, "int"),
        ("Files", "MCAP recordings valid (CRCs, index, counts)", "100%", rob["mcap_validity"]["valid"] / max(1, rob["mcap_validity"]["files"]), lambda v: v == 1.0, "pct"),
        ("Files", "Manifests valid against the JSON schema", "100%", rob["schema_validity"]["valid"] / max(1, rob["schema_validity"]["manifests"]), lambda v: v == 1.0, "pct"),
        ("Performance", "log() p99.9 latency while saving incidents", "<= 1 ms", lat["p99_9_us"] / 1000, lambda v: v <= 1.0, "ms_from_ms"),
        ("Performance", "log() p99.99 latency while saving incidents", "<= 2 ms", lat["p99_99_us"] / 1000, lambda v: v <= 2.0, "ms_from_ms"),
        ("Performance", "Real memory vs max_memory_mb", "<= 1.5x", mem["rss_over_cap"], lambda v: v <= 1.5, "x"),
        ("Performance", f"Soak ({soak['simulated_minutes']} simulated min): memory growth after warm-up", "<= 10 MB", soak["rss_growth_after_warmup_mb"], lambda v: v is not None and v <= 10, "mb"),
        ("Performance", "Soak: every incident written and verified", "yes", soak["incidents_written"] == soak["incidents_expected"] and soak["verify_exit_code"] == 0, lambda v: v is True, "bool"),
    ]
    pv = rob.get("python_versions", {})
    if pv and "skipped" not in pv:
        passed = sum(1 for v in pv.values() if v.get("exit_code") == 0)
        rows.append(("Compatibility", "Unit tests on Python " + ", ".join(pv), f"{len(pv)} / {len(pv)}", passed,
                     lambda v, n=len(pv): v == n, "int"))
    out = []
    for area, name, target, value, ok, fmt in rows:
        out.append({"area": area, "check": name, "target": target, "value": value, "pass": bool(ok(value)), "fmt": fmt})
    return out


def failures(r: Dict[str, Any]) -> List[str]:
    import os

    # shared CI runners are too noisy for timing gates; correctness gates always apply
    skip = {"Performance"} if os.environ.get("RBB_SKIP_PERF_GATES") else set()
    return [f"{c['check']}: {c['value']}" for c in criteria(r) if not c["pass"] and c["area"] not in skip]


def _fmt(v: Any, fmt: str) -> str:
    if v is None:
        return "n/a"
    if fmt == "pct":
        return f"{v * 100:.1f}%"
    if fmt == "ms":
        return f"{v:.0f} ms"
    if fmt == "ms_from_ms":
        return f"{v:.2f} ms"
    if fmt == "x":
        return f"{v:.2f}x"
    if fmt == "mb":
        return f"{v:.1f} MB"
    if fmt == "bool":
        return "yes" if v else "no"
    return str(v)


# ------------------------------------------------------------------ charts

def _style(ax, title: str, xlabel: str, ylabel: str = "") -> None:
    ax.set_title(title, loc="left", fontsize=11, color=INK, fontweight="bold", pad=10)
    ax.set_xlabel(xlabel, color=INK2, fontsize=9)
    ax.set_ylabel(ylabel, color=INK2, fontsize=9)
    ax.tick_params(colors=INK2, labelsize=8.5, length=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def chart_collisions(r: Dict[str, Any], path: Path) -> None:
    pts = r["simulation"]["arm"].get("peak_force_and_latency", [])
    det = [(f, lat) for f, lat in pts if lat is not None]
    miss = [f for f, lat in pts if lat is None]
    fig, ax = plt.subplots(figsize=(6.4, 3.4), dpi=150)
    if det:
        ax.scatter([d[0] for d in det], [d[1] for d in det], s=22, color=BLUE, edgecolor="white", linewidth=0.8,
                   label=f"detected ({len(det)})", zorder=3)
    if miss:
        ax.scatter(miss, [-15] * len(miss), s=26, marker="x", color=ORANGE, linewidth=1.6,
                   label=f"missed ({len(miss)})", zorder=3)
    ax.axvline(30, color=INK2, linewidth=1, linestyle=(0, (3, 3)))
    ax.set_xscale("log")
    from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator

    ax.xaxis.set_major_locator(FixedLocator([20, 30, 50, 100, 200]))
    ax.xaxis.set_minor_locator(NullLocator())
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
    top = max([d[1] for d in det] + [100]) * 1.18
    ax.set_ylim(-28, top)
    ax.text(29, top * 0.95, "counted as a collision \u2192", color=INK2, fontsize=8, ha="right", va="top")
    ticks = [t for t in range(0, int(top) + 1, 20)]
    ax.set_yticks([-15] + ticks)
    ax.set_yticklabels(["missed"] + [str(t) for t in ticks])
    _style(ax, "Simulated arm collisions: detection latency by peak contact force",
           "peak contact force from the physics engine (N, log scale)", "trigger latency (ms)")
    ax.legend(frameon=False, fontsize=8.5, labelcolor=INK2, loc="upper right", bbox_to_anchor=(1.0, 0.86))
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def chart_latency(r: Dict[str, Any], path: Path) -> None:
    after = r["performance"]["latency_under_incidents"]
    before = (r.get("baseline") or {}).get("latency")
    keys = [("p99_us", "p99"), ("p99_9_us", "p99.9"), ("p99_99_us", "p99.99")]
    labels = [k[1] for k in keys] + ["max"]
    a_vals = [after[k] / 1000 for k, _ in keys] + [after["max_ms"]]
    fig, ax = plt.subplots(figsize=(6.4, 3.0), dpi=150)
    y = list(range(len(labels)))
    h = 0.36
    if before:
        b_vals = [before[k] / 1000 for k, _ in keys] + [before["max_ms"]]
        ax.barh([i + h / 2 + 0.02 for i in y], b_vals, height=h, color=ORANGE, label="before (first commit)")
        for i, v in enumerate(b_vals):
            ax.text(v * 1.08, i + h / 2 + 0.02, f"{v:.2f} ms" if v < 10 else f"{v:.0f} ms", va="center", fontsize=8, color=INK2)
    ax.barh([i - h / 2 - 0.02 for i in y], a_vals, height=h, color=BLUE, label="after validation fixes")
    for i, v in enumerate(a_vals):
        ax.text(v * 1.08, i - h / 2 - 0.02, f"{v:.2f} ms" if v < 10 else f"{v:.0f} ms", va="center", fontsize=8, color=INK2)
    ax.set_yticks(y)
    ax.set_yticklabels(labels)
    ax.invert_yaxis()
    ax.set_xscale("log")
    _style(ax, "log() latency while incidents are being saved", "milliseconds (log scale)")
    ax.set_xlim(right=max(a_vals + (b_vals if before else [])) * 8)
    ax.legend(frameon=False, fontsize=8.5, labelcolor=INK2, loc="upper right")
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def chart_soak(r: Dict[str, Any], path: Path) -> None:
    rss = r["performance"]["soak"]["rss_mb_per_minute"]
    fig, ax = plt.subplots(figsize=(6.4, 2.6), dpi=150)
    ax.plot(range(len(rss)), rss, color=BLUE, linewidth=2)
    ax.set_ylim(0, max(rss) * 1.25)
    _style(ax, "Soak test: process memory over simulated time", "simulated minutes", "RSS (MB)")
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


# ------------------------------------------------------------------ README sync

def readme_table(r: Dict[str, Any]) -> str:
    sim, rob, perf = r["simulation"], r["robustness"], r["performance"]
    arm, fall, wear = sim["arm"], sim["fall"], sim["wear"]
    t = rob["tamper"]
    lat, mem, soak = perf["latency_under_incidents"], perf["memory"], perf["soak"]
    base = (r.get("baseline") or {}).get("latency")
    crash_ok = sum(v["chain_valid_after_restart"] for v in rob["crash_recovery"].values())
    rows = [
        ("| | Result |", None), ("| --- | --- |", None),
        (f"| Simulated arm collisions (>= 30 N, {arm['positives']} runs) | **{_fmt(arm['recall'], 'pct')} detected**, "
         f"{arm['fp_incidents']} false alarms in {arm['negatives']} contact-free runs |", None),
        (f"| Simulated falls off a platform ({fall['positives']} runs, plus {fall['negatives']} safe runs over bumps) | "
         f"**{_fmt(fall['recall'], 'pct')} detected**, {fall['fp_incidents']} false alarms |", None),
        (f"| Auto-report blames the worn joint before a stall ({wear['episodes']} runs) | "
         f"**{_fmt(wear['top1_correct_joint'], 'pct')}** top-1, wrong joint first {_fmt(wear['wrong_joint_ranked_first'], 'pct')} |", None),
        (f"| Tampering: corrupted recordings / edited manifests / deleted incidents | "
         f"**{t['recording_corruption']['detected']}/{t['recording_corruption']['attempts']}, "
         f"{t['manifest_edits']['detected']}/{t['manifest_edits']['attempts']}, "
         f"{t['deleted_incident']['detected']}/{t['deleted_incident']['attempts']}** detected |", None),
        (f"| Power loss at each step of committing a bundle | chain intact **{crash_ok}/{len(rob['crash_recovery'])}** |", None),
        (f"| `log()` while a 260k-message incident is saved | p99.99 **{lat['p99_99_us'] / 1000:.2f} ms**, "
         f"worst {lat['max_ms']:.1f} ms" + (f" (was {base['max_ms']:.0f} ms before validation fixes)" if base else "") + " |", None),
        (f"| Real memory vs `max_memory_mb`; {soak['simulated_minutes']}-min soak | **{mem['rss_over_cap']:.2f}x** cap; "
         f"**{soak['rss_growth_after_warmup_mb']:.0f} MB** growth |", None),
        (f"| Hostile input ({rob['input_fuzz']['messages']:,} random messages), {rob['concurrency']['threads']} logging threads, "
         f"incident storms | {rob['input_fuzz']['exceptions_from_log'] + rob['concurrency']['exceptions']} exceptions, bounded memory |", None),
    ]
    stamp = f"\n\n_Measured {r['generated_at'][:10]} on {r['host']['cpus']} vCPUs; see [VALIDATION.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md)._"
    return "\n".join(x for x, _ in rows) + stamp


def sync_readme(r: Dict[str, Any], readme: Path) -> None:
    import sys

    sys.path.insert(0, str(readme.parent / "quality"))
    from readme_sync import replace_block, set_badge

    cs = criteria(r)
    passed = sum(c["pass"] for c in cs)
    replace_block(readme, "validation-table", readme_table(r))
    set_badge(readme, "validation", "validation", f"{passed}/{len(cs)} checks",
              "brightgreen" if passed == len(cs) else "red",
              "https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md")


# ------------------------------------------------------------------ markdown

def write(r: Dict[str, Any], out: Path, img_dir: Path, rel: str = "images/validation") -> None:
    img_dir.mkdir(parents=True, exist_ok=True)
    chart_collisions(r, img_dir / "collisions.png")
    chart_latency(r, img_dir / "latency.png")
    chart_soak(r, img_dir / "soak.png")
    cs = criteria(r)
    passed = sum(c["pass"] for c in cs)
    sim, rob, perf = r["simulation"], r["robustness"], r["performance"]
    arm, fall, wear = sim["arm"], sim["fall"], sim["wear"]
    lat, mem, soak, noise = perf["latency_under_incidents"], perf["memory"], perf["soak"], perf["machine_noise"]
    base = r.get("baseline") or {}
    L: List[str] = []
    a = L.append
    a("# Validation report")
    a("")
    a(f"**{passed} of {len(cs)} acceptance checks pass.** Generated {r['generated_at']} for robot-blackbox "
      f"{r['version']} on Python {r['host']['python']}, {r['host']['cpus']} vCPUs, MuJoCo {r['host']['mujoco']}"
      f"{' (quick run)' if r.get('quick') else ''}. Reproduce with `python validation/run_all.py`.")
    a("")
    a("Everything below runs the real recorder: same `BlackBox`, triggers, writer thread and file format as on a robot. "
      "Ground truth in the simulations comes from the physics engine's contact solver and body state, never from the "
      "signals the recorder sees.")
    a("")
    a("## Acceptance checks")
    a("")
    a("| Area | Check | Target | Result | |")
    a("| --- | --- | --- | --- | :---: |")
    for c in cs:
        a(f"| {c['area']} | {c['check']} | {c['target']} | {_fmt(c['value'], c['fmt'])} | {'✅' if c['pass'] else '❌'} |")
    a("")
    a("## 1. Physics simulation (MuJoCo)")
    a("")
    a(f"**Arm collisions.** {arm['episodes']} seeded episodes of a 2-joint arm sweeping a workcell at 500 Hz. "
      f"In *hit* episodes a free-standing obstacle of 0.3 to 8 kg sits in the path, *miss* episodes place it out of reach, "
      f"*clear* episodes have none. Sensors carry Gaussian noise (0.8 N on the wrist force/torque sensor, 0.3 N·m on "
      f"joint torques). Three triggers, each calibrated on contact-free motion first, the way an integrator would: "
      f"wrist force norm > 25 N; joint tracking error > 0.07 rad for 30 ms (2x the worst free-motion error); and a "
      f"model-based joint-torque residual > {arm.get('residual_calibration', {}).get('limit_nm', 5):g} N·m for 10 ms, "
      f"the external-torque observer collaborative robots use (worst contact-free residual: "
      f"{arm.get('residual_calibration', {}).get('max_residual_in_contact_free_runs_nm')} N·m).")
    a("")
    a(f"![Collision detection]({rel}/collisions.png)")
    a("")
    lm = arm["latency_ms"] or {}
    a(f"- Collisions with >= 30 N peak contact force: **{arm['tp']} of {arm['positives']} detected** "
      f"(recall {_fmt(arm['recall'], 'pct')}). Latency p50 {lm.get('p50', 0):.0f} ms, p90 {lm.get('p90', 0):.0f} ms, "
      f"max {lm.get('max', 0):.0f} ms after first contact.")
    w = arm["weak_contacts"]
    a(f"- Light contacts below 30 N (a light obstacle nudged aside): {w['detected']} of {w['n']} produced an incident. "
      "These sit below the force threshold by design. Lower it if your robot must record glancing contact.")
    a(f"- False incidents in {arm['negatives']} clear or out-of-reach runs: **{arm['fp_incidents']}**.")
    links = {"g2": "forearm", "tool": "tool", "g1": "upper arm"}
    a(f"- First contact by link: {', '.join(f'{links.get(k, k)}: {v}' for k, v in arm['first_contact_by_link'].items())}.")
    wo = arm.get("without_torque_observer")
    if wo:
        a(f"- **Without the torque observer** (wrist force and tracking error only), recall drops to "
          f"**{_fmt(wo['recall'], 'pct')}**. The misses are forearm hits on light obstacles, which barely load the wrist "
          "sensor and that a stiff position controller pushes through without tracking error. The recorder only sees what "
          "it is given, so log a torque residual if your robot computes one.")
    a("")
    fm = fall["latency_ms"] or {}
    a(f"**Falls.** {fall['episodes']} episodes of a 8 kg base driving at 0.4 to 1.2 m/s on a raised platform over "
      f"2 to 5 cable-sized bumps (6 to 15 mm). Half drive off the edge, half brake before it. IMU noise 0.15 m/s². "
      f"Trigger: accelerometer norm < 3 m/s² held for 100 ms. That's free fall long enough to drop g·t²/2 = 4.9 cm, the smallest drop worth calling a fall.")
    a("")
    a(f"- Falls detected: **{fall['tp']} of {fall['positives']}** (recall {_fmt(fall['recall'], 'pct')}), "
      f"p50 {fm.get('p50', 0):.0f} ms, p90 {fm.get('p90', 0):.0f} ms after the base leaves the platform.")
    a(f"- False incidents in {fall['negatives']} safe runs with bumps: **{fall['fp_incidents']}**.")
    f50 = fall.get("with_50ms_rule")
    if f50:
        a(f"- The first version of this rule used 50 ms. It fired {f50['fp_incidents']} times when the base briefly left "
          f"the ground over a bump at ~1 m/s, and one such false alarm put the trigger into cooldown just before a real fall "
          f"(recall {_fmt(f50['recall'], 'pct')}). Holding for 100 ms removes those hops and costs about 50 ms of latency. "
          "Set the hold time from the smallest drop you care about.")
    a(f"- Every incident's window started at least 5 s before the event (pre-window coverage "
      f"{_fmt(min(arm['pre_window_covers_5s_before'] or 0, fall['pre_window_covers_5s_before'] or 0), 'pct')}), "
      f"and the worst incident kept {_fmt(min(arm['message_completeness_min'] or 0, fall['message_completeness_min'] or 0), 'pct')} "
      "of the messages logged inside its window.")
    a("")
    a(f"**Leading indicators (wear to stall).** {wear['episodes']} episodes where bearing friction on one joint, chosen "
      "at random, ramps up until tracking error trips a stall trigger. Unrelated signals (cabinet temperature as a "
      "random walk, battery voltage noise) are logged as distractors. The check: does the auto-drafted report point at the "
      "right joint?")
    a("")
    a(f"- Worn joint is the **top leading indicator in {_fmt(wear['top1_correct_joint'], 'pct')}** of stalls, and appears in "
      f"the top 3 as a raw joint signal (effort, velocity or position) in {_fmt(wear['top3_has_joint'], 'pct')}.")
    a(f"- A distractor reached the top 3 in {_fmt(wear['top3_contains_distractor'], 'pct')} of reports. The wrong joint "
      f"ranked first in {_fmt(wear['wrong_joint_ranked_first'], 'pct')}.")
    if wear.get("warning_s"):
        a(f"- Time from wear onset to the stall trigger: median {wear['warning_s']['p50']:.1f} s.")
    a("")
    a("## 2. Integrity and tamper evidence")
    a("")
    t = rob["tamper"]
    a(f"- {t['recording_corruption']['attempts']} random corruptions of recordings (bit flips, truncation, appended bytes): "
      f"**{t['recording_corruption']['detected']} detected**.")
    a(f"- {t['manifest_edits']['attempts']} random edits to signed manifest fields: **{t['manifest_edits']['detected']} detected**.")
    a(f"- {t['deleted_incident']['attempts']} deletions of an incident from the middle of a history: "
      f"**{t['deleted_incident']['detected']} detected** by the hash chain.")
    fk = t["forged_with_other_key"]
    a(f"- A bundle edited and re-signed with an attacker's key: caught when the verifier pins the robot's public key "
      f"(`--pubkey`): **{'yes' if fk['caught_with_pinned_key'] else 'no'}**. Without pinning: "
      f"{'yes' if fk['caught_with_self_reported_key'] else 'no, as expected, since the bundle carries its own key'}. "
      "**Always pin the key when evidence matters.**")
    a(f"- A bundle from another robot's history copied in: caught: **{'yes' if t['foreign_bundle_inserted_caught'] else 'no'}**.")
    a("")
    a("## 3. Reliability")
    a("")
    a("| Crash point (process killed with `os._exit`) | Visible bundles after crash | Partial folders | Chain valid after restart |")
    a("| --- | --- | --- | :---: |")
    names = {"mid_write": "after the recording is written, before the manifest",
             "before_rename": "after the journal entry, before the folder rename",
             "before_chain": "after the rename, before the chain head moves"}
    for k, v in rob["crash_recovery"].items():
        a(f"| {names.get(k, k)} | {v['bundles_visible_after_crash']} | {v['hidden_partial_folders']} | "
          f"{'✅' if v['chain_valid_after_restart'] else '❌'} |")
    a("")
    df = rob["disk_failure"]
    a(f"- **Disk full** during two incident writes: `log()` never raised, {df['write_errors_while_full']} write errors were "
      f"counted, {df['temp_folders_left']} temp folders were left, and the next incident was written normally once space "
      "returned.")
    fz = rob["input_fuzz"]
    a(f"- **Hostile input:** {fz['messages']:,} random messages (NaN, inf, 40-digit ints, raw bytes, emoji, NUL bytes, "
      f"unknown objects, deep nesting, wrong field types for every trigger): {fz['exceptions_from_log']} exceptions, "
      f"{fz['incidents']} incidents written, all with reports, verify exit code {fz['verify_exit_code']}.")
    cc = rob["concurrency"]
    a(f"- **Threads:** {cc['threads']} threads x {cc['messages_per_thread']:,} messages plus manual triggers from another "
      f"thread: {cc['exceptions']} exceptions, every message counted: {'yes' if cc['all_messages_counted'] else 'no'}, "
      f"{cc['incidents']} incidents verified.")
    mv, sv = rob["mcap_validity"], rob["schema_validity"]
    a(f"- **Files:** {mv['valid']} of {mv['files']} recordings from the simulations re-read with CRC validation, summary "
      f"and index present, per-channel counts equal to the manifest ({mv['messages_checked']:,} messages). "
      f"{sv['valid']} of {sv['manifests']} manifests validate against the JSON schema.")
    pv = rob.get("python_versions", {})
    if pv and "skipped" not in pv:
        a("- **Python versions:** " + ", ".join(f"{k}: {v['summary']}" for k, v in pv.items()) + ".")
    a("")
    a("## 4. Performance")
    a("")
    a(f"Host: {r['host']['cpus']} vCPUs (cloud VM), Python {r['host']['python']}. Numbers on a robot's own CPU will differ, "
      "so run `python validation/perf.py` there.")
    a("")
    a(f"**Control-loop latency while incidents are saved** ({lat['setup']}). This is the number that matters next to a "
      "control loop: how long can `log()` block while the writer encodes and hashes a 260,000-message incident?")
    a("")
    a(f"![log() latency]({rel}/latency.png)")
    a("")
    a("| | p50 | p99 | p99.9 | p99.99 | max | stalls > 2 ms / min |")
    a("| --- | --- | --- | --- | --- | --- | --- |")
    if base.get("latency"):
        bl = base["latency"]
        a(f"| before (first commit) | {bl['p50_us']:.1f} µs | {bl['p99_us']:.0f} µs | {bl['p99_9_us']:.0f} µs | "
          f"{bl['p99_99_us'] / 1000:.2f} ms | {bl['max_ms']:.0f} ms | {bl['stalls_over_2ms_per_min']:.0f} |")
    a(f"| after validation fixes | {lat['p50_us']:.1f} µs | {lat['p99_us']:.0f} µs | {lat['p99_9_us']:.0f} µs | "
      f"{lat['p99_99_us'] / 1000:.2f} ms | {lat['max_ms']:.0f} ms | {lat['stalls_over_2ms_per_min']:.0f} |")
    a(f"| host noise (`json.dumps` only) | {noise['p50_us']:.1f} µs | {noise['p99_us']:.0f} µs | {noise['p99_9_us']:.0f} µs | "
      f"{noise['p99_99_us'] / 1000:.2f} ms | {noise['max_ms']:.0f} ms | {noise['stalls_over_2ms_per_min_equiv']:.0f} |")
    a("")
    a("The remaining rare stalls are Python itself (garbage collection and thread scheduling) on a small, shared VM. "
      "For hard real-time loops, call `log()` from a non-real-time thread, or run the recorder in its own process "
      "with `rbb pipe`.")
    a("")
    a("**Throughput** (no incidents; `log()` call cost):")
    a("")
    a("| Message | Channels | Rate per channel | Messages/s | p50 | p99 |")
    a("| --- | ---: | ---: | ---: | ---: | ---: |")
    for row in perf["throughput"]:
        a(f"| {row['message']} | {row['channels']} | {row['rate_hz_per_channel']} Hz | {row['msgs_per_s']:,} | "
          f"{row['p50_us']} µs | {row['p99_us']} µs |")
    a("")
    a(f"**Memory cap** ({mem['setup']}): `max_memory_mb={mem['cap_mb']}` -> real process growth {mem['rss_growth_mb']} MB "
      f"({mem['rss_over_cap']}x the cap). The buffer held {mem['seconds_held']:.1f} s instead of the 60 s requested and counted "
      f"{mem['dropped_by_cap']:,} messages dropped by the cap, which is recorded in each manifest.")
    if base.get("memory"):
        bm = base["memory"]
        a(f"Before the validation fixes: {bm['rss_growth_mb']} MB real for the same {bm['cap_mb']} MB cap ({bm['rss_over_cap']}x).")
    a("")
    a(f"**Soak:** {soak['simulated_minutes']} simulated minutes, {soak['messages']:,} messages, an incident every 60 s "
      f"({soak['wall_s']} s wall time). {soak['incidents_written']} of {soak['incidents_expected']} incidents written, "
      f"{soak['write_errors']} write errors, chain verify exit code {soak['verify_exit_code']}, memory growth after warm-up "
      f"{soak['rss_growth_after_warmup_mb']} MB.")
    a("")
    a(f"![Soak memory]({rel}/soak.png)")
    a("")
    a("## What this validation changed")
    a("")
    a("Running these tests found real problems in the first version. All are fixed, with regression tests:")
    a("")
    a("1. **Control-loop stalls up to 128 ms** while an incident was saved. Causes: the buffer was copied under the lock, "
      "the writer held the GIL, and millions of buffered messages made garbage collection slow. Fixed with a GC-free "
      "segmented buffer, off-lock trimming, a GIL-yielding writer and out-of-process report rendering.")
    a("2. **`max_memory_mb` undercounted real memory**, because it ignored per-message overhead. It now accounts for it.")
    a("3. **A crash between saving a bundle and updating the chain** broke the chain. There's now a write-ahead journal with "
      "roll-forward, tested at three crash points.")
    a("4. **`rbb verify` crashed on a hostile manifest**, and a manifest could point outside its own folder. Both now fail "
      "verification cleanly. Duplicated or replayed bundles are now flagged.")
    a("5. **Leading indicators missed oscillating signals** (a worn joint's effort swings wider rather than shifting) and "
      "were fooled by drifting signals. Spread changes are now scored against every normal 2 s window, and level changes "
      "against the signal's own drift. Top-1 accuracy went from 0 of 5 to the result above.")
    a("6. **A simulator reset or clock jump** mixed old history into new incidents. Buffers now reset when the clock jumps back.")
    a("")
    a("## Limits of this validation")
    a("")
    a("- The simulations are simplified (2-joint arm, sliding base). They test the recorder's logic end to end against "
      "physical ground truth, not any specific robot's tuning.")
    a("- The ROS 2 node is exercised in CI inside the official `ros:jazzy` image (import and helpers). It hasn't been run "
      "against a live robot in this report.")
    a("- Timing results come from a shared cloud VM with Python's GIL. Measure on your target hardware.")
    a("")
    a("Raw numbers: `validation/results/results.json`.")
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
