"""What a stack is, read from the cluster: is it disaggregated, does its EPP run Flow
Control, and what sends the prefill phase. Then the built-in template that fits it.

  disaggregated  a prefill and a decode role among the pool's workloads; each role runs as
                 Deployments or LeaderWorkerSets, which a DisaggregatedSet may own
  flow control   the flowControl feature gate of each EPP's configuration (eppconfig)
  routing        coordinator  an llm-d-router Coordinator fronts the stack and sends each
                              phase through the Gateway (coordinator.py)
                 proxy        the decode pods run the routing sidecar (routing-proxy), which
                              sends the prefill to the pod the EPP picked
                 direct       neither, and the stack is not disaggregated: the EPP sends each
                              request to one model server
                 unknown      neither, on a disaggregated stack

Each built-in template is checked against the stack: its roles must be the stack's (a P/D
template for a P/D stack, a single-role one otherwise), and each EPP metric its signals
read must be one the EPP's configuration emits (eppconfig.requirement, as `check` judges
it): Flow Control for flow_control_*, an in-flight producer of the name the template
selects, a prefix cache producer and a prefill scheduling profile. A template with an
epp.prefixProducer parameter is checked with it set to the EPP's one prefix producer, and
the setting is reported.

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


def read(kube: Kube, pool: dict, parameters: Optional[Dict[str, Dict[str, str]]] = None) -> dict:
    """The stack `pool` (as discover.search_pools lists it) as the contexts dialog shows it.
    `parameters` holds values set per template, as a context saves them: the requirements
    are checked with them."""
    ns = pool["namespace"]
    try:
        members = discover._members(kube, pool, list(discover.PHASE_ROLES))
    except KubectlError as e:
        raise discover.DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") \
            from None
    roles = {r: [{"kind": w.kind, "name": w.name, "owner": w.owner, "size": w.size,
                  "proxy": w.proxy} for w in ws] for r, ws in members.items()}
    pd = "prefill" in roles and "decode" in roles
    epps = dict(pool.get("epps") or {}) or {"": pool.get("epp", "")}
    cfgs = {svc: eppconfig.read(kube, ns, svc) for svc in dict.fromkeys(epps.values()) if svc}
    out = {"roles": roles, "disaggregated": pd, "workloads": _workloads(members),
           **_flow_control(epps, cfgs), **_routing(pool, members, pd)}
    out["templates"] = {n: requirements(template.load(n), set(roles), pd, epps, cfgs,
                                        (parameters or {}).get(n) or {})
                        for n in template.builtin_names()}
    out.update(_recommend(out))
    return out


def requirements(t: template.Template, roles: set, pd: bool, epps: Dict[str, str],
                 cfgs: Dict[str, eppconfig.EPPConfig], values: Dict[str, str]) -> dict:
    """Does the stack meet `t`'s requirements? `met` is True, False, or None when an EPP's
    configuration cannot be read; `problems` says what is missing, `set` the parameters the
    check assumed."""
    problems: List[str] = []
    mine = t.roles()
    if ("prefill" in mine) != pd:
        problems.append("it is for a P/D stack" if "prefill" in mine
                        else "it scales one role, and the stack runs prefill and decode apart")
    elif not set(mine) <= roles:
        problems.append(f"the stack has no {', '.join(r for r in mine if r not in roles)} role")
    main = epps.get("prefill") or next(iter(epps.values()), "")
    assume: Dict[str, str] = {}
    if PREFIX_PARAMETER in t.parameters and PREFIX_PARAMETER not in values:
        have = sorted({n for c in cfgs.values() if not c.error for n in c.producers("prefix")})
        if len(have) == 1 and have[0] != t.parameters[PREFIX_PARAMETER]:
            assume[PREFIX_PARAMETER] = have[0]
    try:
        scalers = template.instantiate(t, {**{p: "1" for p in t.needs()}, **values, **assume})
    except template.TemplateError as e:
        return {"met": False, "problems": [str(e)], "set": assume}
    unread = False
    unmet: Dict[str, List[str]] = {}     # what the EPP lacks: the triggers that need it
    for sc in scalers:
        svc = epps.get(sc.role) or main
        cfg = cfgs.get(svc)
        if cfg is None or cfg.error:
            unread = True
            continue
        for tr in sc.triggers:          # what KEDA reads; observed signals are the advisor's
            for metric, matchers in check.selectors(tr.query):
                if not metric.startswith("llm_d_epp_"):
                    continue
                req = eppconfig.requirement(cfg, metric, matchers)
                if req and not req[0]:
                    base = re.sub(r"_(sum|count|bucket)$", "", metric.removeprefix("llm_d_epp_"))
                    names = unmet.setdefault(f"{base} {req[1]}", [])
                    if tr.name not in names:
                        names.append(tr.name)
    problems += [f"{why} (read by {', '.join(names)})" for why, names in unmet.items()]
    met = False if problems else None if unread else True
    return {"met": met, "problems": problems, "set": assume}


def _workloads(members: Dict[str, List[discover.Workload]]) -> str:
    """How the roles run, in words: Deployments, LeaderWorkerSets, or a DisaggregatedSet's."""
    ws = [w for v in members.values() for w in v]
    owners = sorted({w.owner for w in ws if w.owner})
    if owners:
        return "DisaggregatedSet " + ", ".join(owners)
    kinds = sorted({w.kind for w in ws})
    return " and ".join(k + "s" for k in kinds) if kinds else "none found"


def _flow_control(epps: Dict[str, str], cfgs: Dict[str, eppconfig.EPPConfig]) -> dict:
    """Flow Control as each EPP's configuration sets it. Behind one EPP per role the prefill
    EPP decides, since the templates read it; null when its configuration cannot be read."""
    by_epp: Dict[str, Optional[bool]] = {}
    notes = []
    for role, svc in epps.items():
        if not svc:
            notes.append("the InferencePool names no EPP")
            continue
        cfg = cfgs[svc]
        if cfg.error:
            by_epp[svc] = None
            notes.append(f"cannot read the configuration of EPP {svc}: {cfg.error}")
        else:
            by_epp[svc] = cfg.flow_control
            notes.append(f"{'on' if cfg.flow_control else 'off'} in EPP {svc}"
                         + (f" ({role})" if role else "") + f", configured by {cfg.source}")
    main = epps.get("prefill") or next(iter(epps.values()), "")
    return {"flowControl": by_epp.get(main), "flowControlByEpp": by_epp,
            "flowControlNote": "; ".join(notes)}


def _routing(pool: dict, members: Dict[str, List[discover.Workload]], pd: bool) -> dict:
    if pool.get("coordinator"):
        per_role = bool(pool.get("epps"))
        return {"routing": "coordinator", "coordinator": pool["coordinator"],
                "eppPerRole": per_role,
                "routingNote": f"Coordinator {pool['coordinator']} sends each phase through "
                               f"the Gateway, to "
                               + ("one EPP per role" if per_role else "one EPP for every role")}
    proxied = [w for w in members.get("decode", []) if w.proxy]
    if proxied:
        return {"routing": "proxy", "coordinator": "",
                "routingNote": f"the decode pods of {proxied[0].name} run the routing sidecar "
                               f"({proxied[0].proxy}), which sends each prefill to the pod "
                               f"the EPP picked"}
    if pd:
        return {"routing": "unknown", "coordinator": "",
                "routingNote": "no Coordinator fronts the stack and the decode pods run no "
                               "routing sidecar, so what sends prefill its work is not known"}
    return {"routing": "direct", "coordinator": "",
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
        why.append("the stack has no separate prefill and decode roles")
    return {"recommended": name, "why": "; ".join(why) + ".",
            "caveat": " ".join(c[0].upper() + c[1:] + "." for c in caveats)}
