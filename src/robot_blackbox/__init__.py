"""Robot Black Box: an open flight recorder for robots.

Keeps a rolling buffer of everything your robot sees and does. When something
goes wrong (collision, e-stop, fall, takeover, fault) it saves the seconds
before and after as a signed MCAP bundle with an auto-drafted incident report.
"""

__version__ = "0.1.0"

from .config import blackbox_from_config, load_config  # noqa: E402
from .recorder import BlackBox  # noqa: E402
from .triggers import (  # noqa: E402
    Custom,
    Delta,
    Equals,
    Stale,
    Threshold,
    Trigger,
    TriggerEvent,
    trigger_from_dict,
)

__all__ = [
    "BlackBox",
    "Trigger",
    "TriggerEvent",
    "Threshold",
    "Equals",
    "Delta",
    "Stale",
    "Custom",
    "trigger_from_dict",
    "blackbox_from_config",
    "load_config",
    "__version__",
]
