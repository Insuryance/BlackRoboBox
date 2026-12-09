# Changelog

## 0.1.0 (2026-12-10)

First public release.

- `BlackBox` ring-buffer recorder with pre/post capture windows, merged events and a background writer
- Triggers: `threshold` (with reducers and `for_seconds`), `equals` (edge), `delta`, `stale`, `custom`, manual
- Incident bundles: MCAP recording, `incident.json` in the open incident schema v0.1, SHA-256 pinning, Ed25519 signatures, hash chain
- Auto-drafted `report.html` and `report.md` with timeline, leading indicators and plots
- CLI: `rbb demo | ls | show | verify | report | keygen | pack | pipe | ros2 | schema`
- ROS 2 node with topic discovery, throttling, image summarising, manual trigger and incident topics
- `rbb pipe` for any language through JSON lines
