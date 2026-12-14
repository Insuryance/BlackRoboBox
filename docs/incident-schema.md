# The incident schema (v0.1)

`incident.json` is the part of an incident bundle meant to be shared and compared
across robots, sites and companies. The machine-readable definition is
[`incident-0.1.schema.json`](../src/robot_blackbox/schema/incident-0.1.schema.json)
(JSON Schema 2020-12). Print it with `rbb schema`.

## Design goals

1. **Vendor-neutral.** Any robot, any middleware, any recorder can emit it, not only this project.
2. **Comparable.** A small fixed vocabulary of `category` and `severity` values, plus recommended `robot` keys (`model`, `software_version`, `policy_version`) for fleet-level statistics.
3. **Verifiable.** Evidence files are pinned by hash, and the manifest can be signed and chained.
4. **Small.** Everything heavy lives in the MCAP recording. The manifest is a few KB.

## Fields

| Field | Description |
| --- | --- |
| `schema_version` | `"0.1"` |
| `incident_id` | `<UTC yyyymmddThhmmssZ>_<trigger>_<6 hex>` |
| `occurred_at`, `created_at` | ISO-8601 UTC |
| `category` | collision, e_stop, fall, takeover, fault, near_miss, stall, comms_loss, policy_anomaly, manual, other |
| `severity` | info, minor, major, critical (worst event in the window) |
| `title` | Human-readable one-liner |
| `robot` | `id`, `model`, `manufacturer`, `serial`, `software_version`, `firmware_version`, `policy_version`, `site`, `fleet` (all optional, extensible) |
| `trigger` | The event that started the capture |
| `events[]` | All events in the window: `name`, `type`, `category`, `severity`, `time_ns`, `channel`, `field`, `value`, `threshold`, `message`, `context` |
| `window` | `start_ns`, `end_ns`, `trigger_ns`, `pre_seconds`, `post_seconds` |
| `context` | Operating context at trigger time: `mode` (autonomous / teleop / manual / maintenance), `task`, `operator`, `zone` ... |
| `channels[]` | Per channel: `name`, `encoding`, `messages`, `first_ns`, `last_ns`, `dropped_by_memory_limit` |
| `files.recording` | `path`, `format` (`mcap`), `bytes`, `sha256` |
| `chain` | `sequence` and `previous_manifest_sha256` |
| `recorder` | `name`, `version` |
| `signature` | `algorithm` (`ed25519`), `public_key` (base64), `manifest_sha256`, `value` (base64) |

## Signing rule

`manifest_sha256 = SHA-256(canonical_json(manifest without "signature"))`, where
canonical JSON means sorted keys, no whitespace, UTF-8. The signature is Ed25519
over those 32 bytes. Any implementation in any language can verify it.

### Test vector

Use this to check another implementation (the same vector is pinned in `tests/test_signing.py`). Ed25519 signatures are deterministic, so every implementation must produce exactly these bytes.

- Private key seed (test only): bytes `00 01 02 ... 1f`
- Manifest: `{"schema_version": "0.1", "incident_id": "20261210T031502Z_collision_3f9a1c", "robot": {"id": "arm-07", "site": "Zürich"}, "severity": "critical", "category": "collision"}`
- Canonical JSON (UTF-8, not `\u` escapes):
  `{"category":"collision","incident_id":"20261210T031502Z_collision_3f9a1c","robot":{"id":"arm-07","site":"Zürich"},"schema_version":"0.1","severity":"critical"}`
- `manifest_sha256`: `deda27e9656c7a1e64647b26dbc8e2bd311d161a6e813ee9944cee7e7790df73`
- `public_key`: `A6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg=`
- `value`: `L/8ympTFlXHcZ8LibWTH25y+Vq3EakdJ8hHCWZKVMz22G3KZzcVagJD8n6Bh0o69uUzG8Yw6X6SpVj6nHnhQAg==`

## Recommended categories

| Category | Use for |
| --- | --- |
| `collision` | Unplanned contact with a person, object or the robot itself |
| `e_stop` | Emergency or protective stop |
| `fall` | Robot or payload fell or tipped |
| `takeover` | A human took control (teleop, manual drive, remote assist) |
| `fault` | Hardware/software fault: overheat, driver error, exception |
| `near_miss` | Protective field violation or a person too close, with no contact |
| `stall` | Robot stuck or unable to progress |
| `comms_loss` | Lost heartbeat, network or sensor stream |
| `policy_anomaly` | Learned-policy uncertainty, NaNs, out-of-distribution inputs |
| `manual` | Raised by an operator or by code |
| `other` | Anything else |

## Versioning

Additive changes bump the minor version (0.2). Breaking changes bump the major version.
v1.0 will be frozen after feedback from robot makers, integrators and safety
practitioners, so please open an issue with what your incidents need to capture.
