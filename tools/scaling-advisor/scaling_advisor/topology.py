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

The recommendation follows Flow Control. With it on, the EPP counts requests when it
dispatches them and holds the rest in its queue, so a template must read that queue
(uncached-concurrency-fc, queue); with it off, the counts at dispatch are the arrivals
(uncached-concurrency, inflight). The routing decides whether the EPP's request counts are
client requests: behind a proxy, or a Coordinator with one EPP per role, the EPP the
templates read places each request once; behind a Coordinator with one EPP for every role,
it places each phase.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from . import discover, eppconfig, template
from .kube import Kube, KubectlError

# The built-in template for each (disaggregated, Flow Control on).
RECOMMEND = {(True, True): "uncached-concurrency-fc", (True, False): "uncached-concurrency",
             (False, True): "queue", (False, False): "inflight"}


def read(kube: Kube, pool: dict) -> dict:
    """The stack `pool` (as discover.search_pools lists it) as the contexts dialog shows it."""
    ns = pool["namespace"]
    try:
        members = discover._members(kube, pool, list(discover.PHASE_ROLES))
    except KubectlError as e:
        raise discover.DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") \
            from None
    roles = {r: [{"kind": w.kind, "name": w.name, "owner": w.owner, "size": w.size,
                  "proxy": w.proxy} for w in ws] for r, ws in members.items()}
    pd = "prefill" in roles and "decode" in roles
    out = {"roles": roles, "disaggregated": pd, "workloads": _workloads(members),
           **_flow_control(kube, pool), **_routing(pool, members, pd)}
    out.update(_recommend(out))
    return out


def _workloads(members: Dict[str, List[discover.Workload]]) -> str:
    """How the roles run, in words: Deployments, LeaderWorkerSets, or a DisaggregatedSet's."""
    ws = [w for v in members.values() for w in v]
    owners = sorted({w.owner for w in ws if w.owner})
    if owners:
        return "DisaggregatedSet " + ", ".join(owners)
    kinds = sorted({w.kind for w in ws})
    return " and ".join(k + "s" for k in kinds) if kinds else "none found"


def _flow_control(kube: Kube, pool: dict) -> dict:
    """Flow Control as each EPP's configuration sets it. Behind one EPP per role the prefill
    EPP decides, since the templates read it; null when its configuration cannot be read."""
    epps = dict(pool.get("epps") or {}) or {"": pool.get("epp", "")}
    by_epp: Dict[str, Optional[bool]] = {}
    notes = []
    for role, svc in epps.items():
        if not svc:
            notes.append("the InferencePool names no EPP")
            continue
        cfg = eppconfig.read(kube, pool["namespace"], svc)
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
    name = RECOMMEND[(t["disaggregated"], bool(fc))]
    if name not in template.builtin_names():
        return {"recommended": "", "why": ""}
    why = [("Flow Control is on, so the template counts the requests it holds back"
            if fc else "Flow Control is off, so the EPP's counts at dispatch are the arrivals"
            if fc is False else "Flow Control cannot be read and is taken to be off")]
    caveat = ""
    if t["routing"] == "coordinator" and t["disaggregated"]:
        if t["eppPerRole"]:
            why.append("its signals read the prefill EPP, which places each request once")
        else:
            caveat = ("the Coordinator sends every phase through the one EPP, so its request "
                      "counts are phases, not client requests; give each role its own EPP "
                      "for them to count requests")
    elif t["routing"] == "proxy" and t["disaggregated"]:
        why.append("behind the routing sidecar the EPP places each request once")
    elif t["routing"] == "unknown":
        caveat = "check how prefill gets its work: the templates assume a Coordinator or " \
                 "the routing sidecar"
    if not t["disaggregated"]:
        why.append("the stack has no separate prefill and decode roles")
    return {"recommended": name, "why": "; ".join(why) + ".", "caveat": caveat and
            caveat[0].upper() + caveat[1:] + "."}
