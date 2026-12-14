"""Trigger rules: decide when something happened that is worth keeping.

Every trigger watches one channel (except ``manual``) and returns a
:class:`TriggerEvent` when it fires. Triggers are cheap: they run on every
message in the control loop, so they only read the fields they need.
"""

from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any, Callable, Dict, List, Optional, Tuple

SEVERITIES = ("info", "minor", "major", "critical")

# Incident categories in the open incident schema. Robots differ, but these
# cover the events teams most often need to reconstruct.
CATEGORIES = (
    "collision",
    "e_stop",
    "fall",
    "takeover",
    "fault",
    "near_miss",
    "stall",
    "comms_loss",
    "policy_anomaly",
    "manual",
    "other",
)

_OPS: Dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


@dataclass
class TriggerEvent:
    name: str
    type: str
    category: str
    severity: str
    t_ns: int
    channel: Optional[str] = None
    field: Optional[str] = None
    value: Any = None
    threshold: Any = None
    message: str = ""
    context: Dict[str, Any] = dc_field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "name": self.name,
            "type": self.type,
            "category": self.category,
            "severity": self.severity,
            "time_ns": self.t_ns,
            "message": self.message,
        }
        for key in ("channel", "field", "value", "threshold"):
            val = getattr(self, key)
            if val is not None:
                d[key] = _jsonable(val)
        if self.context:
            d["context"] = _jsonable(self.context)
        return d


def _jsonable(v: Any) -> Any:
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return str(v)
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


_MISSING = object()


def get_field(data: Any, path: Optional[str]) -> Any:
    """Read ``a.b[2].c`` style paths from nested dicts/lists. Missing -> sentinel."""
    if not path:
        return data
    cur = data
    for part in path.replace("]", "").split("."):
        if part == "":
            continue
        pieces = part.split("[")
        for i, key in enumerate(pieces):
            if i == 0 and key == "":
                continue
            if isinstance(cur, dict):
                if key not in cur:
                    return _MISSING
                cur = cur[key]
            elif isinstance(cur, (list, tuple)):
                try:
                    cur = cur[int(key)]
                except (ValueError, IndexError):
                    return _MISSING
            else:
                cur = getattr(cur, key, _MISSING)
                if cur is _MISSING:
                    return _MISSING
    return cur


def _numbers(value: Any) -> List[float]:
    if isinstance(value, bool):
        return [float(value)]
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        out: List[float] = []
        for v in value.values():
            out.extend(_numbers(v))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            out.extend(_numbers(v))
        return out
    return []


REDUCERS: Dict[str, Callable[[List[float]], float]] = {
    "value": lambda xs: xs[0],
    "norm": lambda xs: math.sqrt(sum(x * x for x in xs)),
    "max": max,
    "min": min,
    "abs_max": lambda xs: max(abs(x) for x in xs),
    "mean": lambda xs: sum(xs) / len(xs),
    "sum": sum,
}


class Trigger:
    """Base class. Subclasses implement :meth:`check`."""

    type = "custom"

    def __init__(
        self,
        name: str,
        channel: Optional[str] = None,
        severity: str = "major",
        category: str = "other",
        cooldown: float = 5.0,
        message: str = "",
    ):
        if severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}, got {severity!r}")
        if category not in CATEGORIES:
            raise ValueError(f"category must be one of {CATEGORIES}, got {category!r}")
        self.name = name
        self.channel = channel
        self.severity = severity
        self.category = category
        self.cooldown_ns = int(cooldown * 1e9)
        self.message = message
        self._last_fired_ns: Optional[int] = None

    def reset(self) -> None:
        """Forget all state (cooldowns, holds, edges). Called when the recorder's clock resets."""
        self._last_fired_ns = None
        for attr in ("_since", "_prev_match", "_in_excursion"):
            if hasattr(self, attr):
                setattr(self, attr, None if attr == "_since" else False)
        if hasattr(self, "_hist"):
            setattr(self, "_hist", [])  # noqa: B010 - only Delta has a history
        if hasattr(self, "_armed"):
            self._armed = True

    def _cooling(self, t_ns: int) -> bool:
        return self._last_fired_ns is not None and t_ns - self._last_fired_ns < self.cooldown_ns

    def _fire(self, t_ns: int, **kw: Any) -> TriggerEvent:
        self._last_fired_ns = t_ns
        return TriggerEvent(
            name=self.name,
            type=self.type,
            category=self.category,
            severity=self.severity,
            t_ns=t_ns,
            channel=self.channel,
            message=kw.pop("message", None) or self.message,
            **kw,
        )

    def on_message(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        if self._cooling(t_ns):
            return None
        return self.check(t_ns, data)

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:  # pragma: no cover
        raise NotImplementedError

    def on_tick(self, now_ns: int, last_seen_ns: Optional[int]) -> Optional[TriggerEvent]:
        return None


class Threshold(Trigger):
    """Fire when ``reduce(field) <op> value``. E.g. force norm > 80 N.

    Fires once per excursion: it re-arms when the condition clears (and the cooldown has passed),
    or repeats every ``repeat_every`` seconds while the condition persists, if set.
    """

    type = "threshold"

    def on_message(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        # always evaluate, so the end of an excursion is noticed even during a cooldown
        return self.check(t_ns, data)

    def __init__(self, name: str, channel: str, field: Optional[str], op: str, value: float,
                 reduce: str = "value", for_seconds: float = 0.0, repeat_every: Optional[float] = None, **kw: Any):
        super().__init__(name, channel, **kw)
        # Fire once when the condition starts; fire again only after it has cleared, or every
        # ``repeat_every`` seconds while it persists (an overheating motor is one incident, not one per cooldown).
        self.repeat_ns = int(repeat_every * 1e9) if repeat_every else None
        if self.repeat_ns is not None and self.cooldown_ns > self.repeat_ns:
            self.cooldown_ns = self.repeat_ns
        self._in_excursion = False
        if op not in _OPS:
            raise ValueError(f"op must be one of {list(_OPS)}")
        if reduce not in REDUCERS:
            raise ValueError(f"reduce must be one of {list(REDUCERS)}")
        self.field = field
        self.op = op
        self.value = value
        self.reduce = reduce
        self.for_ns = int(for_seconds * 1e9)
        self._since: Optional[int] = None

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        raw = get_field(data, self.field)
        if raw is _MISSING:
            return None
        xs = _numbers(raw)
        if not xs:
            return None
        v = REDUCERS[self.reduce](xs)
        if not _OPS[self.op](v, self.value):
            self._since = None
            self._in_excursion = False
            return None
        if self._in_excursion and not (self.repeat_ns and self._last_fired_ns is not None
                                       and t_ns - self._last_fired_ns >= self.repeat_ns):
            return None
        if self.for_ns:
            if self._since is None:
                self._since = t_ns
            if t_ns - self._since < self.for_ns:
                return None
        if self._cooling(t_ns):
            return None
        self._since = None
        self._in_excursion = True
        label = self.field or "value"
        if self.reduce != "value":
            label = f"{self.reduce}({label})"
        return self._fire(
            t_ns, field=self.field, value=round(v, 6), threshold=f"{self.op} {self.value}",
            message=self.message or f"{label} = {v:.4g} {self.op} {self.value}",
        )


class Equals(Trigger):
    """Fire on the transition into ``field == value`` (e.g. e-stop pressed)."""

    type = "equals"

    def __init__(self, name: str, channel: str, field: Optional[str], value: Any, **kw: Any):
        super().__init__(name, channel, **kw)
        self.field = field
        self.value = value
        self._prev_match = False

    def on_message(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        # Track state even while cooling down so a held button is not re-reported.
        return self.check(t_ns, data)

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        raw = get_field(data, self.field)
        if raw is _MISSING:
            return None
        match = _same(raw, self.value)
        fired = match and not self._prev_match
        self._prev_match = match
        if not fired or self._cooling(t_ns):
            return None
        return self._fire(t_ns, field=self.field, value=raw,
                          message=self.message or f"{self.field or 'value'} became {raw!r}")


def _same(a: Any, b: Any) -> bool:
    """Equality that doesn't confuse booleans with numbers (in Python, ``1 == True``)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


class Delta(Trigger):
    """Fire when a field changes by more than ``max_change`` within ``window`` seconds."""

    type = "delta"

    def __init__(self, name: str, channel: str, field: str, max_change: float,
                 window: float = 0.1, reduce: str = "value", **kw: Any):
        super().__init__(name, channel, **kw)
        self.field = field
        self.max_change = max_change
        self.window_ns = int(window * 1e9)
        self.reduce = reduce
        self._hist: List[Tuple[int, float]] = []

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        raw = get_field(data, self.field)
        xs = _numbers(raw) if raw is not _MISSING else []
        if not xs:
            return None
        v = REDUCERS[self.reduce](xs)
        self._hist.append((t_ns, v))
        horizon = t_ns - self.window_ns
        while self._hist and self._hist[0][0] < horizon:
            self._hist.pop(0)
        lo = min(h[1] for h in self._hist)
        hi = max(h[1] for h in self._hist)
        if hi - lo <= self.max_change:
            return None
        self._hist.clear()
        return self._fire(t_ns, field=self.field, value=round(hi - lo, 6),
                          threshold=f"change > {self.max_change} in {self.window_ns / 1e9:g}s",
                          message=self.message or f"{self.field} changed by {hi - lo:.4g} "
                                                  f"within {self.window_ns / 1e9:g}s")


class Stale(Trigger):
    """Fire when a channel goes silent for ``timeout`` seconds (heartbeat or comms loss)."""

    type = "stale"

    def __init__(self, name: str, channel: str, timeout: float, **kw: Any):
        kw.setdefault("category", "comms_loss")
        super().__init__(name, channel, **kw)
        self.timeout_ns = int(timeout * 1e9)
        self._armed = True

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        self._armed = True  # channel is alive again
        return None

    def on_message(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        return self.check(t_ns, data)

    def on_tick(self, now_ns: int, last_seen_ns: Optional[int]) -> Optional[TriggerEvent]:
        if last_seen_ns is None or not self._armed:
            return None
        gap = now_ns - last_seen_ns
        if gap < self.timeout_ns:
            return None
        self._armed = False
        return self._fire(now_ns, value=round(gap / 1e9, 4), threshold=f"> {self.timeout_ns / 1e9:g}s",
                          message=self.message or f"no messages on {self.channel} for {gap / 1e9:.3g}s")


class Custom(Trigger):
    """Wrap any Python callable: ``fn(data) -> bool | str | None``.

    Return ``True`` or a message string to fire.
    """

    type = "custom"

    def __init__(self, name: str, channel: str, fn: Callable[[Any], Any], **kw: Any):
        super().__init__(name, channel, **kw)
        self.fn = fn

    def check(self, t_ns: int, data: Any) -> Optional[TriggerEvent]:
        res = self.fn(data)
        if not res:
            return None
        return self._fire(t_ns, message=res if isinstance(res, str) else self.message)


TRIGGER_TYPES = {
    "threshold": Threshold,
    "equals": Equals,
    "delta": Delta,
    "stale": Stale,
}


def _suggest(word: str, options: List[str]) -> str:
    import difflib

    close = difflib.get_close_matches(word, options, n=1)
    return f" (did you mean {close[0]!r}?)" if close else ""


def _allowed_keys(cls: type) -> List[str]:
    import inspect

    keys = set()
    for c in (cls, Trigger):
        keys |= {p for p in inspect.signature(c).parameters if p not in ("self", "kw", "fn")}
    return sorted(keys | {"type"})


def trigger_from_dict(spec: Dict[str, Any]) -> Trigger:
    """Build a trigger from a config dict (see ``examples/*.yaml``).

    Raises ``ValueError`` with a readable message (and a did-you-mean hint) for config mistakes.
    """
    if not isinstance(spec, dict):
        raise ValueError(f"each trigger must be a mapping, got {spec!r}")
    spec = dict(spec)
    label = spec.get("name", "<unnamed>")
    ttype = spec.pop("type", "threshold")
    cls = TRIGGER_TYPES.get(ttype)
    if cls is None:
        raise ValueError(f"trigger {label!r}: unknown type {ttype!r}{_suggest(str(ttype), list(TRIGGER_TYPES))}; "
                         f"known types: {', '.join(sorted(TRIGGER_TYPES))}")
    if "name" not in spec:
        raise ValueError(f"trigger {spec}: needs a 'name'")
    allowed = _allowed_keys(cls)
    for key in spec:
        if key not in allowed:
            raise ValueError(f"trigger {label!r}: unknown option {key!r}{_suggest(key, allowed)}; "
                             f"{ttype} triggers accept: {', '.join(k for k in allowed if k != 'type')}")
    try:
        return cls(**spec)
    except TypeError as e:  # a required option is missing
        raise ValueError(f"trigger {label!r}: {e}".replace("__init__() ", "")) from None
