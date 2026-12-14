# Contributing

Thanks for helping robots get a flight recorder. This page gets you from clone to merged PR. It also lists the places where help matters most, picked from a review of the repo through a newcomer's eyes.

## Setup (2 minutes)

```bash
git clone https://github.com/Insuryance/BlackRoboBox && cd BlackRoboBox
pip install -e ".[dev]"        # add ,validation for the MuJoCo simulations
make test                      # unit tests, ~5 s
make evals                     # labelled eval cases, ~1 s
rbb demo --open                # see what the product does
```

`make check` runs everything fast that CI gates on (lint, types, tests, evals). No `make`? Every target in the `Makefile` is a one-line command you can copy. `pre-commit install` runs ruff on every commit.

## Repository map

| Path | What lives there | Touch it when |
| --- | --- | --- |
| `src/robot_blackbox/recorder.py` | `BlackBox`: hot path, captures, writer thread, storm limits | changing how messages flow (keep `log()` free of I/O) |
| `src/robot_blackbox/buffer.py` | GC-free segmented ring buffer | memory or latency work |
| `src/robot_blackbox/triggers.py` | Trigger rules (`threshold`, `equals`, `delta`, `stale`, `custom`) | adding a rule type |
| `src/robot_blackbox/bundle.py` | MCAP writing, manifest, crash-safe commit, hash chain | changing the file format |
| `src/robot_blackbox/signing.py` | SHA-256, Ed25519, manifest canonicalisation | integrity work (read SECURITY.md) |
| `src/robot_blackbox/report.py` | Leading indicators, narrative, HTML/Markdown reports | making reports smarter or clearer |
| `src/robot_blackbox/stats.py` | `rbb stats` fleet statistics | fleet analytics |
| `src/robot_blackbox/cli.py` | the `rbb` command | new commands |
| `src/robot_blackbox/ros2.py` | ROS 2 node | ROS work |
| `schema/` | the open incident schema (JSON Schema) | schema changes (open an issue first) |
| `evals/` | labelled cases with known right answers | **every** behaviour change |
| `validation/` | MuJoCo simulations, fuzzing, crash injection, benchmarks | performance or detection changes |
| `quality/` | quality scorecard and mutation testing | checking how well the tests pin behaviour |
| `examples/` | runnable integrations | showing a new robot stack |

## How changes are checked

| Check | Command | Runs in CI | Fails the build when |
| --- | --- | --- | --- |
| Unit tests + coverage | `make cov` | every push, Linux/macOS/Windows, Python 3.9 to 3.13 | a test fails or coverage drops below 85% |
| Lint | `make lint` | every push | ruff finds an issue |
| Types, security, packaging | `make types security` | every push (quality job) | mypy errors, a bandit finding, a vulnerable dependency, a broken build, or the clean-install demo fails |
| Evals | `make evals` | every push | a passing case starts failing |
| Validation (quick) | `make validate-quick` | every push | a correctness gate fails (timing gates are skipped on shared runners) |
| Validation (full) | `make validate` | before a release | any of the 27 acceptance checks fails |
| Quality scorecard | `python quality/run.py [--mutation]` | before a release | writes docs/QUALITY.md (mutation testing takes ~30 min) |

A useful habit: after changing a module, run `python quality/mutate.py . src/robot_blackbox/<module>.py` and add tests for meaningful survivors.

**Add an eval case for every behaviour you change or bug you fix** (see [docs/EVALS.md](docs/EVALS.md#adding-a-case)). If you find a weakness you can't fix, add it as `known_gap=True`. That's a valuable contribution by itself.

## Where to contribute

Each item is sized to be one PR. Comment on (or open) an issue before starting a large one.

**Good first issues**

1. **Adapters for more stacks.** A `examples/lerobot_record.py` that wraps a real LeRobot control loop; a MAVLink/PX4 bridge (`pymavlink` into `rbb pipe`); an Isaac Sim extension. Copy the shape of `examples/learned_policy_loop.py`.
2. **`rbb stats` filters.** `--since/--until`, `--robot`, and a `--format markdown` output for pasting into weekly reports.
3. **Report polish.** Split `render_html` (the least maintainable function per [docs/QUALITY.md](docs/QUALITY.md)) into a small template plus helpers; then show each charted signal's value at the trigger, link the timeline rows to the charts, and add a print stylesheet.
4. **Type checking.** The package ships `py.typed`; add `mypy --strict` to CI and fix what it finds, one module per PR.
5. **Docs.** A generated API reference (mkdocs plus mkdocstrings) and a "recipes" page (fall detection, takeover logging, policy-version comparisons).

**Help wanted (bigger)**

6. **Make the two known-gap evals pass.** A step on a strongly periodic signal (`precursor_among_many_joints`), and a precursor that started long before the last 2 s (`slow_precursor_outside_window`; probably multi-scale windows). Keep `make validate` green: the wear simulation must not regress (worn joint named first in 98% of runs today). A related open problem: a drifting background signal reaches the report's top 3 in about 15% of simulated stalls, always below the real cause. Cutting that without hiding real secondary clues would be a great PR.
7. **ROS 2 on a real robot.** Run `rbb ros2` on your robot and report what broke; then record raw CDR messages with their schemas (no decode) so images and point clouds are kept at full fidelity.
8. **Upload with an offline queue.** A `robot_blackbox.upload` helper that retries and survives reboots, building on `examples/upload_on_incident.py`.
9. **Camera keyframes.** Save JPEG frames around the trigger as MCAP attachments.
10. **Native core.** A Rust or C++ ring buffer with Python bindings for hard real-time loops.
11. **Schema v1.0.** Operating-hours / exposure fields, so rates per 1,000 hours come from the data itself. Discussion first.

## Rules of thumb

- `BlackBox.log()` is on someone's control loop. No I/O, no allocation-heavy work, no new locks there. Run `python validation/perf.py` if you touch it.
- Losing evidence is the worst bug. Failures after the MCAP is written (reports, callbacks) must never delete or corrupt it.
- Keep dependencies minimal: `mcap`, `cryptography`, `pyyaml`. Anything else goes behind an optional extra and a lazy import.
- Python 3.9+. Read and write files as UTF-8 explicitly (Windows defaults differ).
- A report must never sound more certain than the data. When in doubt, abstain.

## Pull requests

Small PRs get reviewed fastest. Describe what you changed and how you tested it, ideally on a real robot. By contributing you agree your work is licensed under Apache-2.0.
