"""Build a BlackBox from a YAML (or dict) config. See ``examples/blackbox.yaml``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Union

import yaml

from .recorder import BlackBox
from .triggers import trigger_from_dict

_ALLOWED = {"robot", "buffer", "output", "signing", "triggers", "ros2", "context"}


def load_config(path: Union[str, Path]) -> Dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    cfg = yaml.safe_load(os.path.expandvars(text)) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    unknown = set(cfg) - _ALLOWED
    if unknown:
        import difflib

        hints = [f"{u!r}" + (f" (did you mean {difflib.get_close_matches(u, list(_ALLOWED), 1)[0]!r}?)"
                             if difflib.get_close_matches(u, list(_ALLOWED), 1) else "") for u in sorted(unknown)]
        raise ValueError(f"{path}: unknown section(s) {', '.join(hints)}; allowed: {', '.join(sorted(_ALLOWED))}")
    for section in ("robot", "buffer", "output", "signing", "ros2", "context"):
        if cfg.get(section) is not None and not isinstance(cfg[section], dict):
            raise ValueError(f"{path}: '{section}' must be a mapping of key: value pairs, got {cfg[section]!r}")
    if cfg.get("triggers") is not None and not isinstance(cfg["triggers"], list):
        raise ValueError(f"{path}: 'triggers' must be a list (each item starts with '- ')")
    for key in ("pre_seconds", "post_seconds", "max_memory_mb"):
        v = (cfg.get("buffer") or {}).get(key)
        if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0):
            raise ValueError(f"{path}: buffer.{key} must be a non-negative number, got {v!r}")
    return cfg


def blackbox_from_config(cfg: Union[str, Path, Dict[str, Any]], **overrides: Any) -> BlackBox:
    if not isinstance(cfg, dict):
        cfg = load_config(cfg)
    buf = cfg.get("buffer", {}) or {}
    out = cfg.get("output", {}) or {}
    sig = cfg.get("signing", {}) or {}
    kwargs: Dict[str, Any] = {
        "robot": cfg.get("robot", {}) or {},
        "out_dir": out.get("dir", "incidents"),
        "pre_seconds": buf.get("pre_seconds", 20.0),
        "post_seconds": buf.get("post_seconds", 5.0),
        "max_memory_mb": buf.get("max_memory_mb", 256.0),
        "reports": out.get("reports", True),
        "keep_last": out.get("keep_last"),
        "compression": out.get("compression", "zstd"),
    }
    key = sig.get("private_key")
    if key:
        kwargs["signing_key"] = str(Path(key).expanduser())
    kwargs.update(overrides)
    bb = BlackBox(**kwargs)
    for spec in cfg.get("triggers", []) or []:
        bb.add_trigger(trigger_from_dict(spec))
    if cfg.get("context"):
        bb.set_context(**cfg["context"])
    return bb
