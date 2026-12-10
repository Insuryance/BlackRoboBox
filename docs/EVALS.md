# Evals

**33 of 35 eval cases pass** (2 known gaps documented below) on robot-blackbox 0.1.0. Run them with `python evals/run.py` (a few seconds). CI fails any pull request that breaks a passing case.

Evals are small, hand-labelled cases with a known right answer, run through the real `BlackBox`. They complement [VALIDATION.md](VALIDATION.md), which runs large physics simulations and stress tests. Cases live in [`evals/cases.py`](../evals/cases.py).

| Suite | What it checks | Passed | Known gaps |
| --- | --- | ---: | ---: |
| triggers | Triggers fire exactly when they should, once, at the right time, and never on noise or bad input | 21 / 21 | 0 |
| indicators | The report blames the real precursor, ignores distractors, and abstains when there is no clue | 6 / 8 | 2 |
| narrative | The auto-drafted summary states the facts correctly and honestly | 6 / 6 | 0 |

## Triggers

| Case | Checks that | Result |
| --- | --- | --- |
| `spike_fires_once` | a single force spike above threshold is one incident at the spike | ✅ pass |
| `noise_below_threshold` | noisy signal that never crosses the threshold: no incident | ✅ pass |
| `hold_filters_blip` | for_seconds ignores a 30 ms blip but catches a 300 ms excursion | ✅ pass |
| `norm_reducer` | norm of a 3-vector: only the combined force crosses 80 N | ✅ pass |
| `abs_max_negative` | abs_max catches a large negative effort | ✅ pass |
| `nested_path` | paths reach into nested dicts and lists | ✅ pass |
| `sustained_fires_once` | a motor that stays overheated for 8 s is one incident, not one per cooldown | ✅ pass |
| `repeat_every_option` | repeat_every re-reports a persisting condition on purpose | ✅ pass |
| `reenters_after_clearing` | a second, separate excursion after the first clears is a new incident | ✅ pass |
| `equals_edge_not_level` | a held e-stop is reported once, at the press | ✅ pass |
| `equals_repress_after_release` | press, release, press again 4 s later: two incidents | ✅ pass |
| `equals_string_mode` | mode switch to teleop is a takeover | ✅ pass |
| `equals_true_is_not_one` | a counter reaching 1 must not match value: true | ✅ pass |
| `delta_jump_vs_ramp` | a 0.6 m jump fires; a slow 3 m ramp does not | ✅ pass |
| `stale_gap` | heartbeat silent for 0.8 s fires; a 0.3 s gap does not | ✅ pass |
| `merge_follow_on` | collision then e-stop 150 ms later is ONE incident with both events | ✅ pass |
| `cooldown_suppresses_repeat` | two spikes 1 s apart with 5 s cooldown: one trigger event | ✅ pass |
| `missing_field_and_nan` | messages without the field, NaN or strings never crash or fire | ✅ pass |
| `custom_function` | a custom rule flags NaN in an action vector | ✅ pass |
| `manual_trigger` | bb.trigger() from code records an incident at that time | ✅ pass |
| `out_of_order_messages` | late-arriving messages still land inside the right window | ✅ pass |

## Indicators

| Case | Checks that | Result |
| --- | --- | --- |
| `step_up` | motor current steps up 1.5 s before the stall | ✅ pass |
| `ramp_down` | policy confidence ramps down over the last 2 s | ✅ pass |
| `oscillation_grows` | joint effort swings 3x wider as friction rises (mean unchanged) | ✅ pass |
| `goes_quiet` | wheel velocity stops oscillating: the drive stalled | ✅ pass |
| `low_rate_precursor` | a 5 Hz temperature sensor jumps 1.5 s before the stall | ✅ pass |
| `sudden_no_precursor` | external hit with no warning: the report should not invent a cause | ✅ pass |
| `precursor_among_many_joints` | joint 4 of 7 drifts; the other six keep moving normally | 🟡 known gap: top indicator None, expected ('/joints', 'effort[3]') |
| `slow_precursor_outside_window` | wear starts 6 s before the stall and is already 'normal' by the last 2 s | 🟡 known gap: top indicator None, expected ('/motor', 'current_a') |

## Narrative

| Case | Checks that | Result |
| --- | --- | --- |
| `states_trigger_and_value` | the first sentence names the trigger, field and value | ✅ pass |
| `follow_on_timing` | follow-on events are listed with their time after the trigger | ✅ pass |
| `direction_words` | a falling signal is described as falling | ✅ pass |
| `spread_words` | a widening oscillation is described as swinging wider, not as a level shift | ✅ pass |
| `honest_when_unsure` | with no precursor the report says so instead of guessing | ✅ pass |
| `includes_context` | operating context is part of the story | ✅ pass |

## Adding a case

1. Add a `Case` to `evals/cases.py`: a stream builder (plain Python, deterministic), the triggers, and the expected outcome.
2. Run `python evals/run.py -k <name>`.
3. If it shows a real weakness you can't fix yet, mark it `known_gap=True` and describe it. That's a useful contribution on its own.
