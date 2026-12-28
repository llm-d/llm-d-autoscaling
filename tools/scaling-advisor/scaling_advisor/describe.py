"""What each trigger is for, in plain English, and the KEDA YAML it comes from.

The dashboard shows these next to each raw signal: the template's `explain`, how KEDA uses
the signal (the formula terms it feeds, what a missing value does, whether predictions
extend it), and the trigger and scalingModifiers as they read in a ScaledObject, with the
model's values filled in.
"""
from __future__ import annotations

import json
from typing import List

from . import formula
from .engine import duration
from .template import Scaler, Trigger


def _list(items: List[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def usage(s: Scaler, tr: Trigger) -> List[str]:
    """How KEDA uses one trigger, as sentences without math."""
    out: List[str] = []
    if tr in s.observed:
        out.append("KEDA does not read it: the advisor reads it for its predictions and "
                   "advice only.")
    elif s.formula:
        _, terms = s.compiled()
        feeds = [s.terms[i] for i, t in enumerate(terms) if tr.name in formula.names(t)]
        if feeds:
            out.append(f"KEDA reads it every {duration(s.polling)} and the formula uses it "
                       f"for {_list(feeds)}.")
        else:
            out.append(f"KEDA reads it every {duration(s.polling)} and the formula uses it "
                       f"to scale every term.")
    else:
        out.append(f"KEDA reads it every {duration(s.polling)}. Each replica is sized to "
                   f"{tr.threshold:g} of it, and the trigger asking for the most replicas "
                   f"sets the size.")
    if tr in s.observed:
        pass
    elif tr.hold:
        out.append("It reads no value unless the pool is stressed, and then at most the "
                   "Ready replicas, so it holds the pool and never grows it.")
    elif tr.ignore_null:
        out.append("When Prometheus returns no value, KEDA reads zero.")
    elif s.fallback:
        reads = s.fallback_failures + 1
        size = {"static": _n(s.fallback_replicas),
                "currentReplicas": "the current size",
                "currentReplicasIfHigher": f"{_n(s.fallback_replicas)}, or the current size "
                                           f"if larger",
                "currentReplicasIfLower": f"{_n(s.fallback_replicas)}, or the current size "
                                          f"if smaller"}[s.fallback_behavior]
        out.append(f"When Prometheus returns no value, the read fails and the role keeps its "
                   f"size. After {reads} failed reads in a row, about "
                   f"{duration(reads * s.polling)}, KEDA falls back to {size}.")
    else:
        out.append("When Prometheus returns no value, the read fails and the role keeps its "
                   "size.")
    fl = s.flow
    if fl and tr.name == fl.incoming:
        out.append("Predictions compare it with the work leaving the role.")
    elif fl and tr.name == fl.outgoing:
        out.append("Predictions compare it with the work arriving at the role.")
    elif fl and tr.name == fl.backlog:
        out.append("Predictions start from it: the work arriving faster than it leaves "
                   "adds to it.")
    return out


def _q(v) -> str:
    return json.dumps(f"{v:g}" if isinstance(v, float) else str(v))


def trigger_yaml(tr: Trigger) -> str:
    return "\n".join([
        f"- type: prometheus",
        f"  name: {tr.name}",
        f"  metadata:",
        f"    query: |",
        f"      {tr.query}",
        f"    threshold: {_q(tr.threshold)}",
        f"    activationThreshold: {_q(tr.activation)}",
        f"    ignoreNullValues: {_q(str(tr.ignore_null).lower())}",
    ])


def scaling_yaml(s: Scaler) -> str:
    """The ScaledObject's bounds, fallback and scalingModifiers."""
    lines = [f"minReplicaCount: {s.min_replicas}", f"maxReplicaCount: {s.max_replicas}",
             f"pollingInterval: {s.polling}"]
    if s.fallback:
        lines += ["fallback:", f"  failureThreshold: {s.fallback_failures}",
                  f"  replicas: {s.fallback_replicas}", f"  behavior: {s.fallback_behavior}"]
    if s.formula:
        lines += ["advanced:", "  scalingModifiers:", f"    target: {_q(s.target)}",
                  "    metricType: AverageValue", f"    formula: {json.dumps(s.formula)}"]
    return "\n".join(lines)
