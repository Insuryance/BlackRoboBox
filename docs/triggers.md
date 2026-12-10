# Triggers

A trigger watches one channel and fires a `TriggerEvent`. The first event starts
a capture. Any other event that fires before `post_seconds` have passed joins the
same incident.

Every trigger accepts:

| Option | Default | Meaning |
| --- | --- | --- |
| `name` | required | Short id, used in the incident folder name |
| `channel` | required (not for `manual`) | Channel or ROS topic to watch |
| `category` | `other` | `collision`, `e_stop`, `fall`, `takeover`, `fault`, `near_miss`, `stall`, `comms_loss`, `policy_anomaly`, `manual`, `other` |
| `severity` | `major` | `info`, `minor`, `major`, `critical` (the incident takes the worst of its events) |
| `cooldown` | `5.0` s | Minimum time between two firings of this trigger |
| `message` | auto | Text for the report; by default it is generated from the values |

## Field paths

`field` reads nested dicts and lists: `wrench.force.x`, `effort[2]`, `pose.pose.position`.
When the field holds several numbers (a list or a dict), `reduce` turns them into one:
`value` (first), `norm`, `max`, `min`, `abs_max`, `mean`, `sum`.

## `threshold`

```yaml
- {name: collision, type: threshold, channel: /wrist/wrench, field: wrench.force, reduce: norm,
   op: ">", value: 80, category: collision, severity: critical}
- {name: fall, type: threshold, channel: /imu/data, field: linear_acceleration.z,
   op: "<", value: 2.0, for_seconds: 0.08, category: fall, severity: critical}
```

`op`: `>`, `>=`, `<`, `<=`, `==`, `!=`. `for_seconds` requires the condition to hold
continuously for that long, which filters out single-sample spikes. Pick it from physics where
you can. A fall of height h takes sqrt(2h/g) seconds, so 100 ms of free fall is about a 5 cm drop.

A threshold fires **once per excursion**. A motor that stays overheated for ten minutes is one
incident. It re-arms when the condition clears (and the cooldown has passed). To be reminded while a
condition persists, set `repeat_every: 60` (seconds).

## `equals`

Fires on the **transition** into a value, so a held e-stop is reported once. Booleans are compared
strictly: `value: true` does not match a counter that reaches `1`.

```yaml
- {name: e_stop, type: equals, channel: /safety/state, field: estop, value: true, category: e_stop}
- {name: takeover, type: equals, channel: /control_mode, field: data, value: teleop, category: takeover, severity: minor}
```

## `delta`

Fires when `max - min` of a field within `window` seconds exceeds `max_change`.

```yaml
- {name: localization_jump, type: delta, channel: /amcl_pose, field: pose.pose.position.x,
   max_change: 0.5, window: 0.2, category: fault}
```

## `stale`

Fires when a channel has been silent for `timeout` seconds. It re-arms when messages resume.
Stale checks run on `tick()`. The background ticker calls it every 50 ms unless you pass `auto_tick=False`.

```yaml
- {name: controller_heartbeat, type: stale, channel: /controller/heartbeat, timeout: 0.5}
```

## `custom` (Python only)

```python
from robot_blackbox import Custom
bb.add_trigger(Custom("action_nan", "/policy",
                      fn=lambda m: "NaN in action" if any(a != a for a in m["action"]) else None,
                      category="policy_anomaly"))
```

Return `True` or a message string to fire. Keep it fast: it runs on every message.

## Manual

```python
bb.trigger("operator_button", message="operator reported smoke", severity="major", zone="B4")
```

Extra keyword arguments are stored as the event's context. In ROS 2, publish a
`std_msgs/String` to `/blackbox/trigger`. In `rbb pipe`, send `{"trigger": "name"}`.

## Writing your own trigger class

Subclass `Trigger`, set `type`, and implement `check(t_ns, data)`. It must return
`self._fire(t_ns, ...)` or `None`. Override `on_tick` for time-based rules.
