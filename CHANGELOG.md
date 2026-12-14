# Changelog

## [Unreleased]

### Fixed
- `bb.trigger()` and `bb.tick()` without a time used wall-clock time. On a robot logging in sim
  or ROS time this looked like a huge clock jump and **cleared the buffer the incident was
  meant to save** (operator buttons and the `with BlackBox(...)` crash handler were affected).
  They now use "now" on the robot's own timebase.
- `rbb ros2` on Ctrl-C: catches rclpy's `ExternalShutdownException`, finishes any capture in
  progress and exits 0.

### Added
- Live ROS 2 integration test in CI: real node, real publishers, collision + manual trigger.
- `integration/ros2/Dockerfile` (any distro via `ROS_DISTRO`), built and smoke-tested in CI.
- Dependabot (pip, Actions, Docker) and CodeQL scanning.
- Report: each chart shows the value at the trigger and the min..max range; charts carry
  accessible labels; a print stylesheet (two charts per row, no split cards).
- `scripts/screenshots.py` regenerates the README report images.

### Changed
- Report: phones get one chart per column (charts used to need 520 px and overflowed).
- `render_html` split into small helpers (complexity D to A); output otherwise unchanged.
- `.coverage` is no longer committed.

## 0.1.1 (2026-12-14)

Quality release: a full review with new static checks, mutation testing and CLI hardening. See [docs/QUALITY.md](docs/QUALITY.md).

**Fixed**
- `log()` with raw `bytes` labelled the channel as JSON in the MCAP file. Byte payloads are now stored as `raw` channels.
- `rbb pipe` crashed on a single malformed line (missing `channel`, non-numeric `t`, non-object JSON). It now skips the line, warns, counts it and keeps recording.
- Config mistakes printed Python tracebacks. `rbb` now prints one clear line with a did-you-mean hint (`thresold` -> `threshold`, unknown options, wrongly shaped sections, negative windows) and exits with code 2. `--debug` shows the traceback.
- `rbb stats --by` rejects unknown fields up front.
- A report subprocess that times out, or an `fsync` that fails, is now logged instead of silently ignored.

**Improved**
- `leading_indicators` refactored into small, documented functions (`score_field`, level and spread scoring). Output verified byte-identical on 40 simulated incidents.
- Type-checks cleanly with mypy; security scan (bandit) clean; no known vulnerabilities in dependencies (pip-audit).
- 65 unit tests (from 36), including a pinned signing test vector that other-language implementations can check against (also in docs/incident-schema.md).
- Mutation testing (`quality/mutate.py`) and a quality scorecard (`quality/run.py` -> docs/QUALITY.md).
- CI: a quality job (mypy, bandit, pip-audit, package build + twine check, clean-install smoke test).
- README renders correctly on PyPI (absolute links); its validation table and badges are generated from the latest results, so they can't go stale. Source package trimmed from 1.4 MB to about 110 KB.


## 0.1.0 (2026-12-10)

First public release, validated end to end (see [docs/VALIDATION.md](docs/VALIDATION.md)).

**Recorder**
- `BlackBox` ring-buffer recorder with pre/post capture windows, merged follow-on events and a background writer
- GC-free segmented buffer: no garbage-collection pauses even with millions of buffered messages
- Window trimming, MCAP encoding and hashing happen off the control loop; reports render in a low-priority child process
- `max_memory_mb` accounts for real per-message overhead; messages dropped by the cap are counted per channel
- Bounded writer queue (`max_pending`): incident storms can't exhaust memory, and dropped incidents are counted
- Clock-jump handling for simulator resets and replays

**Triggers**: `threshold` (reducers, `for_seconds`, once per excursion, `repeat_every`), `equals` (edge, strict booleans), `delta`, `stale`, `custom`, manual; `Trigger.reset()`

**Evidence**
- Incident bundles: MCAP recording, `incident.json` in the open incident schema v0.1, SHA-256 pinning, Ed25519 signatures, hash chain
- Crash-safe commit (temp folder + write-ahead chain journal + atomic rename), tested at three crash points
- `rbb verify` fails cleanly on malformed or path-escaping manifests and flags duplicated or replayed bundles

**Reports**: auto-drafted `report.html` / `report.md` with timeline, plots and leading indicators (level shifts judged against the signal's own drift and every normal 2 s window, spread changes against every normal 2 s window, weak clues dropped, the trigger's own jump never presented as a clue, honest abstention)

**Tools**: `rbb demo | ls | show | verify | report | keygen | pack | stats | pipe | ros2 | schema`; a ROS 2 node; `rbb pipe` for any language; `log(..., t_ns=)`; `BlackBox.wait_until_written()`

**Evals**: 35 labelled cases across triggers, leading indicators and report wording, gated in CI

**Validation**: MuJoCo simulations (collisions, falls, wear), tamper fuzzing, crash injection, disk-full, hostile-input fuzzing, threads, incident storms, latency/memory/soak benchmarks, Python 3.9 to 3.13
