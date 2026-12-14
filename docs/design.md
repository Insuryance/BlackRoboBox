# Design and threat model

Every claim here is exercised by the validation suite. See [VALIDATION.md](VALIDATION.md).

## Data path

1. `log(channel, data, t)` encodes `data` to JSON (or, if `data` is `bytes`, stores it as-is on a `raw` channel: serialized ROS messages, JPEG frames, anything opaque). NaN and inf become strings, numpy arrays become lists, unknown objects become their `__dict__` or `str`. It then appends `(t_ns, bytes)` to the channel's buffer and runs that channel's triggers. Everything happens under one lock, with no I/O.
2. **Buffer layout.** Messages are plain `(int, bytes)` tuples grouped into sealed, immutable segments of 256. Python's garbage collector skips such tuples and only walks segments, so a buffer holding millions of messages causes no GC pauses in your loop. A buffer keeps `pre_seconds + post_seconds + 1` seconds (up to a quarter-window more, because eviction drops whole segments). It also stays under its share of `max_memory_mb`, and that accounting includes about 120 B of Python overhead per message, so the cap matches real memory. Messages evicted by the cap are counted in the manifest.
3. When a trigger fires, a capture starts. Further events join it until `trigger + post_seconds`.
4. At the deadline (on the next `log`/`tick`, or from the 50 ms background ticker) the recorder takes a **reference copy** of each buffer's segments under the lock. That's a few thousand pointers, not millions of messages. It then queues the incident.
5. **Writer thread.** It trims to the window while streaming messages into MCAP (zstd, 256 KB chunks), yielding the GIL every 64 messages. It hashes, builds and signs the manifest, and commits the bundle (below). Reports render in a separate low-priority process, so they never compete with your loop for the GIL.
6. **Incident storms.** At most `max_pending` (default 4) incidents may wait for the writer, because each holds the buffer it captured. Beyond that, new incidents are dropped and counted (`status()["incidents_dropped"]`, and `recorder.incidents_dropped_before` in the next manifest). The control loop is never blocked and memory never grows without bound.

## Committing a bundle (crash safety)

1. Write `recording.mcap` and `incident.json` into a hidden `.tmp-<id>/` folder and fsync them.
2. Journal it: the chain file gets a `pending` entry (name, sequence, manifest hash), written atomically and fsynced.
3. Rename `.tmp-<id>` to `<id>`.
4. Move the chain head to the new bundle.

Whichever step a power loss interrupts, the next write repairs the state. A complete pending bundle is rolled forward, an incomplete one is ignored, and the chain never breaks. `rbb verify` reports leftover partial folders. All three crash points are tested by killing the process.

## Clocks

Timestamps are what you pass: `t` in seconds (float), or nanoseconds for ints above 1e14. The default is wall time. The ticker maps wall-clock progress onto your clock, so captures complete in simulation and replay too. Out-of-order messages are inserted in order. If the clock jumps **back** by more than the buffer length (a simulator reset or a replay restart), the buffers are cleared so old history never mixes into new incidents (`status()["clock_resets"]`).

## Integrity guarantees

| Attack / accident | Detected by |
| --- | --- |
| Recording edited, truncated, extended or replaced | `files.recording.sha256` mismatch |
| Manifest edited (severity downgraded, events removed) | Signature check fails |
| Manifest pointing outside its bundle, or malformed | Verification fails cleanly |
| Whole bundle re-signed with another key | `rbb verify --pubkey <robot key>` (**pin the key**) |
| An incident deleted from a robot's history | Gap in `chain.sequence` / broken `previous_manifest_sha256` |
| A bundle copied in from elsewhere, or duplicated | Duplicate sequence or broken link |
| Retention deletes old bundles | Expected. Chain verification starts at the oldest bundle present |

Limits:

- Without `--pubkey`, a verifier trusts the key embedded in the bundle, so an attacker who re-signs a bundle passes. Pin the robot's key whenever evidence matters.
- Someone with the robot's private key and write access can forge new history. Protect the key (file mode 600, or a TPM/HSM via a custom `signing_key` object, which is on the roadmap).
- Deleting the **newest** incidents together with the chain file can't be detected locally. Ship manifests off the robot as they are produced (for example via `on_incident`) if that matters.
- Timestamps come from the robot's clock. Keep it synced with NTP or PTP.

## Real-time considerations

`log()` costs a few microseconds. While an incident is being written, rare calls still take a few milliseconds, because of Python's GIL and garbage collector (measured numbers are in VALIDATION.md). For hard real-time loops:

- call `log()` from a non-real-time thread that drains a lock-free queue fed by the RT loop, or
- run the recorder in its own process and stream to it with `rbb pipe`.

A native core is on the roadmap.

## Non-goals

- It is not a safety function and must not be part of a safety-rated stop chain.
- It doesn't replace full-time logging for dataset collection. It's the always-on piece that keeps what matters.
- It detects only what its triggers can see. In simulation, wrist force and tracking error alone missed 22% of forearm collisions. A model-based joint-torque residual caught all of them. Record the signals your incidents need.
