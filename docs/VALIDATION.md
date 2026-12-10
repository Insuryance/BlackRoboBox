# Validation report

**27 of 27 acceptance checks pass.** Generated 2026-12-10T07:57:32+00:00 for robot-blackbox 0.1.0 on Python 3.13.18, 2 vCPUs, MuJoCo 4.1.0. Reproduce with `python validation/run_all.py`.

Everything below runs the real recorder: same `BlackBox`, triggers, writer thread and file format as on a robot. Ground truth in the simulations comes from the physics engine's contact solver and body state, never from the signals the recorder sees.

## Acceptance checks

| Area | Check | Target | Result | |
| --- | --- | --- | --- | :---: |
| Simulation | Arm collisions >= 30 N detected | >= 95% | 98.7% | ✅ |
| Simulation | False incidents in clear/miss arm runs | 0 | 0 | ✅ |
| Simulation | Collision detection latency p90 | <= 100 ms | 60 ms | ✅ |
| Simulation | Falls detected | >= 95% | 100.0% | ✅ |
| Simulation | False incidents in safe driving runs (with bumps) | 0 | 0 | ✅ |
| Simulation | Fall detection latency p90 | <= 150 ms | 145 ms | ✅ |
| Simulation | Capture window covers 5 s before the event | 100% | 100.0% | ✅ |
| Simulation | Messages inside the window kept (worst incident) | >= 99% | 100.0% | ✅ |
| Simulation | Report names the worn joint as top leading indicator | >= 80% | 98.3% | ✅ |
| Integrity | Corrupted recordings detected | 100% | 100.0% | ✅ |
| Integrity | Edited manifests detected (signed) | 100% | 100.0% | ✅ |
| Integrity | Deleted incidents detected (hash chain) | 100% | 100.0% | ✅ |
| Integrity | Bundle forged with another key, verifier pins robot key | caught | yes | ✅ |
| Integrity | Foreign bundle copied into history | caught | yes | ✅ |
| Reliability | Chain valid after power loss at 3 crash points | 3 / 3 | 3 | ✅ |
| Reliability | Disk full: log() keeps running, no temp files left | yes | yes | ✅ |
| Reliability | Incident storm: memory bounded, overflow counted, chain valid | yes | yes | ✅ |
| Reliability | Exceptions from log() on hostile input | 0 | 0 | ✅ |
| Reliability | Exceptions / lost messages with 8 logging threads | 0 | 0 | ✅ |
| Files | MCAP recordings valid (CRCs, index, counts) | 100% | 100.0% | ✅ |
| Files | Manifests valid against the JSON schema | 100% | 100.0% | ✅ |
| Performance | log() p99.9 latency while saving incidents | <= 1 ms | 0.28 ms | ✅ |
| Performance | log() p99.99 latency while saving incidents | <= 2 ms | 1.19 ms | ✅ |
| Performance | Real memory vs max_memory_mb | <= 1.5x | 1.13x | ✅ |
| Performance | Soak (30 simulated min): memory growth after warm-up | <= 10 MB | 0.0 MB | ✅ |
| Performance | Soak: every incident written and verified | yes | yes | ✅ |
| Compatibility | Unit tests on Python 3.9, 3.10, 3.11, 3.12, 3.13 | 5 / 5 | 5 | ✅ |

## 1. Physics simulation (MuJoCo)

**Arm collisions.** 300 seeded episodes of a 2-joint arm sweeping a workcell at 500 Hz. In *hit* episodes a free-standing obstacle of 0.3 to 8 kg sits in the path, *miss* episodes place it out of reach, *clear* episodes have none. Sensors carry Gaussian noise (0.8 N on the wrist force/torque sensor, 0.3 N·m on joint torques). Three triggers, each calibrated on contact-free motion first, the way an integrator would: wrist force norm > 25 N; joint tracking error > 0.07 rad for 30 ms (2x the worst free-motion error); and a model-based joint-torque residual > 5 N·m for 10 ms, the external-torque observer collaborative robots use (worst contact-free residual: 1.48 N·m).

![Collision detection](images/validation/collisions.png)

- Collisions with >= 30 N peak contact force: **150 of 152 detected** (recall 98.7%). Latency p50 0 ms, p90 60 ms, max 100 ms after first contact.
- Light contacts below 30 N (a light obstacle nudged aside): 9 of 13 produced an incident. These sit below the force threshold by design. Lower it if your robot must record glancing contact.
- False incidents in 135 clear or out-of-reach runs: **0**.
- First contact by link: forearm: 112, tool: 53.
- **Without the torque observer** (wrist force and tracking error only), recall drops to **88.2%**. The misses are forearm hits on light obstacles, which barely load the wrist sensor and that a stiff position controller pushes through without tracking error. The recorder only sees what it is given, so log a torque residual if your robot computes one.

**Falls.** 150 episodes of a 8 kg base driving at 0.4 to 1.2 m/s on a raised platform over 2 to 5 cable-sized bumps (6 to 15 mm). Half drive off the edge, half brake before it. IMU noise 0.15 m/s². Trigger: accelerometer norm < 3 m/s² held for 100 ms. That's free fall long enough to drop g·t²/2 = 4.9 cm, the smallest drop worth calling a fall.

- Falls detected: **75 of 75** (recall 100.0%), p50 110 ms, p90 145 ms after the base leaves the platform.
- False incidents in 75 safe runs with bumps: **0**.
- The first version of this rule used 50 ms. It fired 3 times when the base briefly left the ground over a bump at ~1 m/s, and one such false alarm put the trigger into cooldown just before a real fall (recall 98.7%). Holding for 100 ms removes those hops and costs about 50 ms of latency. Set the hold time from the smallest drop you care about.
- Every incident's window started at least 5 s before the event (pre-window coverage 100.0%), and the worst incident kept 100.0% of the messages logged inside its window.

**Leading indicators (wear to stall).** 60 episodes where bearing friction on one joint, chosen at random, ramps up until tracking error trips a stall trigger. Unrelated signals (cabinet temperature as a random walk, battery voltage noise) are logged as distractors. The check: does the auto-drafted report point at the right joint?

- Worn joint is the **top leading indicator in 98.3%** of stalls, and appears in the top 3 as a raw joint signal (effort, velocity or position) in 100.0%.
- A distractor reached the top 3 in 15.0% of reports. The wrong joint ranked first in 0.0%.
- Time from wear onset to the stall trigger: median 1.9 s.

## 2. Integrity and tamper evidence

- 400 random corruptions of recordings (bit flips, truncation, appended bytes): **400 detected**.
- 300 random edits to signed manifest fields: **300 detected**.
- 10 deletions of an incident from the middle of a history: **10 detected** by the hash chain.
- A bundle edited and re-signed with an attacker's key: caught when the verifier pins the robot's public key (`--pubkey`): **yes**. Without pinning: no, as expected, since the bundle carries its own key. **Always pin the key when evidence matters.**
- A bundle from another robot's history copied in: caught: **yes**.

## 3. Reliability

| Crash point (process killed with `os._exit`) | Visible bundles after crash | Partial folders | Chain valid after restart |
| --- | --- | --- | :---: |
| after the recording is written, before the manifest | 2 | 1 | ✅ |
| after the journal entry, before the folder rename | 2 | 1 | ✅ |
| after the rename, before the chain head moves | 3 | 0 | ✅ |

- **Disk full** during two incident writes: `log()` never raised, 2 write errors were counted, 0 temp folders were left, and the next incident was written normally once space returned.
- **Hostile input:** 3,000 random messages (NaN, inf, 40-digit ints, raw bytes, emoji, NUL bytes, unknown objects, deep nesting, wrong field types for every trigger): 0 exceptions, 18 incidents written, all with reports, verify exit code 0.
- **Threads:** 8 threads x 30,000 messages plus manual triggers from another thread: 0 exceptions, every message counted: yes, 7 incidents verified.
- **Files:** 382 of 382 recordings from the simulations re-read with CRC validation, summary and index present, per-channel counts equal to the manifest (1,709,038 messages). 382 of 382 manifests validate against the JSON schema.
- **Python versions:** 3.9: 36 passed in 5.98s, 3.10: 36 passed in 5.89s, 3.11: 36 passed in 5.89s, 3.12: 36 passed in 5.32s, 3.13: 36 passed in 5.45s.

## 4. Performance

Host: 2 vCPUs (cloud VM), Python 3.13.18. Numbers on a robot's own CPU will differ, so run `python validation/perf.py` there.

**Control-loop latency while incidents are saved** (10 channels x 1000 Hz, 7-DoF JointState messages, 20 s + 5 s window, an incident every 10 s, 60 s run). This is the number that matters next to a control loop: how long can `log()` block while the writer encodes and hashes a 260,000-message incident?

![log() latency](images/validation/latency.png)

| | p50 | p99 | p99.9 | p99.99 | max | stalls > 2 ms / min |
| --- | --- | --- | --- | --- | --- | --- |
| before (first commit) | 9.5 µs | 47 µs | 5263 µs | 6.71 ms | 539 ms | 843 |
| after validation fixes | 9.9 µs | 49 µs | 282 µs | 1.19 ms | 16 ms | 17 |
| host noise (`json.dumps` only) | 7.0 µs | 20 µs | 69 µs | 0.22 ms | 14 ms | 4 |

The remaining rare stalls are Python itself (garbage collection and thread scheduling) on a small, shared VM. For hard real-time loops, call `log()` from a non-real-time thread, or run the recorder in its own process with `rbb pipe`.

**Throughput** (no incidents; `log()` call cost):

| Message | Channels | Rate per channel | Messages/s | p50 | p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| small (wrench, ~60 B) | 1 | 1000 Hz | 125,280 | 4.8 µs | 17.4 µs |
| small (wrench, ~60 B) | 10 | 1000 Hz | 115,131 | 8.5 µs | 27.0 µs |
| small (wrench, ~60 B) | 50 | 200 Hz | 104,930 | 8.6 µs | 26.2 µs |
| medium (7-DoF JointState, ~200 B) | 1 | 1000 Hz | 62,718 | 14.7 µs | 37.3 µs |
| medium (7-DoF JointState, ~200 B) | 10 | 1000 Hz | 82,895 | 11.2 µs | 33.4 µs |
| medium (7-DoF JointState, ~200 B) | 50 | 200 Hz | 90,559 | 10.2 µs | 32.9 µs |
| large (512-float array, ~3 KB) | 1 | 1000 Hz | 7,248 | 136.9 µs | 266.4 µs |
| large (512-float array, ~3 KB) | 10 | 1000 Hz | 7,710 | 119.9 µs | 273.1 µs |
| large (512-float array, ~3 KB) | 50 | 200 Hz | 6,893 | 143.7 µs | 265.7 µs |

**Memory cap** (10 ch x 1000 Hz JointState for 120 s, 60 s requested): `max_memory_mb=64` -> real process growth 72.2 MB (1.13x the cap). The buffer held 20.7 s instead of the 60 s requested and counted 993,280 messages dropped by the cap, which is recorded in each manifest.
Before the validation fixes: 125.4 MB real for the same 64 MB cap (1.96x).

**Soak:** 30 simulated minutes, 7,200,000 messages, an incident every 60 s (91.0 s wall time). 30 of 30 incidents written, 0 write errors, chain verify exit code 0, memory growth after warm-up 0.0 MB.

![Soak memory](images/validation/soak.png)

## What this validation changed

Running these tests found real problems in the first version. All are fixed, with regression tests:

1. **Control-loop stalls up to 128 ms** while an incident was saved. Causes: the buffer was copied under the lock, the writer held the GIL, and millions of buffered messages made garbage collection slow. Fixed with a GC-free segmented buffer, off-lock trimming, a GIL-yielding writer and out-of-process report rendering.
2. **`max_memory_mb` undercounted real memory**, because it ignored per-message overhead. It now accounts for it.
3. **A crash between saving a bundle and updating the chain** broke the chain. There's now a write-ahead journal with roll-forward, tested at three crash points.
4. **`rbb verify` crashed on a hostile manifest**, and a manifest could point outside its own folder. Both now fail verification cleanly. Duplicated or replayed bundles are now flagged.
5. **Leading indicators missed oscillating signals** (a worn joint's effort swings wider rather than shifting) and were fooled by drifting signals. Spread changes are now scored against every normal 2 s window, and level changes against the signal's own drift. Top-1 accuracy went from 0 of 5 to the result above.
6. **A simulator reset or clock jump** mixed old history into new incidents. Buffers now reset when the clock jumps back.

## Limits of this validation

- The simulations are simplified (2-joint arm, sliding base). They test the recorder's logic end to end against physical ground truth, not any specific robot's tuning.
- The ROS 2 node is exercised in CI inside the official `ros:jazzy` image (import and helpers). It hasn't been run against a live robot in this report.
- Timing results come from a shared cloud VM with Python's GIL. Measure on your target hardware.

Raw numbers: `validation/results/results.json`.
