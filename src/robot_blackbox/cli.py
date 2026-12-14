"""``rbb`` command-line tool."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import webbrowser
from pathlib import Path
from typing import List, Optional

from . import __version__
from .bundle import MANIFEST, find_bundles, load_manifest
from .signing import generate_keypair, load_public_key, manifest_digest, sha256_file, verify_signature

_TTY = (sys.stdout.isatty() or bool(os.environ.get("FORCE_COLOR"))) and os.environ.get("NO_COLOR") is None


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _TTY else s


def green(s: str) -> str:
    return _c("32", s)


def red(s: str) -> str:
    return _c("31", s)


def bold(s: str) -> str:
    return _c("1", s)


def dim(s: str) -> str:
    return _c("2", s)


SEV = {"critical": "1;31", "major": "33", "minor": "36", "info": "2"}


def _resolve(target: str, root: str = "incidents") -> Path:
    p = Path(target)
    if (p / MANIFEST).exists():
        return p
    q = Path(root) / target
    if (q / MANIFEST).exists():
        return q
    matches = [b for b in find_bundles(Path(root)) if target in b.name]
    if len(matches) == 1:
        return matches[0]
    raise SystemExit(f"rbb: error: no incident bundle found for {target!r} (looked in {root}/; see `rbb ls`)")


# ---------------------------------------------------------------- commands


def cmd_demo(a: argparse.Namespace) -> int:
    from .demo import run_demo

    print(bold("Robot Black Box demo") + dim(" · simulating 30 s of a mobile manipulator at 100 Hz ..."))
    folder = run_demo(Path(a.out), sign=not a.no_sign)
    if folder is None:
        print(red("no incident was recorded"))
        return 1
    _print_summary(folder)
    print()
    print(f"  report   {bold(str(folder / 'report.html'))}")
    print(f"  replay   {folder / 'recording.mcap'}  {dim('(open in Foxglove or PlotJuggler)')}")
    print(f"  verify   rbb verify {folder}")
    if a.open:
        webbrowser.open((folder / "report.html").resolve().as_uri())
    return 0


def _print_summary(folder: Path) -> None:
    from .report import leading_indicators, load_series, narrative

    m = load_manifest(folder)
    series, counts = load_series(folder, m["trigger"]["time_ns"])
    ind = leading_indicators(series, trigger=m["trigger"])
    sev = m["severity"]
    print()
    print(f"  {_c(SEV.get(sev, '0'), sev.upper())}  {bold(m['title'])}")
    print(dim(f"  {m['incident_id']} · {sum(counts.values()):,} messages on {len(counts)} channels"))
    print()
    for line in narrative(m, ind):
        print("  " + line.replace("`", ""))
    t0 = m["trigger"]["time_ns"]
    print()
    for e in m.get("events", []):
        dt = dim(f"{(e['time_ns'] - t0) / 1e9:+7.3f}s")
        name = _c(SEV.get(e["severity"], "0"), f"{e['name']:<22}")
        print(f"  {dt}  {name} {e.get('message', '')}")


def cmd_ls(a: argparse.Namespace) -> int:
    bundles = find_bundles(Path(a.dir))
    if not bundles:
        print(dim(f"no incidents in {a.dir}"))
        return 0
    rows = []
    for b in bundles:
        try:
            m = load_manifest(b)
        except (OSError, ValueError):
            continue
        rows.append((m.get("occurred_at", ""), m.get("robot", {}).get("id", ""), m["severity"], m["category"],
                     m["trigger"]["name"], "signed" if m.get("signature") else "unsigned", b.name))
    if a.json:
        print(json.dumps([dict(zip(("occurred_at", "robot", "severity", "category", "trigger", "signed", "id"), r))
                          for r in rows], indent=2))
        return 0
    heads = ("occurred (UTC)", "robot", "severity", "category", "trigger", "sig", "id")
    widths = [max(len(str(x)) for x in col) + 2 for col in zip(heads, *rows)]
    print(bold("".join(f"{h:<{w}}" for h, w in zip(heads, widths))))
    for r in rows:
        cells = [f"{str(c):<{w}}" for c, w in zip(r, widths)]
        cells[2] = _c(SEV.get(r[2], "0"), cells[2])
        cells[6] = dim(cells[6])
        print("".join(cells))
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    folder = _resolve(a.incident, a.dir)
    if a.json:
        from .report import summary_json

        print(json.dumps(summary_json(folder), indent=2, default=str))
        return 0
    _print_summary(folder)
    return 0


def _verify_one(folder: Path, pubkey: Optional[str]) -> bool:
    print(f"{bold(folder.name)}")
    try:
        m = load_manifest(folder)
        rec = m["files"]["recording"]
        rec_path = (folder / str(rec["path"])).resolve()
        # a manifest may only point at files inside its own bundle
        if folder.resolve() not in rec_path.parents:
            raise ValueError(f"recording path escapes the bundle: {rec['path']!r}")
        hash_ok = rec_path.is_file() and sha256_file(rec_path) == rec["sha256"]
        key = load_public_key(pubkey) if pubkey else None
        sig_ok, msg = verify_signature(m, key)
    except Exception as e:  # a malformed or hostile manifest is a failed verification, never a crash
        print(f"  manifest   {red('FAIL unreadable or malformed: ' + str(e)[:120])}")
        return False
    print(f"  recording  {green('OK  sha256 matches') if hash_ok else red('FAIL recording was modified or is missing')}")
    if m.get("signature"):
        print(f"  signature  {green('OK  ' + msg) if sig_ok else red('FAIL ' + msg)}")
    else:
        print(f"  signature  {dim('unsigned (create a key with rbb keygen)')}")
    return hash_ok and (sig_ok or not m.get("signature"))


def _verify_chain(bundles: List[Path]) -> bool:
    ms = []
    for b in bundles:
        try:
            ms.append(load_manifest(b))
        except (OSError, ValueError):
            print(red(f"  unreadable manifest in {b.name}"))
            return False
    try:
        ms.sort(key=lambda m: int(m.get("chain", {}).get("sequence", 0)))
    except (TypeError, ValueError, AttributeError):
        print(red("  chain      FAIL malformed chain fields"))
        return False
    ok = True
    for prev, cur in zip(ms, ms[1:]):
        ps, cs = prev["chain"]["sequence"], cur["chain"]["sequence"]
        if cs != ps + 1:
            print(red(f"  chain gap: sequence {ps} -> {cs} ({cs - ps - 1} incident(s) missing)"))
            ok = False
        elif cur["chain"].get("previous_manifest_sha256") != manifest_digest(prev):
            print(red(f"  chain broken at #{cs}: previous incident was altered or replaced"))
            ok = False
    if ok and len({m["chain"]["sequence"] for m in ms}) != len(ms):
        print(red("  chain      FAIL duplicate sequence numbers (a bundle was copied in or replayed)"))
        ok = False
    if ok:
        print(green(f"  chain      OK  {len(ms)} incidents, sequence {ms[0]['chain']['sequence']}..{ms[-1]['chain']['sequence']}, no gaps"))
    return ok


def cmd_verify(a: argparse.Namespace) -> int:
    target = Path(a.target)
    if (target / MANIFEST).exists():
        bundles = [target]
    elif target.is_dir():
        bundles = find_bundles(target)
    else:
        bundles = [_resolve(a.target)]
    if not bundles:
        print(red(f"no incident bundles in {target}"))
        return 1
    ok = all([_verify_one(b, a.pubkey) for b in bundles])
    from .bundle import find_partial

    partial = find_partial(target) if target.is_dir() else []
    if partial:
        print(dim(f"  note: {len(partial)} unfinished bundle(s) from a crash ({', '.join(p.name for p in partial[:3])})"))
    if len(bundles) > 1:
        ok = _verify_chain(bundles) and ok
    print(green("verified") if ok else red("verification FAILED"))
    return 0 if ok else 2


def cmd_report(a: argparse.Namespace) -> int:
    from .report import write_reports

    folder = _resolve(a.incident, a.dir)
    html_path, md_path = write_reports(folder)
    print(f"wrote {html_path}\nwrote {md_path}")
    if a.open:
        webbrowser.open(html_path.resolve().as_uri())
    return 0


def cmd_keygen(a: argparse.Namespace) -> int:
    out = Path(a.out).expanduser()
    if out.exists() and not a.force:
        print(red(f"{out} exists; use --force to overwrite"))
        return 1
    priv, pub = generate_keypair(out)
    print(f"private key  {priv}  {dim('(keep on the robot, chmod 600)')}")
    print(f"public key   {pub}  {dim('(share with whoever verifies incidents)')}")
    return 0


def cmd_pack(a: argparse.Namespace) -> int:
    folder = _resolve(a.incident, a.dir)
    out = shutil.make_archive(str(Path(a.out or folder.name)), "zip", folder.parent, folder.name)
    print(f"wrote {out}")
    return 0


def cmd_pipe(a: argparse.Namespace) -> int:
    """Language-agnostic input: one JSON object per line on stdin."""
    from .config import blackbox_from_config

    bb = blackbox_from_config(a.config, **({"out_dir": a.out} if a.out else {}))
    n = skipped = 0
    try:
        for lineno, line in enumerate(sys.stdin, 1):
            line = line.strip()
            if not line:
                continue
            # one bad line must never stop the recorder: warn, count, carry on
            try:
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    raise ValueError("expected a JSON object")
                t = msg.get("t")
                if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float))):
                    raise ValueError(f"'t' must be a number of seconds, got {t!r}")
                if "trigger" in msg:
                    bb.trigger(str(msg["trigger"]), message=str(msg.get("message", "")),
                               severity=msg.get("severity", "major"), t=t)
                elif "channel" in msg:
                    bb.log(str(msg["channel"]), msg.get("data"), t=t)
                else:
                    raise ValueError("needs a 'channel' (a message) or a 'trigger' key")
                n += 1
            except (ValueError, TypeError) as e:
                skipped += 1
                if skipped <= 20:
                    print(red(f"line {lineno} skipped: {e}: {line[:80]}"), file=sys.stderr)
                elif skipped == 21:
                    print(red("more skipped lines; not printing each one"), file=sys.stderr)
    except KeyboardInterrupt:
        pass
    finally:
        folders = bb.close()
    print(f"read {n} messages ({skipped} skipped), recorded {len(folders)} incident(s)", file=sys.stderr)
    for f in folders:
        print(f)
    return 0


def cmd_stats(a: argparse.Namespace) -> int:
    from .stats import group, load_all, parse_hours, to_csv, to_table

    ms = load_all([Path(d) for d in a.dirs])
    rows = group(ms, a.by, parse_hours(a.hours))
    if a.format == "json":
        print(json.dumps(rows, indent=2))
    elif a.format == "csv":
        print(to_csv(rows), end="")
    else:
        print(bold(f"{len(ms)} incidents by {a.by}"))
        print(to_table(rows))
    return 0


def cmd_ros2(a: argparse.Namespace) -> int:
    from .ros2 import main as ros_main

    return ros_main(a.config)


def cmd_schema(a: argparse.Namespace) -> int:
    p = Path(__file__).parent / "schema" / "incident-0.1.schema.json"
    print(p.read_text(encoding="utf-8") if not a.path else p)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rbb", description="Robot Black Box: flight recorder and incident reports for robots.")
    p.add_argument("--version", action="version", version=f"robot-blackbox {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("demo", help="simulate a robot collision and record an incident")
    s.add_argument("--out", default="incidents")
    s.add_argument("--open", action="store_true", help="open the HTML report")
    s.add_argument("--no-sign", action="store_true")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("ls", help="list incidents")
    s.add_argument("dir", nargs="?", default="incidents")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("show", help="print what happened in an incident")
    s.add_argument("incident")
    s.add_argument("--dir", default="incidents")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("verify", help="check hashes, signatures and the incident chain")
    s.add_argument("target", nargs="?", default="incidents", help="an incident folder or a folder of incidents")
    s.add_argument("--pubkey", help="robot public key (PEM path or base64) to pin")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("report", help="(re)generate report.html and report.md")
    s.add_argument("incident")
    s.add_argument("--dir", default="incidents")
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("keygen", help="create an Ed25519 signing key for a robot")
    s.add_argument("--out", default="~/.config/rbb/robot.pem")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_keygen)

    s = sub.add_parser("pack", help="zip an incident for sharing")
    s.add_argument("incident")
    s.add_argument("--dir", default="incidents")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_pack)

    s = sub.add_parser("pipe", help="record JSON lines from stdin (any language, any robot)")
    s.add_argument("--config", required=True)
    s.add_argument("--out")
    s.set_defaults(fn=cmd_pipe)

    s = sub.add_parser("stats", help="incident counts and rates across a fleet")
    s.add_argument("dirs", nargs="*", default=["incidents"], help="incident folders (one per robot is fine)")
    from .stats import GROUPS

    s.add_argument("--by", default="category", choices=sorted(GROUPS), help="field to group incidents by")
    s.add_argument("--hours", help="operating hours: '1200' for all, or 'v3.1=800,v3.2=950' per group value")
    s.add_argument("--format", choices=["table", "json", "csv"], default="table")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("ros2", help="run the ROS 2 recorder node")
    s.add_argument("--config", required=True)
    s.set_defaults(fn=cmd_ros2)

    s = sub.add_parser("schema", help="print the incident JSON schema")
    s.add_argument("--path", action="store_true")
    s.set_defaults(fn=cmd_schema)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    parser.add_argument("--debug", action="store_true", help="show full tracebacks")
    args = parser.parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except (ValueError, TypeError, KeyError, OSError) as e:
        if args.debug or os.environ.get("RBB_DEBUG"):
            raise
        msg = str(e) if not isinstance(e, KeyError) else f"missing key {e}"
        print(red(f"rbb: error: {msg}"), file=sys.stderr)
        print(dim("(run with --debug for details)"), file=sys.stderr)
        return 2
    except Exception as e:  # yaml errors and anything unexpected: still no raw traceback by default
        if args.debug or os.environ.get("RBB_DEBUG"):
            raise
        print(red(f"rbb: error: {type(e).__name__}: {e}"), file=sys.stderr)
        print(dim("(run with --debug for details)"), file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
