# Changelog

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
