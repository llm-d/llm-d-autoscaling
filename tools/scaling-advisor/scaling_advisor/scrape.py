"""Read metrics straight from pods, through the API server's pod proxy, for a cluster whose
Prometheus cannot be queried (an agent that only forwards samples, or one the user may not
reach).

`kubectl get --raw /api/v1/namespaces/NS/pods/POD:PORT/proxy/metrics` needs `pods/proxy` in
the namespace. The text is the Prometheus exposition format: one sample a line,
`name{label="value",...} value [timestamp]`, with `#` comments.
"""
from __future__ import annotations

import math
import re
from typing import Dict, List, Optional, Tuple

from .kube import Kube, KubectlError

Samples = Dict[str, List[Tuple[Dict[str, str], float]]]

_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})?\s+(\S+)(\s+\S+)?\s*$")
_LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*,?')


def _value(s: str) -> Optional[float]:
    try:
        return float(s)
    except ValueError:
        return {"+Inf": math.inf, "-Inf": -math.inf, "NaN": math.nan}.get(s)


def _unescape(v: str) -> str:
    return v.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def parse(text: str) -> Samples:
    """The samples of an exposition text, by metric name: [(labels, value)]."""
    out: Samples = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        v = _value(m.group(4))
        if v is None:
            continue
        labels = {k: _unescape(val) for k, val in _LABEL.findall(m.group(3) or "")}
        out.setdefault(m.group(1), []).append((labels, v))
    return out


def select(samples: Samples, name: str, match: Optional[Dict[str, str]] = None
           ) -> List[Tuple[Dict[str, str], float]]:
    """The samples of `name` whose labels include `match`."""
    match = match or {}
    return [(lb, v) for lb, v in samples.get(name, [])
            if all(lb.get(k) == want for k, want in match.items())]


def pod_metrics(kube: Kube, namespace: str, pod: str, port: str, path: str = "/metrics",
                timeout: float = 30) -> Samples:
    """Scrape one pod. Raises KubectlError when the proxy refuses or the pod does not answer."""
    raw = kube.get_raw(f"/api/v1/namespaces/{namespace}/pods/{pod}:{port}/proxy{path}",
                       timeout=timeout)
    return parse(raw)


def pods(kube: Kube, namespace: str, selector: Dict[str, str]) -> List[dict]:
    """The Running pods whose labels include `selector`. Raises KubectlError."""
    sel = ",".join(f"{k}={v}" for k, v in sorted(selector.items()))
    items = kube.json(["get", "pods", "-n", namespace, "-l", sel], timeout=30).get("items", [])
    return [p for p in items if (p.get("status") or {}).get("phase", "Running") == "Running"]
