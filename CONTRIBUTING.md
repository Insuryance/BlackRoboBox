# Contributing

Thanks for helping robots get a flight recorder. The most useful contributions right now:

- **Adapters:** Isaac Sim / Isaac Lab, MuJoCo, LeRobot, PX4/ArduPilot (MAVLink), VDA 5050, OPC UA, CAN.
- **Triggers:** new rule types that catch real failures. Please include the incident they would have caught.
- **Report:** better leading-indicator detection and clearer plots.
- **Schema:** fields your incidents need. Open an issue first so v1.0 stays small and agreed.

## Setup

```bash
git clone https://github.com/Insuryance/robot-black-box && cd robot-black-box
pip install -e ".[dev]"
pytest
ruff check src tests examples
rbb demo --open
```

## Validation suite

Changes to the recorder, triggers, bundle format or reports should keep the validation suite green:

```bash
pip install -e ".[dev,validation]"
python validation/run_all.py --quick     # ~2 min smoke run (CI runs this)
python validation/run_all.py             # full run, regenerates docs/VALIDATION.md (~15 min)
```

It runs MuJoCo collision, fall and wear simulations against physical ground truth, tamper fuzzing,
crash injection, hostile-input fuzzing and latency/memory benchmarks, then checks the acceptance criteria.

## Rules of thumb

- `BlackBox.log()` is on someone's control loop. No I/O, no allocation-heavy work, no new locks there.
- Losing evidence is the worst bug. Failures after the MCAP is written (reports, callbacks) must never delete or corrupt it.
- Keep dependencies minimal: `mcap`, `cryptography`, `pyyaml`. Anything else goes behind an optional extra.
- Python 3.9+. Add a test for every behaviour change.

## Pull requests

Small PRs get reviewed fastest. Describe what you changed and how you tested it, ideally on a real robot.
By contributing you agree your work is licensed under Apache-2.0.
