<p align="center">
  <img src="https://raw.githubusercontent.com/Insuryance/BlackRoboBox/main/docs/images/logo.svg" alt="Robot Black Box" width="520">
</p>

<p align="center">
  <b>Your robot just failed. Here are the 20 seconds before it happened, already signed, already explained.</b>
</p>

<p align="center">
  <a href="https://github.com/Insuryance/BlackRoboBox/actions/workflows/ci.yml"><img src="https://github.com/Insuryance/BlackRoboBox/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Insuryance/BlackRoboBox/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.9%E2%80%933.13-blue.svg" alt="Python 3.9-3.13">
  <img src="https://img.shields.io/badge/ROS%202-Humble%20%7C%20Jazzy%20%7C%20Kilted-22314E.svg" alt="ROS 2">
  <img src="https://img.shields.io/badge/format-MCAP-orange.svg" alt="MCAP">
  <!-- badge:validation --><a href="https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md"><img src="https://img.shields.io/badge/validation-27%2F27%20checks-brightgreen.svg" alt="validation: 27/27 checks"></a><!-- /badge:validation -->
  <a href="https://github.com/Insuryance/BlackRoboBox/blob/main/docs/QUALITY.md"><img src="https://img.shields.io/badge/quality-mypy%20%7C%20bandit%20%7C%20mutation%20tested-blue.svg" alt="Quality: mypy, bandit, mutation tested"></a>
  <!-- badge:evals --><a href="https://github.com/Insuryance/BlackRoboBox/blob/main/docs/EVALS.md"><img src="https://img.shields.io/badge/evals-33%2F35%20cases-brightgreen.svg" alt="evals: 33/35 cases"></a><!-- /badge:evals -->
</p>

---

Planes have carried flight recorders for decades. Robots that work next to people still mostly don't.

**Robot Black Box** is an always-on flight recorder for any robot. It keeps a rolling buffer of everything your robot senses, decides and does. When something goes wrong (a collision, an e-stop, a fall, a teleop takeover, a crash in your code) it saves the seconds **before and after** as one incident bundle:

- 🎞️ **`recording.mcap`**: every channel in the window. Replay it in Foxglove, PlotJuggler or any MCAP tool.
- 📝 **`report.html` / `report.md`**: an auto-drafted incident report with a timeline, plots and the **leading indicators** that moved before the failure.
- 🔏 **`incident.json`**: a manifest in an **open incident schema**, hashed, Ed25519-signed and hash-chained, so nobody can quietly edit or delete an incident.

It runs in plain Python, inside ROS 2, or behind any language through a JSON pipe. It never blocks your control loop.

<p align="center">
  <img src="https://raw.githubusercontent.com/Insuryance/BlackRoboBox/main/docs/images/terminal.png" alt="rbb demo output" width="880">
</p>

## Try it in 30 seconds

```bash
pip install git+https://github.com/Insuryance/BlackRoboBox    # PyPI release (`pip install robot-blackbox`) coming soon
rbb demo --open
```

The repository is **BlackRoboBox**, the Python package is `robot-blackbox` (`import robot_blackbox`), and the command is `rbb`.

The demo simulates a mobile manipulator at 100 Hz. A tote left in its workcell causes a collision, and the safety system trips the e-stop. You get a real, signed incident bundle, and the report opens in your browser:

<p align="center">
  <img src="https://raw.githubusercontent.com/Insuryance/BlackRoboBox/main/docs/images/report.png" alt="Auto-generated incident report" width="880">
</p>

The report found on its own that the **policy's confidence started falling 2 s before the impact**. That's the clue a person usually spends an afternoon digging out of a 40 GB bag file.

## Why this exists

Every robotics team ends up building some version of "what happened right before it broke?":

- **Recording everything forever** (rosbag on all topics) fills disks, gets switched off in production, and leaves you a haystack.
- **Recording nothing** means a customer emails "your robot hit our shelf at 2:14 am" and you have a log line and a guess.
- **Home-grown scripts** dump some topics, in some format, with no standard way to tell what triggered them or to prove they weren't edited.

Robot Black Box is the missing standard piece: a **ring buffer + trigger rules + a signed, self-describing incident bundle**, which you can drop into any robot in an afternoon.

## Add it to your robot

### Python (any robot, any framework)

```python
from robot_blackbox import BlackBox, Threshold, Equals

bb = BlackBox(robot={"id": "arm-07", "model": "UR10e", "policy_version": "v3.2"},
              pre_seconds=20, post_seconds=5)
bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=80,
                         category="collision", severity="critical"))
bb.add_trigger(Equals("e_stop", "/safety", field="estop", value=True, category="e_stop"))

while running:                                   # your control loop
    bb.log("/joint_states", {"position": q, "effort": tau})
    bb.log("/wrench", {"force": [fx, fy, fz]})
    bb.log("/safety", {"estop": estop_pressed})
```

`log()` takes about **6 µs**. Even while a 260,000-message incident is being saved, 99.99% of calls finish in about a millisecond (measured, see [validation](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md)). Disk writes happen on a background thread, and reports render in a separate low-priority process. Wrap the loop in `with bb:` and any unhandled exception becomes a `fault` incident too.

### ROS 2

```bash
rbb keygen                                       # once per robot: signing key
rbb ros2 --config examples/blackbox.yaml         # or use examples/ros2/blackbox.launch.py
```

The node discovers your topics, converts messages, throttles high-rate topics, and summarises images and point clouds so the buffer stays small. You can fire it by hand (`ros2 topic pub /blackbox/trigger std_msgs/String "data: smoke"`), and it announces each incident on `/blackbox/incident`. See [docs/ros2.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/ros2.md).

### Any language: C++, Rust, Go, PLC gateways

```bash
./my_controller | rbb pipe --config motor.yaml
```

Print one JSON object per line: `{"channel": "/motor/3", "t": 1760000000.12, "data": {"temp_c": 71.5}}`. See [examples/pipe](https://github.com/Insuryance/BlackRoboBox/blob/main/examples/pipe).

### Learned policies (VLA, diffusion, ACT)

Log observations, actions and confidence, then trigger on uncertainty, NaNs or overload. That's the evidence you need when a new policy version misbehaves on the floor. See [examples/learned_policy_loop.py](https://github.com/Insuryance/BlackRoboBox/blob/main/examples/learned_policy_loop.py).

## Triggers

| Type | Fires when | Example |
| --- | --- | --- |
| `threshold` | `reduce(field) <op> value`, optionally held for `for_seconds`; once per excursion (or every `repeat_every` s) | force norm > 80 N; IMU accel < 3 m/s² for 100 ms (fall) |
| `equals` | a field **becomes** a value (edge, not level) | `estop == true`; `control_mode == "teleop"` (takeover) |
| `delta` | a field jumps by more than X within a window | localization x jumps 0.5 m in 200 ms |
| `stale` | a channel goes silent | controller heartbeat missing for 500 ms |
| `custom` | your Python function returns `True` or a message | NaN in the action vector |
| `manual` | `bb.trigger(...)`, the ROS topic, or `{"trigger": ...}` in the pipe | operator button, exception handler |

Reducers: `value`, `norm`, `max`, `min`, `abs_max`, `mean`, `sum`. Fields use paths like `wrench.force.x` or `effort[2]`. Events that fire inside one capture window merge into one incident, so a collision followed by an e-stop is **one** story, not two files. Full reference: [docs/triggers.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/triggers.md).

## What's in an incident

```
incidents/20261210T031502Z_collision_3f9a1c/
├── recording.mcap   # all channels, 20 s before → 5 s after (zstd-compressed)
├── incident.json    # open schema: robot, software + policy version, trigger, events, context, hashes, signature
├── report.html      # timeline, leading indicators, plots (works offline, no JS)
└── report.md        # paste into Jira / Linear / GitHub issues
```

```bash
rbb ls                         # every incident, newest last
rbb show <id>                  # what happened, in the terminal
rbb verify incidents/          # hashes + signatures + chain (catches edited AND deleted incidents)
rbb pack <id>                  # zip it for a customer, an auditor or a vendor
rbb stats fleet/*/ --by policy_version --hours "v3.1=800,v3.2=950"   # incidents per 1,000 h per version
```

### An open incident schema

`incident.json` follows a small, versioned [JSON Schema](https://github.com/Insuryance/BlackRoboBox/blob/main/src/robot_blackbox/schema/incident-0.1.schema.json). It records the robot's identity, its software and **policy version**, the incident's category and severity, the trigger and follow-on events, the capture window, the operating context (autonomous / teleop / manual, task, zone), and the evidence hashes.

A shared schema means incidents can be compared **across robots, sites and vendors**: "how many takeovers per 1,000 hours did v3.2 cause versus v3.1?" becomes a query, not a project. Spec and field guide: [docs/incident-schema.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/incident-schema.md). The schema is v0.1, and we'd like robot makers, integrators and safety people to help shape v1.0. Please open an issue.

### Tamper evidence that holds up

- The recording is pinned by **SHA-256** in the manifest.
- The manifest is signed with the robot's **Ed25519** key (`rbb keygen`). Pin the robot's public key with `--pubkey` whenever evidence matters.
- Each manifest includes the hash of the previous one (a **hash chain**), so a deleted, duplicated or inserted incident shows up.
- Bundles are committed crash-safely (temp folder, write-ahead journal, atomic rename), so a power cut never leaves a half bundle or a broken chain.

In validation, 400 of 400 random recording corruptions, 300 of 300 manifest edits and 10 of 10 deletions were detected, and the chain survived power loss at all three commit steps.

This lets your team, a customer, a safety auditor or an insurer trust that a bundle is exactly what the robot recorded. Details and threat model: [docs/design.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/design.md).

## How it compares

| | Robot Black Box | rosbag2 / `ros2 bag record` | Commercial observability platforms | DIY scripts |
| --- | :---: | :---: | :---: | :---: |
| Always-on ring buffer, saves only what matters | ✅ | ⚠️ manual snapshotting | ✅ | ⚠️ |
| Trigger rules (thresholds, edges, stale, custom) | ✅ | ❌ | ✅ | ⚠️ |
| Pre + post window around the event | ✅ | ❌ | ✅ | ⚠️ |
| Auto-drafted report with leading indicators | ✅ | ❌ | varies | ❌ |
| Open incident schema | ✅ | ❌ | ❌ proprietary | ❌ |
| Signed + hash-chained evidence | ✅ | ❌ | varies | ❌ |
| Works without ROS | ✅ | ❌ | varies | ✅ |
| Runs fully offline, on the robot | ✅ | ✅ | ⚠️ cloud | ✅ |
| Open source, Apache-2.0 | ✅ | ✅ | ❌ | — |

Robot Black Box doesn't replace rosbag2 or your observability stack. It's the small, always-on piece that decides **what to keep** and makes it **trustworthy and comparable**. Its output is standard MCAP, so the rest of your tooling keeps working.

## Validated, not just tested

Every release runs a [validation suite](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md) against the real recorder. It covers physics simulation in MuJoCo with ground truth from the contact solver, fault injection and fuzzing. Results of the latest full run:

<!-- validation-table:start (generated by validation/run_all.py) -->
| | Result |
| --- | --- |
| Simulated arm collisions (>= 30 N, 152 runs) | **98.7% detected**, 0 false alarms in 135 contact-free runs |
| Simulated falls off a platform (75 runs, plus 75 safe runs over bumps) | **100.0% detected**, 0 false alarms |
| Auto-report blames the worn joint before a stall (60 runs) | **98.3%** top-1, wrong joint first 0.0% |
| Tampering: corrupted recordings / edited manifests / deleted incidents | **400/400, 300/300, 10/10** detected |
| Power loss at each step of committing a bundle | chain intact **3/3** |
| `log()` while a 260k-message incident is saved | p99.99 **0.46 ms**, worst 30.2 ms (was 288 ms before validation fixes) |
| Real memory vs `max_memory_mb`; 30-min soak | **1.13x** cap; **2 MB** growth |
| Hostile input (3,000 random messages), 8 logging threads, incident storms | 0 exceptions, bounded memory |

_Measured 2026-12-14 on 2 vCPUs; see [VALIDATION.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md)._
<!-- validation-table:end -->

Validation also found and fixed real bugs, including control-loop stalls, a crash window that broke the chain, a verifier crash on hostile manifests and missed indicators. The full list is in [VALIDATION.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/VALIDATION.md#what-this-validation-changed). Run it yourself: `pip install -e ".[validation]" && python validation/run_all.py`. Code quality (types, security, dependency audit, packaging, mutation testing) is tracked in [QUALITY.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/QUALITY.md).

**Evals** run on every pull request: [hand-labelled cases](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/EVALS.md) with known right answers. Does a trigger fire exactly once at the right moment? Does the report blame the real precursor, ignore distractors, and admit when it has no clue? Current score is in the badge above; known gaps are documented openly as good first issues.

<p align="center"><img src="https://raw.githubusercontent.com/Insuryance/BlackRoboBox/main/docs/images/validation/latency.png" alt="log() latency before and after validation fixes" width="640"></p>

## How it works

```mermaid
flowchart LR
    A[Sensors, commands,<br/>policy outputs] -->|bb.log / ROS 2 / pipe| B[Per-channel ring buffers<br/>GC-free, time + memory bounded]
    A --> T{Trigger rules}
    T -->|fires| C[Capture: wait post_seconds,<br/>merge follow-on events]
    B -->|reference copy| C
    C -->|bounded queue, writer thread| W[Trim window, write MCAP]
    W --> M[Manifest: schema, SHA-256,<br/>hash chain, Ed25519 signature]
    M --> J[Crash-safe commit:<br/>journal + atomic rename]
    J --> R[report.html + report.md<br/>in a low-priority process]
    J --> N[on_incident callback /<br/>/blackbox/incident topic]
```

Throughput on one core of a cloud VM: about **140,000 JointState-sized messages/s** (6.5 µs each) and about 230,000 small ones. Messages dropped by the memory cap are counted in each manifest, so nothing is lost silently. Design details and the threat model are in [docs/design.md](https://github.com/Insuryance/BlackRoboBox/blob/main/docs/design.md).

## Configuration

One YAML file covers the robot identity, buffer sizes, output and retention, the signing key, triggers and ROS 2 topics. See the annotated [examples/blackbox.yaml](https://github.com/Insuryance/BlackRoboBox/blob/main/examples/blackbox.yaml). `${ENV_VARS}` are expanded, so one file can serve a whole fleet.

## FAQ

**Will it slow my control loop?** Typically 6 µs per call. While an incident is saved, 99.99% of calls stay around a millisecond or less (the measured numbers are in the table above). For hard real-time loops, log from a non-RT thread or through `rbb pipe`. A C++ core is on the roadmap.

**What if incidents fire constantly?** At most `max_pending` (default 4) wait for the writer. Extras are dropped and counted in `status()` and the next manifest, so memory stays bounded and the loop is never blocked.

**Will it catch every collision?** Only what your signals can see. In simulation, wrist force and tracking error alone caught 88% of collisions. Adding a model-based joint-torque residual, as collaborative robots do, raised that to 98.7%. Log the signals your incidents need.

**Images and point clouds?** By default the ROS 2 node replaces arrays longer than 256 elements with their length. Set `include_images: true` if you have the memory budget. Native CDR pass-through (no decoding) is on the roadmap.

**Sim time?** Pass your own timestamps (`t=` in seconds). The capture timer maps wall-clock progress onto your clock.

**Is this a safety function?** No. It records and explains. It must never be part of a safety-rated stop chain. It does give you the evidence trail that safety cases, incident reviews and new rules such as the EU Machinery Regulation increasingly expect.

## Roadmap

- [ ] ROS 2 CDR pass-through (record raw messages with schemas, zero decode)
- [ ] C++ / Rust core for real-time loops, with Python bindings
- [ ] Camera keyframes around the trigger (JPEG/H.264 attachments)
- [ ] Upload hooks: S3 / GCS / HTTP with retry and offline queue
- [x] `rbb stats`: incidents per 1,000 operating hours by category, robot and software/policy version
- [ ] LeRobot / Open X-Embodiment export, to turn failures into training data
- [ ] Prometheus metrics and a Grafana dashboard
- [ ] Incident schema v1.0, developed with the community

Vote with 👍 on issues, or open one with what your robot needs.

## Contributing

PRs are very welcome. [CONTRIBUTING.md](https://github.com/Insuryance/BlackRoboBox/blob/main/CONTRIBUTING.md) has a map of the code, how changes are checked, and a list of [good first issues](https://github.com/Insuryance/BlackRoboBox/blob/main/CONTRIBUTING.md#where-to-contribute): adapters (LeRobot, PX4/MAVLink, Isaac Sim), `rbb stats` filters, report polish, and two open eval gaps.

```bash
git clone https://github.com/Insuryance/BlackRoboBox && cd BlackRoboBox
pip install -e ".[dev]" && make test evals
```

If this saves you an afternoon of bag-file archaeology, **please star the repo**. It helps other robotics teams find it.

## License

Apache-2.0. Use it in commercial robots and keep your changes private if you want. Contributions are licensed the same way.
