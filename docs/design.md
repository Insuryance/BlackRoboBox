# Design and threat model

## Data path

1. `log(channel, data, t)` encodes `data` to JSON (NaN and inf become strings, numpy arrays become lists), appends it to the channel's ring buffer and runs that channel's triggers. Everything happens under one lock, with no I/O.
2. Each ring buffer keeps `pre_seconds + post_seconds + 1` seconds and stays under its share of `max_memory_mb`. Messages evicted by the memory cap are counted.
3. When a trigger fires, a capture starts. Further events join it until `trigger + post_seconds`.
4. When time passes the deadline (on the next `log`/`tick`, or the 50 ms background ticker), the window `[trigger - pre, trigger + post]` is copied out of the buffers and queued.
5. A background thread writes the MCAP, computes its SHA-256, builds and signs the manifest, updates the chain file, and renders the reports. A failure while writing reports never affects the evidence files.

## Clocks

Timestamps are whatever you pass (`t` in seconds, or nanoseconds for large ints), or wall time by default. The ticker turns wall-clock progress into progress on your clock, so captures complete in simulation and replay too. Out-of-order messages are inserted in order.

## Integrity guarantees

| Attack / accident | Detected by |
| --- | --- |
| Recording edited, truncated or replaced | `files.recording.sha256` mismatch |
| Manifest edited (severity downgraded, events removed) | Signature check fails |
| Whole bundle replaced with one signed by another key | `rbb verify --pubkey <robot key>` |
| An incident deleted from a robot's history | Gap in `chain.sequence` / broken `previous_manifest_sha256` |
| Retention deletes old bundles | Expected. Chain verification starts at the oldest bundle present |

Limits:

- Someone with the robot's private key and write access can forge new history. Protect the key (file mode 600, or a TPM/HSM via a custom `signing_key` object, which is on the roadmap).
- Deleting the **newest** incidents together with the chain file cannot be detected locally. Upload manifests off-robot as they are produced (for example via `on_incident`) if that matters.
- Timestamps come from the robot's clock. Keep it synced with NTP/PTP.

## Non-goals

- It is not a safety function and must not be part of a safety-rated stop chain.
- It does not replace full-time logging for dataset collection. It is the always-on piece that keeps what matters.
