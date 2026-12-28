"""Which EPP metrics an EPP emits, read from its configuration.

At idle, Prometheus cannot tell: most EPP series appear only after the first request, and
the Flow Control ones are deleted again after 5 idle minutes. The EPP's configuration
decides, so `check` reads it (llm-d-router at 333f331e; tags v0.9.2 to v1.1.0):

  InferencePool endpointPickerRef -> the EPP Service -> the Deployment its selector picks
  -> the `epp` container's --config-file (or --config-text) and --feature-gates
  -> the volume mounted over the file -> its ConfigMap -> the key named like the file.
  Without either flag, the EPP runs its built-in default configuration.

What enables each metric family:

  request_total, request_running, request_error_total    always
  flow_control_*      the flowControl feature gate: `featureGates: [flowControl]` in the
                      EndpointPickerConfig or --feature-gates=flowControl. A flowControl:
                      section alone does not enable it
  inflight_requests,  an inflight-load-producer, listed or created for a plugin that
  inflight_tokens     requires its data (token-load-scorer, active-request-scorer,
                      concurrency-detector). producer_name is the plugin's name, by default
                      its type. Since v0.10.0
  prefix_prompt_tokens  an approx- or precise-prefix-cache-producer, listed or created for
                      prefix-cache-scorer. plugin_name is its name; endpoint_role="prefill"
                      needs a scheduling profile named prefill. Since v1.0.0
  flow_control_detector_capacity
                      the flowControl feature gate and a concurrency-detector that Flow
                      Control evaluates: flowControl.saturationDetector.pluginRef names it,
                      or a max-saturation-detector that lists it in `detectors`. The gauge
                      is written when the detector computes the pool saturation, so a
                      concurrency-detector only in a scheduling profile (as a filter) does
                      not emit it, and neither does the default utilization-detector.
                      detector is the plugin's name. Since v1.1.0
  request_input_tokens, request_output_tokens, request_cached_tokens
                      always registered, but observed when a response ends, and only if its
                      `usage` has the count: a stream carries usage only if the client sets
                      stream_options.include_usage, vLLM runs with --enable-force-include-usage,
                      or the EPP's requestHandler.requestStreamUsage is true (since v1.1.0). The
                      cached count needs vLLM's --enable-prompt-tokens-details too. `check`
                      reads requestStreamUsage (usage_note); the vLLM flag it can only infer
                      from the series

A metric also needs the EPP release the catalog (metrics.py) says first has it, read from the
image tag: below it, the metric is not emitted whatever the configuration. An image the tag
of which is not vX.Y.Z (main, a digest) has no version, and is not judged on it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from . import metrics, yamlsub
from .kube import Kube, KubectlError

# Plugins whose required data makes the EPP create a producer it does not list.
CREATES = {
    "inflight-load-producer": ("token-load-scorer", "active-request-scorer",
                               "concurrency-detector"),
    "approx-prefix-cache-producer": ("prefix-cache-scorer",),
}
CONCURRENCY_DETECTOR = "concurrency-detector"
COMPOSITE_DETECTOR = "max-saturation-detector"
PREFIX_PRODUCERS = ("approx-prefix-cache-producer", "precise-prefix-cache-producer")
# The built-in default configuration (pkg/epp/config/loader/defaults.go): its
# prefix-cache-scorer brings an approx-prefix-cache-producer; no gate, no in-flight producer.
DEFAULT_PLUGINS = [("prefix-cache-scorer", "prefix-cache-scorer")]


@dataclass
class EPPConfig:
    deployment: str = ""
    image: str = ""
    version: Optional[Tuple[int, int, int]] = None   # from the image tag, when it is vX.Y.Z
    source: str = ""            # where the configuration comes from, in words
    gates: Set[str] = field(default_factory=set)
    plugins: List[Tuple[str, str]] = field(default_factory=list)   # (type, name)
    profiles: List[str] = field(default_factory=list)
    stream_usage: bool = False  # requestHandler.requestStreamUsage
    saturation_ref: str = ""    # flowControl.saturationDetector.pluginRef; "" when unset
    detectors: Dict[str, List[str]] = field(default_factory=dict)   # max-saturation-detector name -> children
    error: str = ""             # why the configuration could not be read

    @property
    def flow_control(self) -> bool:
        return "flowControl" in self.gates

    def producers(self, kind: str) -> Set[str]:
        """The names of the producers of `kind` (a plugin type) the EPP runs."""
        types = (PREFIX_PRODUCERS if kind == "prefix" else (kind,))
        names = {n for t, n in self.plugins if t in types}
        for t in types:
            if not any(pt == t for pt, _ in self.plugins) and \
                    any(pt in CREATES.get(t, ()) for pt, _ in self.plugins):
                names.add(t)            # created for a plugin that needs it, named by type
        return names

    def concurrency_detectors(self) -> Set[str]:
        """The names of the concurrency-detectors Flow Control evaluates: the saturation
        detector, or a child of a max-saturation-detector that is one. Unset, the saturation
        detector is the default utilization-detector."""
        types = {n: t for t, n in self.plugins}
        found: Set[str] = set()
        todo, seen = [self.saturation_ref], set()
        while todo:
            name = todo.pop()
            if not name or name in seen:
                continue
            seen.add(name)
            if types.get(name) == CONCURRENCY_DETECTOR:
                found.add(name)
            elif types.get(name) == COMPOSITE_DETECTOR:
                todo.extend(self.detectors.get(name, []))
        return found


def _version(image: str) -> Optional[Tuple[int, int, int]]:
    m = re.search(r":v?(\d+)\.(\d+)\.(\d+)(?:$|[-+@])", image)
    return tuple(int(x) for x in m.groups()) if m else None


def _since(release: str) -> Optional[Tuple[int, int, int]]:
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", release)
    return tuple(int(x) for x in m.groups()) if m else None


def _flags(args: List[str]) -> Dict[str, List[str]]:
    """--name=value and --name value, every value of each flag."""
    out: Dict[str, List[str]] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            k, eq, v = a[2:].partition("=")
            if not eq and i + 1 < len(args) and not args[i + 1].startswith("--"):
                v = args[i + 1]
                i += 1
            out.setdefault(k, []).append(v)
        i += 1
    return out


def _gates(values) -> Set[str]:
    out = set()
    for g in values or []:
        for part in str(g).split(","):
            k, eq, v = part.strip().partition("=")
            if k and (not eq or v.strip().lower() in ("true", "1", "t", "yes")):
                out.add(k)
            elif k:
                out.discard(k)
    return out


def parse(text: str, cfg: EPPConfig) -> None:
    """Read featureGates, plugins and schedulingProfiles from an EndpointPickerConfig."""
    try:
        doc = yamlsub.load(text) or {}
    except Exception as e:  # noqa: BLE001  (a config the subset cannot read)
        cfg.error = f"cannot parse the EndpointPickerConfig: {e}"
        return
    gates = doc.get("featureGates")
    if isinstance(gates, str):          # an inline list the subset keeps as text
        gates = [g.strip() for g in gates.strip("[]").split(",")]
    cfg.gates |= _gates(gates)
    for p in doc.get("plugins") or []:
        if isinstance(p, dict) and p.get("type"):
            name = str(p.get("name") or p["type"])
            cfg.plugins.append((str(p["type"]), name))
            params = p.get("parameters")
            if p["type"] == COMPOSITE_DETECTOR and isinstance(params, dict):
                kids = params.get("detectors")
                if isinstance(kids, str):       # an inline list the subset keeps as text
                    kids = [k.strip() for k in kids.strip("[]").split(",")]
                cfg.detectors[name] = [str(k) for k in kids or [] if k]
    rh = doc.get("requestHandler")
    if isinstance(rh, dict):
        cfg.stream_usage = str(rh.get("requestStreamUsage")).lower() in ("true", "1")
    fc = doc.get("flowControl")
    sd = fc.get("saturationDetector") if isinstance(fc, dict) else None
    if isinstance(sd, dict) and sd.get("pluginRef"):
        cfg.saturation_ref = str(sd["pluginRef"])
    cfg.profiles = [str(p.get("name")) for p in doc.get("schedulingProfiles") or []
                    if isinstance(p, dict) and p.get("name")]


def read(kube: Kube, namespace: str, service: str) -> EPPConfig:
    cfg = EPPConfig()
    try:
        svc = kube.json(["get", "service", service, "-n", namespace], timeout=30)
        sel = (svc.get("spec") or {}).get("selector") or {}
        deps = kube.json(["get", "deployments", "-n", namespace], timeout=30).get("items", [])
    except KubectlError as e:
        cfg.error = f"cannot read the EPP Service or Deployments: {e.stderr or e}"
        return cfg
    mine = [d for d in deps if sel and all(
        (((d.get("spec", {}).get("template") or {}).get("metadata") or {}).get("labels") or {})
        .get(k) == v for k, v in sel.items())]
    if not mine:
        cfg.error = f"no Deployment runs the pods of the EPP Service {service}"
        return cfg
    dep = mine[0]
    cfg.deployment = dep["metadata"]["name"]
    pod = (dep.get("spec", {}).get("template") or {}).get("spec") or {}
    containers = pod.get("containers") or []
    epp = next((c for c in containers if c.get("name") == "epp"), None) or next(
        (c for c in containers if any("--config-" in a or "--pool-name" in a
                                      for a in (c.get("args") or []) + (c.get("command") or []))),
        None)
    if epp is None:
        cfg.error = f"Deployment {cfg.deployment} has no epp container"
        return cfg
    cfg.image = str(epp.get("image") or "")
    cfg.version = _version(cfg.image)
    flags = _flags([str(a) for a in (epp.get("command") or []) + (epp.get("args") or [])])
    if flags.get("config-text"):
        cfg.source = f"the --config-text flag of Deployment {cfg.deployment}"
        parse(flags["config-text"][-1], cfg)
    elif flags.get("config-file"):
        path = flags["config-file"][-1]
        cfg.source = _from_volume(kube, namespace, pod, epp, path, cfg)
    else:
        cfg.source = "the EPP's built-in default configuration"
        cfg.plugins = list(DEFAULT_PLUGINS)
    # Flags apply over the configuration's own list.
    for g, on in _gate_flags(flags.get("feature-gates") or []):
        (cfg.gates.add if on else cfg.gates.discard)(g)
    return cfg


def _gate_flags(values: List[str]) -> List[Tuple[str, bool]]:
    out = []
    for v in values:
        for part in v.split(","):
            k, eq, val = part.strip().partition("=")
            if k:
                out.append((k, not eq or val.strip().lower() in ("true", "1", "t", "yes")))
    return out


def _from_volume(kube: Kube, namespace: str, pod: dict, epp: dict, path: str,
                 cfg: EPPConfig) -> str:
    """Read the file at `path` from the ConfigMap mounted over it; return where it is."""
    text, where, error = mounted(kube, namespace, pod, epp, path, "--config-file")
    if error:
        cfg.error = error
    else:
        parse(text, cfg)
    return where


def mounted(kube: Kube, namespace: str, pod: dict, container: dict, path: str,
            flag: str) -> Tuple[str, str, str]:
    """The file at `path` in `container`, read from the ConfigMap mounted over it: its text,
    where it is in words, and why it cannot be read ("" when it can). `flag` names the
    flag that gives the path."""
    mount = max((m for m in container.get("volumeMounts") or []
                 if path == m.get("mountPath") or path.startswith(m.get("mountPath", "").rstrip("/") + "/")),
                key=lambda m: len(m.get("mountPath", "")), default=None)
    if mount is None:
        return "", f"{flag} {path}", f"no volume is mounted over {flag} {path}"
    vol = next((v for v in pod.get("volumes") or [] if v.get("name") == mount.get("name")), {})
    cm = vol.get("configMap") or {}
    if not cm.get("name"):
        return "", f"{flag} {path}", (f"{flag} {path} is on volume {mount.get('name')}, "
                                      f"not a ConfigMap")
    rel = path[len(mount["mountPath"].rstrip("/")):].lstrip("/") if mount.get("subPath") is None \
        else ""
    key = mount.get("subPath") or next((i["key"] for i in cm.get("items") or []
                                        if i.get("path") == rel), rel)
    where = f"key {key} of ConfigMap {cm['name']} ({flag} {path})"
    try:
        data = kube.json(["get", "configmap", cm["name"], "-n", namespace],
                         timeout=30).get("data") or {}
    except KubectlError as e:
        return "", where, f"cannot read ConfigMap {cm['name']}: {e.stderr or e}"
    if key not in data:
        return "", where, f"ConfigMap {cm['name']} has no key {key}"
    return data[key], where, ""


def _labels(matchers: str) -> Dict[str, str]:
    """The equality matchers of a selector: {label: value}."""
    return {k: v for k, op, v in re.findall(r'(\w+)\s*(=|!=|=~|!~)\s*"((?:[^"\\]|\\.)*)"',
                                            matchers) if op == "="}


def requirement(cfg: EPPConfig, metric: str, matchers: str) -> Optional[Tuple[bool, str, str]]:
    """Whether the EPP's configuration emits `metric` with these matchers: (emitted, why,
    fix), or None for a metric the configuration does not decide."""
    name = metric.removeprefix("llm_d_epp_")
    for suf in ("_bucket", "_sum", "_count"):
        if name.endswith(suf) and name[:-len(suf)] == "prefix_prompt_tokens":
            name = "prefix_prompt_tokens"
    labels = _labels(matchers)
    v = cfg.version
    entry = metrics.CATALOG.get(metrics.base(metric))
    since = _since(entry.since) if entry else None
    if v and since and v < since:
        return False, (f"needs llm-d-router {entry.since} or later; the EPP runs "
                       f"{cfg.image}"), "Upgrade the EPP image."
    if name == "flow_control_detector_capacity":
        if not cfg.flow_control:
            return _flow_control_off(cfg)
        have = cfg.concurrency_detectors()
        want = labels.get("detector")
        if not have:
            return False, ("needs a concurrency-detector that Flow Control evaluates, and "
                           f"the EPP's saturation detector is "
                           f"{cfg.saturation_ref or 'the default utilization-detector'}"), (
                f"Add a `concurrency-detector` plugin under plugins in {cfg.source}, and set "
                f"flowControl.saturationDetector.pluginRef to it, or to a "
                f"max-saturation-detector that lists it in `detectors`.")
        if want and want not in have:
            return False, (f"selects detector=\"{want}\", and the concurrency-detector Flow "
                           f"Control evaluates is named {', '.join(sorted(have))}"), (
                "Name the plugin to match, or change the template's selector with --set.")
        return True, (f"Flow Control evaluates a concurrency-detector "
                      f"({', '.join(sorted(have))})"), ""
    if name.startswith("flow_control_"):
        if cfg.flow_control:
            return True, "the EPP enables Flow Control (the flowControl feature gate)", ""
        return _flow_control_off(cfg)
    if name in ("inflight_requests", "inflight_tokens"):
        have = cfg.producers("inflight-load-producer")
        want = labels.get("producer_name")
        if not have:
            return False, ("needs an inflight-load-producer, and the EPP runs none"), (
                f"Add `- type: inflight-load-producer` under plugins in {cfg.source}.")
        if want and want not in have:
            return False, (f"selects producer_name=\"{want}\", and the EPP's in-flight "
                           f"producer is named {', '.join(sorted(have))}"), (
                "Name the plugin to match, or change the template's selector with --set.")
        return True, f"the EPP runs an in-flight producer ({', '.join(sorted(have))})", ""
    if name == "prefix_prompt_tokens":
        have = cfg.producers("prefix")
        want = labels.get("plugin_name")
        if not have:
            return False, "needs a prefix cache producer, and the EPP runs none", (
                f"Add `- type: approx-prefix-cache-producer` under plugins in {cfg.source}.")
        if want and want not in have:
            return False, (f"selects plugin_name=\"{want}\", and the EPP's prefix producer is "
                           f"named {', '.join(sorted(have))}"), (
                "Set epp.prefixProducer (or the template's selector) to match.")
        if labels.get("endpoint_role") == "prefill" and "prefill" not in cfg.profiles:
            return False, ("selects endpoint_role=\"prefill\", which the EPP records only for "
                           "a scheduling profile named prefill, and it has none"), (
                "Use a P/D configuration with a prefill profile, or a template for this "
                "topology.")
        return True, f"the EPP runs a prefix cache producer ({', '.join(sorted(have))})", ""
    if reads_usage(metric):
        return True, ("the EPP records it when a response ends, if the response's usage has "
                      "the count"), ""
    if name in ("request_total", "request_running", "request_error_total"):
        return True, "the EPP always emits it", ""
    if v and since:
        return True, f"the EPP runs {cfg.image}, which emits it without configuration", ""
    return None


TOKEN_HISTOGRAMS = ("llm_d_epp_request_input_tokens", "llm_d_epp_request_output_tokens",
                    "llm_d_epp_request_cached_tokens")


def reads_usage(metric: str) -> bool:
    """Whether `metric` is one of the EPP's usage-derived token histograms (or its series)."""
    return metrics.base(metric) in TOKEN_HISTOGRAMS


def usage_note(cfg: EPPConfig) -> Tuple[bool, str, str]:
    """What the EPP's configuration says about usage in the responses its token histograms
    read: (on, why, fix). Even when it is off the histograms may fill, from clients that ask
    for usage or a vLLM that forces it; the configuration cannot say."""
    if cfg.stream_usage:
        return True, "the EPP adds stream_options.include_usage to streams that lack it " \
                     "(requestHandler.requestStreamUsage)", ""
    return False, ("requestHandler.requestStreamUsage is not set, so a stream records token "
                   "counts only if the client sends stream_options.include_usage or vLLM runs "
                   "with --enable-force-include-usage; a response without usage adds no "
                   "observation, and the mean then covers only the requests that report it"), (
        f"Set `requestHandler.requestStreamUsage: true` in {cfg.source}; it needs llm-d-router "
        f"v1.1.0 or later.")


def _flow_control_off(cfg: EPPConfig) -> Tuple[bool, str, str]:
    return False, ("needs Flow Control, and the EPP does not enable it: the flowControl "
                   "feature gate is off"), (
        f"Add `- flowControl` under featureGates in {cfg.source}, or "
        f"--feature-gates=flowControl to the EPP's flags.")
