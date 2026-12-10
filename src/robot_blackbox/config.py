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
        raise ValueError(f"{path}: unknown sections {sorted(unknown)}; allowed: {sorted(_ALLOWED)}")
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
