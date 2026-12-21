"""The saved Prometheus choice, one per kube context, and the saved contexts.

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


# A context names what the advisor watches: the cluster (a kube context), the namespace and
# name of the model (see discover.models), the Prometheus to read (None: the cluster's
# choice above), the template last used with it, and the parameter values set for it, by
# template ({"uncached-concurrency": {"decode.concurrency": "274"}}). A context saved before
# models named an InferencePool ("pool"), and its EPP and Coordinator; it is rewritten with
# the model that pool serves the first time it is used (set_context_model). Contexts are
# saved under "saved_contexts"; "contexts" holds each kube context's Prometheus choice.
CONTEXT_FIELDS = ("cluster", "namespace", "model", "prometheus", "template", "parameters")
MAX_NAME = 64


def check_context_name(name: str) -> str:
    """The name trimmed, or ValueError when it is empty, too long or has control
    characters."""
    name = (name or "").strip()
    if not name:
        raise ValueError("a context needs a name")
    if len(name) > MAX_NAME:
        raise ValueError(f"a context name has at most {MAX_NAME} characters")
    if any(not c.isprintable() for c in name):
        raise ValueError("a context name cannot hold control characters")
    return name


def _saved(cfg: dict) -> Dict[str, dict]:
    """The saved contexts in `cfg`, moving those an earlier version saved as "stacks",
    with the cluster as "context", to their current place."""
    old = cfg.pop("stacks", None)
    if isinstance(old, dict):
        for name, st in old.items():
            if isinstance(st, dict):
                st = dict(st)
                st.setdefault("cluster", st.pop("context", None))
                cfg.setdefault("saved_contexts", {}).setdefault(name, st)
    raw = cfg.get("saved_contexts")
    if not isinstance(raw, dict):
        raw = cfg["saved_contexts"] = {}
    return raw


def saved_contexts() -> Dict[str, dict]:
    return {k: v for k, v in _saved(load()).items() if isinstance(v, dict)}


def get_context(name: str) -> Optional[dict]:
    return saved_contexts().get(name)


def save_context(name: str, ctx: dict) -> Path:
    name = check_context_name(name)
    if not ctx.get("cluster") or not ctx.get("model"):
        raise ValueError("a context needs a cluster and a model")
    cfg = load()
    _saved(cfg)[name] = {k: ctx.get(k) for k in CONTEXT_FIELDS}
    return save(cfg)


def set_context_model(name: str, model: str) -> Path:
    """Rewrite a context saved with an InferencePool with the model that pool serves."""
    cfg = load()
    ctx = _saved(cfg).get(name)
    if not isinstance(ctx, dict):
        raise KeyError(name)
    ctx["model"] = model
    for k in ("pool", "epp", "coordinator"):
        ctx.pop(k, None)
    return save(cfg)


def context_parameters(ctx: dict, tpl: str) -> Dict[str, str]:
    """The parameter values a context sets for one template."""
    by = ctx.get("parameters")
    got = by.get(tpl) if isinstance(by, dict) else None
    return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else {}


def set_context_parameters(name: str, tpl: str, values: Dict[str, str]) -> Path:
    """Replace the values a saved context sets for one template; {} forgets them."""
    cfg = load()
    ctx = _saved(cfg).get(name)
    if not isinstance(ctx, dict):
        raise KeyError(name)
    by = ctx.get("parameters") if isinstance(ctx.get("parameters"), dict) else {}
    by = {k: v for k, v in by.items() if k != tpl}
    if values:
        by[tpl] = {str(k): str(v) for k, v in values.items()}
    ctx["parameters"] = by or None
    return save(cfg)


def remove_context(name: str) -> bool:
    """Forget a saved context. False when there is none by that name."""
    cfg = load()
    saved = _saved(cfg)
    if name not in saved:
        return False
    del saved[name]
    save(cfg)
    return True


def reset_contexts() -> Dict[str, int]:
    """Forget every saved context and every cluster's Prometheus choice: the settings the
    contexts read. Returns how many of each it forgot."""
    cfg = load()
    n = len(_saved(cfg))
    cfg.pop("saved_contexts", None)
    clusters = cfg.get("contexts") or {}
    proms = 0
    for name in list(clusters):
        if isinstance(clusters[name], dict) and clusters[name].pop("prometheus", None) is not None:
            proms += 1
        if not clusters[name]:
            del clusters[name]
    if not clusters:
        cfg.pop("contexts", None)
    save(cfg)
    return {"contexts": n, "prometheus": proms}
