"""The saved Prometheus choice, one per kube context, and the saved stacks.

Adapted from llm-d-autoscaling-research tools/cv.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Optional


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


# A saved stack names what the advisor watches: the kube context, the InferencePool's
# namespace and name, its EPP, the Prometheus to read (None: the context's), and the
# template last used with it.
STACK_FIELDS = ("context", "namespace", "pool", "epp", "prometheus", "template")
MAX_NAME = 64


def check_stack_name(name: str) -> str:
    """The name trimmed, or ValueError when it is empty, too long or has control
    characters."""
    name = (name or "").strip()
    if not name:
        raise ValueError("a stack needs a name")
    if len(name) > MAX_NAME:
        raise ValueError(f"a stack name has at most {MAX_NAME} characters")
    if any(not c.isprintable() for c in name):
        raise ValueError("a stack name cannot hold control characters")
    return name


def stacks() -> Dict[str, dict]:
    raw = load().get("stacks", {})
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def get_stack(name: str) -> Optional[dict]:
    return stacks().get(name)


def save_stack(name: str, stack: dict) -> Path:
    name = check_stack_name(name)
    if not stack.get("context") or not stack.get("pool"):
        raise ValueError("a stack needs a context and a pool")
    cfg = load()
    cfg.setdefault("stacks", {})[name] = {k: stack.get(k) for k in STACK_FIELDS}
    return save(cfg)


def remove_stack(name: str) -> bool:
    """Forget a saved stack. False when there is none by that name."""
    cfg = load()
    if name not in cfg.get("stacks", {}):
        return False
    del cfg["stacks"][name]
    save(cfg)
    return True


def reset_contexts() -> Dict[str, int]:
    """Forget every saved stack and every context's Prometheus choice: the settings the
    dashboard's contexts read. Returns how many of each it forgot."""
    cfg = load()
    stacks_ = cfg.pop("stacks", None) or {}
    ctxs = cfg.get("contexts") or {}
    proms = 0
    for name in list(ctxs):
        if isinstance(ctxs[name], dict) and ctxs[name].pop("prometheus", None) is not None:
            proms += 1
        if not ctxs[name]:
            del ctxs[name]
    if not ctxs:
        cfg.pop("contexts", None)
    save(cfg)
    return {"contexts": len(stacks_), "prometheus": proms}
