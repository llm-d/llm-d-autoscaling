"""What a model is, read from the cluster: is it disaggregated, do its EPPs run Flow
Control, and what sends the prefill phase. Then the built-in template that fits it.

  disaggregated  a prefill and a decode role among the model's workloads; each role runs as
                 Deployments or LeaderWorkerSets, which a DisaggregatedSet may own
  flow control   the flowControl feature gate of each EPP's configuration (eppconfig); on
                 when it is on in any EPP that places prefill's requests (decode's without
                 a prefill role)
  routing        coordinator  an llm-d-router Coordinator fronts the model and sends each
                              phase through the Gateway (coordinator.py)
                 proxy        the decode pods run the routing sidecar (routing-proxy), which
                              sends the prefill to the pod the EPP picked
                 direct       neither, and the model is not disaggregated: the EPP sends
                              each request to one model server
                 unknown      neither, on a disaggregated model

Each built-in template is checked against the model: its roles must be the model's (a P/D
template for a P/D model, a single-role one otherwise), and each EPP metric its signals
read must be one the configuration of each EPP its role reads emits
(eppconfig.requirement, as `check` judges it): Flow Control for flow_control_*, an in-flight producer of the name the template
selects, a prefix cache producer and a prefill scheduling profile. A template with an
epp.prefixProducer parameter is checked with it set to the EPP's one prefix producer, and
one with flowControl.minCeiling with the threshold the EPPs' usage-limit policies agree on
(eppconfig.threshold); the setting is reported.

The recommendation is the first template in PREFER that meets its requirements. The order
follows Flow Control: with it on, the EPP counts requests when it dispatches them and holds
the rest in its queue, so a template should read that queue (uncached-concurrency-fc,
queue); with it off, the counts at dispatch are the arrivals (uncached-concurrency,
inflight). The routing decides whether the EPP's request counts are
client requests: behind a proxy, or a Coordinator with one EPP per role, the EPP the
templates read places each request once; behind a Coordinator with one EPP for every role,
it places each phase.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from . import check, discover, eppconfig, template
from .kube import Kube, KubectlError

# The built-in templates in the order they are recommended, by (disaggregated, Flow
# Control on).
PREFER = {(True, True): ("uncached-concurrency-fc", "token-aware-pd"),
          (True, False): ("uncached-concurrency", "token-aware-pd"),
          (False, True): ("queue", "saturation", "inflight", "token-aware"),
          (False, False): ("inflight", "token-aware")}
PREFIX_PARAMETER = "epp.prefixProducer"
MIN_CEILING_PARAMETER = check.MIN_CEILING


def read(kube: Kube, m: dict, parameters: Optional[Dict[str, Dict[str, str]]] = None) -> dict:
    """Model `m` (as discover.models lists it) as the contexts dialog shows it. `parameters`
    holds values set per template, as a context saves them: the requirements are checked
    with them."""
    ns = m["namespace"]
    try:
        everything = discover.workloads(kube, ns)
    except KubectlError as e:
        raise discover.DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") \
            from None
    members = {r: [w for w in everything if w.name in names]
               for r, names in discover.scalable_roles(m.get("roles") or {}).items()}
    roles = {r: [{"kind": w.kind, "name": w.name, "owner": w.owner, "size": w.size,
                  "proxy": w.proxy} for w in ws] for r, ws in members.items()}
    pd = "prefill" in roles and "decode" in roles
    seen = set()
    fronts = discover.Model(namespace=ns, name=m["name"])
    for p in m.get("pools") or []:
        if p.get("epp") and p["epp"] not in seen:
            seen.add(p["epp"])
            fronts.epps.append(discover.EPP(service=p["epp"], pool=p["name"],
                                            role=p.get("role", "")))
    cfgs = {e.service: eppconfig.read(kube, ns, e.service) for e in fronts.epps}
    out = {"roles": roles, "disaggregated": pd, "workloads": m.get("workloads", ""),
           "pools": m.get("pools") or [],
           **_flow_control(fronts, cfgs, "prefill" if pd else "decode"),
           **_routing(m, fronts, members, pd)}
    out["templates"] = {n: requirements(template.load(n), set(roles), pd, fronts, cfgs,
                                        (parameters or {}).get(n) or {})
                        for n in template.builtin_names()}
    out.update(_recommend(out))
    return out


def requirements(t: template.Template, roles: set, pd: bool, fronts: discover.Model,
                 cfgs: Dict[str, eppconfig.EPPConfig], values: Dict[str, str]) -> dict:
    """Does the model meet `t`'s requirements? `fronts` holds its EPPs. `met` is True, False,
    or None when an EPP's configuration cannot be read; `problems` says what is missing,
    `set` the parameters the check assumed."""
    problems: List[str] = []
    mine = t.roles()
    if ("prefill" in mine) != pd:
        problems.append("it is for a P/D model" if "prefill" in mine
                        else "it scales one role, and the model runs prefill and decode apart")
    elif not set(mine) <= roles:
        problems.append(f"the model has no {', '.join(r for r in mine if r not in roles)} role")
    assume: Dict[str, str] = {}
    if PREFIX_PARAMETER in t.parameters and PREFIX_PARAMETER not in values:
        have = sorted({n for c in cfgs.values() if not c.error for n in c.producers("prefix")})
        if len(have) == 1 and have[0] != t.parameters[PREFIX_PARAMETER]:
            assume[PREFIX_PARAMETER] = have[0]
    if MIN_CEILING_PARAMETER in t.parameters and MIN_CEILING_PARAMETER not in values:
        found = _threshold(t, fronts, cfgs)
        if found is not None and not _same(found, t.parameters[MIN_CEILING_PARAMETER]):
            assume[MIN_CEILING_PARAMETER] = f"{found:g}"
    try:
        scalers = template.instantiate(t, {**{p: "1" for p in t.needs()}, **values, **assume})
    except template.TemplateError as e:
        return {"met": False, "problems": [str(e)], "set": assume}
    unread = not fronts.epps
    unmet: Dict[str, List[str]] = {}     # what an EPP lacks: the triggers that need it
    for sc in scalers:
        for e in fronts.role_epps(sc.role):
            cfg = cfgs.get(e.service)
            if cfg is None or cfg.error:
                unread = True
                continue
            for tr in sc.triggers:      # what KEDA reads; observed signals are the advisor's
                for metric, matchers in check.selectors(tr.query):
                    if not metric.startswith("llm_d_epp_"):
                        continue
                    req = eppconfig.requirement(cfg, metric, matchers)
                    if req and not req[0]:
                        base = re.sub(r"_(sum|count|bucket)$", "",
                                      metric.removeprefix("llm_d_epp_"))
                        who = f" in EPP {e.service}" if len(fronts.epps) > 1 else ""
                        names = unmet.setdefault(f"{base} {req[1]}{who}", [])
                        if tr.name not in names:
                            names.append(tr.name)
    problems += [f"{why} (read by {', '.join(names)})" for why, names in unmet.items()]
    met = False if problems else None if unread else True
    return {"met": met, "problems": problems, "set": assume}


def _same(v: float, text: str) -> bool:
    try:
        return abs(v - float(text)) <= 1e-6
    except ValueError:
        return False


def _threshold(t: template.Template, fronts: discover.Model,
               cfgs: Dict[str, eppconfig.EPPConfig]) -> Optional[float]:
    """The fixed threshold at which Flow Control holds requests in every readable EPP with
    Flow Control on that `t`'s roles read, when they agree; else None."""
    found = set()
    for role in t.roles():
        for e in fronts.role_epps(role):
            cfg = cfgs.get(e.service)
            if cfg is None or cfg.error or not cfg.flow_control:
                continue
            th = eppconfig.threshold(cfg)
            if th.value is None:
                return None
            found.add(round(th.value, 6))
    return found.pop() if len(found) == 1 else None


def _flow_control(fronts: discover.Model, cfgs: Dict[str, eppconfig.EPPConfig],
                  role: str) -> dict:
    """Flow Control as each EPP's configuration sets it, and whether it is on for the model:
    on when any EPP that places `role`'s requests runs it; null when none of their
    configurations can be read."""
    by_epp: Dict[str, Optional[bool]] = {}
    notes = []
    for e in fronts.epps:
        cfg = cfgs[e.service]
        if cfg.error:
            by_epp[e.service] = None
            notes.append(f"cannot read the configuration of EPP {e.service}: {cfg.error}")
        else:
            by_epp[e.service] = cfg.flow_control
            notes.append(f"{'on' if cfg.flow_control else 'off'} in EPP {e.service}"
                         + (f" ({e.role})" if e.role else "") + f", configured by {cfg.source}")
    if not fronts.epps:
        notes.append("no EPP fronts the model")
    known = [by_epp[e.service] for e in fronts.role_epps(role)
             if by_epp.get(e.service) is not None]
    return {"flowControl": any(known) if known else None, "flowControlByEpp": by_epp,
            "flowControlNote": "; ".join(notes)}


def _routing(m: dict, fronts: discover.Model, members: Dict[str, List[discover.Workload]],
             pd: bool) -> dict:
    cos = m.get("coordinators") or []
    if cos:
        per_role = any(e.role for e in fronts.epps)
        return {"routing": "coordinator", "coordinator": cos[0], "coordinators": cos,
                "eppPerRole": per_role,
                "routingNote": (f"Coordinator {cos[0]} sends" if len(cos) == 1 else
                                f"Coordinators {', '.join(cos)} send")
                               + " each phase through the Gateway, to "
                               + ("an EPP per role" if per_role else "one EPP for every role")}
    proxied = [w for w in members.get("decode", []) if w.proxy]
    if proxied:
        return {"routing": "proxy", "coordinator": "", "coordinators": [],
                "routingNote": f"the decode pods of {proxied[0].name} run the routing sidecar "
                               f"({proxied[0].proxy}), which sends each prefill to the pod "
                               f"the EPP picked"}
    if pd:
        return {"routing": "unknown", "coordinator": "", "coordinators": [],
                "routingNote": "no Coordinator fronts the model and the decode pods run no "
                               "routing sidecar, so what sends prefill its work is not known"}
    return {"routing": "direct", "coordinator": "", "coordinators": [],
            "routingNote": "the EPP sends each request to one model server"}


def _recommend(t: dict) -> dict:
    fc = t["flowControl"]
    prefer = [n for n in PREFER[(t["disaggregated"], bool(fc))] if n in t["templates"]]
    if not prefer:
        return {"recommended": "", "why": "", "caveat": ""}
    # The first whose requirements hold, else the first that cannot be checked.
    name = next((n for n in prefer if t["templates"][n]["met"]), None) or next(
        (n for n in prefer if t["templates"][n]["met"] is None), None)
    if name is None:
        first = prefer[0]
        return {"recommended": "", "why": "", "caveat": (
            f"No built-in template fits: {first} would, but "
            + "; ".join(t["templates"][first]["problems"]) + ".")}
    req = t["templates"][name]
    why = [("Flow Control is on, so the template counts the requests it holds back"
            if fc else "Flow Control is off, so the EPP's counts at dispatch are the arrivals"
            if fc is False else "Flow Control cannot be read and is taken to be off")]
    if name != prefer[0]:
        why.append(f"{prefer[0]} would fit better, but "
                   + "; ".join(t["templates"][prefer[0]]["problems"]))
    if req["met"]:
        why.append(f"the EPP emits every metric {name} reads")
    caveats = []
    if req["met"] is None:
        caveats.append("the EPP's configuration cannot be read, so whether it emits the "
                       "metrics the template reads is not checked")
    if req["set"]:
        caveats.append("set " + ", ".join(f"{k}={v}" for k, v in req["set"].items())
                       + " to match the EPP's plugins")
    if t["routing"] == "coordinator" and t["disaggregated"]:
        if t["eppPerRole"]:
            why.append("its signals read the prefill EPP, which places each request once")
        else:
            caveats.append("the Coordinator sends every phase through the one EPP, so its "
                           "request counts are phases, not client requests; give each role "
                           "its own EPP for them to count requests")
    elif t["routing"] == "proxy" and t["disaggregated"]:
        why.append("behind the routing sidecar the EPP places each request once")
    elif t["routing"] == "unknown":
        caveats.append("check how prefill gets its work: the templates assume a Coordinator "
                       "or the routing sidecar")
    if not t["disaggregated"]:
        why.append("the model has no separate prefill and decode roles")
    return {"recommended": name, "why": "; ".join(why) + ".",
            "caveat": " ".join(c[0].upper() + c[1:] + "." for c in caveats)}
