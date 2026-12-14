# Quality report

Generated 2026-12-14T16:01:21+00:00 for robot-blackbox 0.1.1. Reproduce with `python quality/run.py` (add `--mutation` for mutation testing). Everything except mutation testing also runs in CI on every push.

| Check | Result | |
| --- | --- | :---: |
| Unit tests | 69 passed, 0 failed | ✅ |
| Line coverage | 92.6% (CI gate: 85%) | ✅ |
| Evals | 33/35 pass, 2 documented known gaps | ✅ |
| Lint (ruff) | 0 issues | ✅ |
| Type check (mypy) | 0 errors | ✅ |
| Security scan (bandit) | 0 issues; 3 reviewed and annotated | ✅ |
| Dependency vulnerabilities (pip-audit) | 0 known, 76 packages audited | ✅ |
| Package build + metadata (twine) | passes | ✅ |
| Clean install, run demo, verify | passes | ✅ |
| Mutation testing (core modules) | 120/171 planted bugs caught (70%), up from 85/171 (50%) | ✅ |

## Coverage by module

| Module | Line coverage |
| --- | ---: |
| `cli` | 82.5% |
| `bundle` | 90.6% |
| `triggers` | 92.6% |
| `config` | 93.3% |
| `recorder` | 94.8% |
| `buffer` | 95.6% |
| `report` | 96.0% |
| `ros2` | 96.0% |
| `signing` | 97.0% |
| `stats` | 98.6% |
| `__init__` | 100.0% |
| `demo` | 100.0% |

`ros2`: the node itself needs a ROS 2 install and is excluded from line coverage here; CI imports it inside the official `ros:jazzy` image, and it has not yet run on a live robot (help wanted).

## Mutation testing

Mutation testing plants one small bug at a time (flip `>` to `>=`, `and` to `or`, `True` to `False`, drop a `not`) and checks that the unit tests or evals fail. A sample of 40 sites per module, fixed seed. Survivors are listed in `quality/results/`; some are *equivalent* (performance-tuning constants that change no behaviour).

| Module | Caught now | Caught before this review |
| --- | ---: | ---: |
| `triggers` | 33/40 | 28/40 |
| `signing` | 17/17 | 13/17 |
| `buffer` | 21/40 | 16/40 |
| `bundle` | 23/34 | 10/34 |
| `recorder` | 26/40 | 18/40 |

## Complexity

185 functions; cyclomatic-complexity ranks: A: 134, B: 36, C: 14, E: 1 (A is simplest).

| Most complex | Module | Complexity |
| --- | --- | ---: |
| `run_demo` | `demo` | 34 (E) |
| `load_config` | `config` | 17 (C) |
| `_write_bundle` | `bundle` | 17 (C) |
| `cmd_pipe` | `cli` | 15 (C) |
| `narrative` | `report` | 15 (C) |

Maintainability index by module (0 to 100, higher is easier to change): `report` 7.8, `cli` 19.7, `triggers` 22.3, `recorder` 35.1, `bundle` 39.2, `config` 42.3, `buffer` 45.4, `signing` 49.3, `ros2` 50.8, `demo` 51.5, `stats` 56.5, `__init__` 100.0.

## Package

Wheel 57 KB, source package 136 KB. Screenshots and raw benchmark output stay on GitHub. The README uses absolute links so it renders on PyPI too.

