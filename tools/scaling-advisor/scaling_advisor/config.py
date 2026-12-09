"""The saved Prometheus choice, one per kube context.

Adapted from llm-d-autoscaling-research tools/cv.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


def path() -> Path:
    if os.environ.get("SCALING_ADVISOR_CONFIG"):
        return Path(os.environ["SCALING_ADVISOR_CONFIG"])
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(base) / "llm-d-scaling-advisor" / "config.json"


def load() -> dict:
    p = path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def save(cfg: dict) -> Path:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)
    return p


def get_prometheus(context: str) -> Optional[dict]:
    return load().get("contexts", {}).get(context, {}).get("prometheus")


def set_prometheus(context: str, endpoint: Optional[dict]) -> Path:
    cfg = load()
    ctx = cfg.setdefault("contexts", {}).setdefault(context, {})
    if endpoint is None:
        ctx.pop("prometheus", None)
    else:
        ctx["prometheus"] = endpoint
    return save(cfg)
