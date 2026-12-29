"""scaling-advisor: how many replicas an llm-d model needs, and why, by a KEDA scaling template.

It watches one model (the workloads that serve it, by role, and the InferencePools, EPPs and
Coordinators in front of them), replays
what KEDA and the HPA would do with the template's ScaledObjects over Prometheus history,
and explains each recommendation in plain English. It changes nothing on the cluster.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import textwrap
import time
from datetime import datetime
from typing import Dict, List, Optional

from . import collect, config, deployed, discover, engine, explain, prom, template
from .kube import Kube, KubectlError

DUR_RE = re.compile(r"(\d+(?:\.\d+)?)(s|m|h)")
DUR_UNITS = {"s": 1, "m": 60, "h": 3600}


def parse_duration(s: str) -> float:
    s = s.strip()
    if s.replace(".", "", 1).isdigit():
        return float(s)
    parts = DUR_RE.findall(s)
    if not parts or "".join(a + b for a, b in parts) != s:
        raise argparse.ArgumentTypeError(f"bad duration {s!r} (use e.g. 30s, 5m, 1h30m)")
    return sum(float(a) * DUR_UNITS[b] for a, b in parts)


def parse_set(items: List[str]) -> Dict[str, str]:
    out = {}
    for it in items or []:
        k, eq, v = it.partition("=")
        if not eq or not k:
            raise SystemExit(f"scaling-advisor: --set wants name=value, not {it!r}")
        out[k.strip()] = v
    return out


def _color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def bold(s: str) -> str:
    return f"\033[1m{s}\033[0m" if _color() else s


def warn(s: str) -> str:
    return f"\033[1;33m{s}\033[0m" if _color() else s


def dim(s: str) -> str:
    return f"\033[2m{s}\033[0m" if _color() else s


def _width() -> int:
    return max(60, min(shutil.get_terminal_size((100, 20)).columns, 110))


def _wrap(text: str, indent: int) -> str:
    width = _width()
    return textwrap.fill(text, width=width, initial_indent=" " * indent, break_on_hyphens=False,
                         subsequent_indent=" " * indent)


# ---------------------------------------------------------------- setup

class Setup:
    """The template, the model it applies to, and the scalers built from both."""

    def __init__(self, kube: Kube, tpl: str, namespace: Optional[str], name: Optional[str],
                 given: Dict[str, str], prom_: Optional[prom.Prom],
                 model: Optional[discover.Model] = None, use_deployed: bool = True,
                 scaledobjects: Optional[List[dict]] = None, pool: Optional[str] = None):
        """The model is `name`, or the one behind pool `pool`, or the only one. `model`
        reuses an earlier discovery of it, and `scaledobjects` an
        earlier listing of its namespace's ScaledObjects. With `use_deployed`, the
        template's parameters take the values the deployed ScaledObjects run, where a field
        is a lone parameter; --set still overrides them."""
        self.tpl = template.load(tpl)
        self.given = given
        self.prom = prom_
        self.context = kube.current_context()
        self.notes: List[str] = []      # this Setup's own, apart from discovery's
        if model is None:
            found = discover.pick_model(kube, namespace, name, pool)
            model = discover.model(kube, self.prom, found, self.tpl.roles(), self.given)
        self.model = model
        if self.tpl.model and self.model.model and \
                self.tpl.model.lower() != self.model.model.lower():
            self.notes.append(f"the template's constants were calibrated for "
                              f"{self.tpl.model}; this is {self.model.model}")
        # The ScaledObjects on the cluster (None when they cannot be listed), and the
        # parameter values they set.
        self.scaledobjects: Optional[List[dict]] = None
        self.deployed_values: Dict[str, str] = {}
        if use_deployed:
            self.scaledobjects = scaledobjects
            if self.scaledobjects is None:
                try:
                    self.scaledobjects = deployed.scaledobjects(kube, self.model.namespace)
                except KubectlError:
                    pass
            if self.scaledobjects is not None:
                self.deployed_values, notes = deployed.parameter_values(
                    self.tpl, self.scaledobjects,
                    {r.name: r.scale_targets() for r in self.model.roles.values()})
                self.notes += notes
        self.values = {**self.model.values(), **self.deployed_values, **self.given}
        if not self.model.epps and "epp.selector" not in self.given and any(
                p.endswith("epp.selector") for p in self.tpl.needs()):
            raise discover.DiscoveryError(
                f"no InferencePool or EPP picks the pods of model {self.model.name} in "
                f"{self.model.namespace}, and template {self.tpl.name} reads EPP metrics")
        # keda.<scaler>.<field> settings are checked when the template is filled in.
        unknown = sorted(set(self.given) - set(self.tpl.placeholders())
                         - set(discover.CHOICES)
                         - {k for k in self.given if k.startswith(template.SETTING)})
        if unknown:
            raise template.TemplateError(f"--set {', '.join(unknown)}: the template does not "
                                         f"use {'it' if len(unknown) == 1 else 'them'}")
        self.scalers = template.instantiate(self.tpl, self.values)
        self.slos = template.slos(self.tpl, self.values)

    @classmethod
    def from_args(cls, args, kube: Kube, need_prom: bool = True) -> "Setup":
        p = _prom(args, kube) if need_prom else None
        return cls(kube, args.template, args.namespace, args.model, parse_set(args.set), p,
                   use_deployed=not getattr(args, "no_deployed", False), pool=args.pool)

    def refresh(self, kube: Kube) -> None:
        """Re-read each workload's size. A transient API error keeps the last one, with a
        note in `notes`."""
        for r in self.model.roles.values():
            try:
                discover.refresh(kube, self.model.namespace, r)
            except Exception as e:  # noqa: BLE001
                self.notes.append(f"cannot read {r.workload()}: {e}")

    def source(self, name: str) -> str:
        """Where a value comes from: set, deployed, discovered or default."""
        if name in self.given:
            return "set"
        if name in self.deployed_values:
            return "deployed"
        return "discovered" if name in self.model.values() else "default"

    def default(self, name: str) -> Optional[str]:
        """The template's default for a parameter, or None when it has none."""
        return self.tpl.parameters.get(name)


def _notes(notes: List[str]) -> None:
    for n in notes:
        print(dim(f"note: {n}"), file=sys.stderr)


def _prom(args, kube: Kube) -> prom.Prom:
    """--prom, else the Prometheus of the --use context, else the kube context's."""
    return prom.resolve(kube, args.prom, args.prom_token, args.insecure,
                        saved=getattr(args, "context_prom", None), tenant=args.prom_tenant)


def use_context(args) -> None:
    """Fill the flags a saved context (--use) names: the kube context, namespace, model,
    template, Prometheus and the parameter values it sets for that template. A flag given
    with --use wins over the context's own field. A context saved with an InferencePool
    names the model by that pool, and is rewritten with the model (see migrate_context)."""
    st = config.get_context(args.use)
    if st is None:
        raise SystemExit(f"scaling-advisor: no saved context {args.use!r}; "
                         "`scaling-advisor context list` lists them")
    if args.context and args.context != st.get("cluster"):
        raise SystemExit(f"scaling-advisor: context {args.use} is on kube context "
                         f"{st.get('cluster')}, not {args.context}")
    args.context = st.get("cluster")
    for k in ("namespace", "model", "template"):
        if hasattr(args, k) and not getattr(args, k):
            setattr(args, k, st.get(k) or None)
    if hasattr(args, "pool") and not st.get("model") and not args.model and not args.pool:
        args.pool = st.get("pool") or None
        args.migrate = args.use
    args.context_prom = st.get("prometheus")
    # The values the context sets for its template come first: --set overrides them.
    if hasattr(args, "set") and getattr(args, "template", None):
        saved = config.context_parameters(st, args.template)
        args.set = [f"{k}={v}" for k, v in saved.items()] + list(args.set or [])


# ---------------------------------------------------------------- commands

def cmd_templates(args, kube: Kube) -> int:
    for name in template.builtin_names():
        t = template.load(name)
        print(bold(name))
        print(_wrap(t.description, 2))
        if t.source:
            print(dim(f"  from {t.source}"))
    return 0


def migrate_context(args, kube: Kube) -> None:
    """Rewrite a --use context saved with an InferencePool with the model that pool serves.
    When no model can be found, the command goes on with the pool, and says why."""
    if not getattr(args, "migrate", None):
        return
    try:
        m = discover.pick_model(kube, args.namespace, None, args.pool)
    except discover.DiscoveryError:
        return                      # the command reports it, with the pool named
    config.set_context_model(args.migrate, m["name"])
    print(dim(f"note: context {args.migrate} named InferencePool {args.pool}; it now names "
              f"model {m['name']}, which that pool serves"), file=sys.stderr)
    args.model, args.pool = m["name"], None


def cmd_discover(args, kube: Kube) -> int:
    p = None if args.no_prom else _prom(args, kube)
    found, scope = discover.models(kube, args.namespace)
    if scope and not args.namespace:
        print(dim(f"you may not list models in every namespace; searched {scope}. "
                  f"Pass -n NAMESPACE to search another"))
    if args.model:
        found = [x for x in found if x["name"] == args.model]
    elif args.pool:
        found = [x for x in found if args.pool in [p["name"] for p in x["pools"]]
                 + x["coordinators"]]
    if not found:
        print("no model found: no role workload carries the llm-d.ai/model label, and no "
              "InferencePool picks one")
        return 1
    roles = template.load(args.template).roles() if args.template else ["prefill", "decode"]
    for m in found:
        print(bold(f"Model {m['name']}") + f"  in {m['namespace']}, {m['workloads']}")
        for pl in m["pools"]:
            print(f"  {'pool':<8} {pl['name']}" + (f" ({pl['role']})" if pl["role"] else "")
                  + f": EPP {pl['epp'] or 'not named'}")
        have = discover.scalable_roles(m["roles"])
        try:
            st = discover.model(kube, p, m, [r for r in roles if r in have] or roles)
        except discover.DiscoveryError as e:
            print(f"  {e}")
            continue
        for c in st.coordinators:
            print(f"  {'coordinator':<8} Deployment {c.deployment}: {c.pipeline()}, "
                  f"{c.ready} ready")
        for r in st.roles.values():
            print(f"  {r.name:<8} {r.workload()}: {r.counted(r.replicas)}, "
                  f"{r.ready} ready" + (f", {r.gpus} GPUs each" if r.kind != "Deployment"
                                        else ""))
        print(dim("  values a template can use:"))
        for k, v in sorted(st.values().items()):
            print(f"    {k} = {v}")
        _notes(st.notes)
    return 0


def cmd_show(args, kube: Kube) -> int:
    s = Setup.from_args(args, kube, need_prom=not args.no_prom)
    _notes(s.model.notes)
    t = s.tpl
    print(bold(f"template {t.name}") + dim(f"  ({t.path})"))
    print(_wrap(t.description, 2))
    print(bold("values"))
    for k in t.placeholders():
        src = s.source(k)
        v = s.values.get(k, t.parameters.get(k, ""))
        dflt = s.default(k)
        print(f"  {k} = {v}  " + dim(src + (f", default {dflt}" if src == "deployed" and
                                              dflt is not None and dflt != v else "")))
    for sc in s.scalers:
        print(bold(f"\n{sc.name}") + f"  role {sc.role}, "
              f"{s.model.roles[sc.role].workload()}")
        print(f"  replicas {sc.min_replicas} to {sc.max_replicas}; fallback "
              + (f"{sc.fallback_replicas} after more than {sc.fallback_failures} failures "
                 f"({sc.fallback_behavior})" if sc.fallback else "none"))
        for d, r in (("up", sc.scale_up), ("down", sc.scale_down)):
            pols = ", ".join(f"{p.type} {p.value}/{p.period}s" for p in r.policies)
            print(f"  scale {d}: window {r.window}s, {r.select} of {pols}, "
                  f"tolerance {r.tolerance:g}")
        if sc.formula:
            print(f"  formula: {sc.formula}  (target {sc.target:g})")
            for i, term in enumerate(sc.terms, 1):
                print(dim(f"    term {i}: {term}"))
        for tr in sc.triggers:
            print(f"  {tr.name}: {tr.says}" + dim(
                f"  {tr.metric_type} {tr.threshold:g}, ignoreNullValues "
                f"{str(tr.ignore_null).lower()}"))
            print(dim(f"    {tr.query}"))
        for ob in sc.observed:
            print(f"  {ob.name}: {ob.says}" + dim("  observed by the advisor, not a KEDA trigger"))
            print(dim(f"    {ob.query}"))
    return 0


def _render(st: discover.Model, tpl: template.Template, decisions: List[engine.Decision],
            show_signals: bool) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = [bold(f"{stamp}  {st.name}") + dim(f"  template {tpl.name}")]
    for d in decisions:
        e = explain.explain(d)
        role = st.roles[d.scaler.role]
        out.append("")
        mark = "⚠ " if e.severity == "warning" else ""
        out.append(f"  {bold(f'{e.role:<8}')}  {warn(mark + e.headline) if mark else bold(e.headline)}" +
                   dim(f"  ({role.deployment}, {role.ready} ready"
                       + (f"; a replica is a group of {role.size} pods)"
                          if role.kind == "LeaderWorkerSet" else ")")))
        for r in e.reasons:
            out.append(_wrap(r, 4))
        if show_signals:
            pt = d.now
            for tr in d.scaler.triggers:
                out.append(dim(f"      {tr.name} = {_signal(d, tr.name)}"))
            if pt.metric is not None:
                out.append(dim(f"      metric {pt.metric:.4g}, terms ask {pt.terms}"))
    return "\n".join(out) + "\n"


def _signal(d: engine.Decision, name: str) -> str:
    v = d.reads.get(name)
    return f"{v:.6g}" if isinstance(v, float) else ("no data" if v is None else v.why)


def recommend(s: Setup, now: Optional[float] = None) -> List[engine.Decision]:
    out = []
    for sc in s.scalers:
        role = s.model.roles[sc.role]
        h = collect.history(s.prom, sc, role, s.model.namespace, now, s.model.notes)
        out.append(engine.decide(sc, h))
    return out


def cmd_run(args, kube: Kube) -> int:
    s = Setup.from_args(args, kube)
    _notes(s.model.notes)
    s.model.notes = []
    _notes(s.notes)
    s.notes = []
    interval = args.interval or min(sc.polling for sc in s.scalers)
    n = 0
    while True:
        try:
            decisions = recommend(s)
        except prom.PromError as e:
            print(f"scaling-advisor: Prometheus query failed: {e}", file=sys.stderr)
            decisions = None
        _notes(s.model.notes)
        s.model.notes = []
        if decisions:
            sys.stdout.write(_render(s.model, s.tpl, decisions, args.show_signals))
            sys.stdout.flush()
        n += 1
        if args.once or (args.count and n >= args.count):
            return 0
        time.sleep(interval)
        s.refresh(kube)
        _notes(s.notes)
        s.notes = []
        print()


def cmd_check(args, kube: Kube) -> int:
    from . import check
    try:
        p = _prom(args, kube)
    except SystemExit as e:             # several candidates and none chosen, or none found
        print(dim(str(e.code)), file=sys.stderr)
        p = None
    rep = check.check(kube, p, args.template, args.namespace, args.model, parse_set(args.set),
                      use_deployed=not args.no_deployed, pool=args.pool)
    marks = {check.OK: "✓", check.WARN: "!", check.FAIL: "✗"}
    paint = {check.OK: dim, check.WARN: warn, check.FAIL: bold}
    area = None
    for r in rep.results:
        if r.area != area:
            area = r.area
            print(bold(f"\n{area}"))
        line = textwrap.fill(f"{marks[r.status]} {r.text}", width=_width(),
                             initial_indent="  ", subsequent_indent="    ",
                             break_on_hyphens=False)
        print(line if r.status == check.OK else paint[r.status](line))
        if r.fix:
            print(dim(_wrap(r.fix, 4)))
    fix = ": fix the failures above" if rep.failed or rep.broken else ""
    print(bold(f"\n{args.template}: {rep.verdict}{fix}"))
    return 1 if rep.failed or rep.broken else 0


def cmd_capacity(args, kube: Kube) -> int:
    """How close each model server is to its hard capacity, from its own limits and
    readings, whatever the template. See capacity.py."""
    import json as _json
    from . import capacity
    source = args.source
    p = None
    if source in ("auto", "prom"):
        try:
            p = _prom(args, kube)
            ok, msg = prom.probe(prom.Prom(kube, p.ep, timeout=15))
        except SystemExit as e:
            ok, msg = False, str(e.code)
        if not ok:
            if source == "prom":
                raise SystemExit(f"scaling-advisor: Prometheus is unreachable: {msg}")
            print(dim(f"note: Prometheus is unreachable ({msg}); reading the pods directly "
                      f"through the API server's pod proxy"), file=sys.stderr)
            p, source = None, "pods"
        else:
            source = "prom"
    found = discover.pick_model(kube, args.namespace, args.model, args.pool)
    roles = list(discover.scalable_roles(found.get("roles") or {})) or ["decode"]
    st = discover.model(kube, p, found, roles, parse_set(args.set))
    pl = capacity.plan(kube, st)
    _notes(st.notes + pl.notes)
    if not pl.engines:
        print(f"scaling-advisor: no Running model server of {st.roles[pl.role].workload()}",
              file=sys.stderr)
        return 1
    if not args.json:
        print(bold(f"Model {st.name}") + f"  in {st.namespace}: {len(pl.engines)} model servers "
              f"({st.roles[pl.role].workload()})")
        for line in capacity.describe_limits(pl):
            print(_wrap(line, 2))
        print()
    results = []
    if source == "prom":
        role = st.roles[pl.role]
        epp = st.values().get(f"{pl.role}.epp.selector", "")
        span = int(args.range or 0)
        step = max(15, int(args.window)) if span else 15
        times = collect.grid(span, None, step) if span else [time.time()]
        notes: List[str] = []
        reads = capacity.from_prometheus(p, role.selector, epp, times, step, args.window, notes)
        _notes(notes)
        results = [(rd, capacity.evaluate(pl, rd)) for rd in reads if rd.pods]
        if results and not args.json:
            shown = results if args.all else results[-1:]
            sys.stdout.write(capacity.render(pl, shown, bold, warn, dim))
    else:
        sc = capacity.Scraper(kube, st.namespace, pl.engines, pl.epp_pods)
        prev = sc.snapshot()
        for _ in range(max(1, args.count or 1)):
            time.sleep(args.window)
            cur = sc.snapshot()
            rd = sc.reading(prev, cur)
            prev = cur
            _notes(sc.notes)
            sc.notes = []
            if rd.pods:
                results.append((rd, capacity.evaluate(pl, rd)))
                if not args.json:
                    sys.stdout.write(capacity.render(pl, results[-1:], bold, warn, dim))
                    sys.stdout.flush()
    if not results:
        print("scaling-advisor: no reading of the model servers", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(capacity.to_json(pl, results), indent=2, default=str))
    elif len(results) > 1:
        sys.stdout.write(capacity.render_summary(results, bold, dim))
    return 0


def cmd_dashboard(args, kube: Kube) -> int:
    from . import dashboard
    state = dashboard.State(args.kubeconfig, args.context, args.prom, args.prom_token,
                            args.insecure, args.prom_tenant)
    return dashboard.serve(state, args.port, args.open, context=args.use)


def _describe_context(st: dict) -> str:
    ep = st.get("prometheus")
    what = (f"model {st['model']} in {st.get('namespace')}" if st.get("model") else
            f"InferencePool {st.get('namespace')}/{st.get('pool')} (until it is used: it then "
            f"names the model that pool serves)")
    return (f"kube context {st.get('cluster')}, {what}"
            + f"; Prometheus {prom.Endpoint.from_dict(ep).describe() if ep else 'of the kube context'}"
            + (f"; template {st['template']}" if st.get("template") else ""))


def cmd_context(args, kube: Kube) -> int:
    if args.action == "list":
        saved = config.saved_contexts()
        if not saved:
            print("no saved context; `scaling-advisor context save NAME` saves one")
            return 0
        for name, st in sorted(saved.items()):
            print(bold(name))
            print(_wrap(_describe_context(st), 2))
        return 0
    if args.action == "reset":
        if not args.yes:
            raise SystemExit("scaling-advisor: `context reset` forgets every saved context and "
                             "every kube context's Prometheus choice, for the dashboard too; "
                             "pass --yes to do it")
        n = config.reset_contexts()
        print(f"forgot {n['contexts']} saved context{'s' if n['contexts'] != 1 else ''} and "
              f"{n['prometheus']} Prometheus choice{'s' if n['prometheus'] != 1 else ''}")
        return 0
    if not args.name:
        raise SystemExit(f"scaling-advisor: usage: scaling-advisor context {args.action} NAME")
    if args.action == "remove":
        if not config.remove_context(args.name):
            print(f"no saved context {args.name!r}", file=sys.stderr)
            return 1
        print(f"removed context {args.name}")
        return 0
    if args.action == "show":
        st = config.get_context(args.name)
        if st is None:
            print(f"no saved context {args.name!r}", file=sys.stderr)
            return 1
        print(bold(args.name))
        print(_wrap(_describe_context(st), 2))
        print(dim(f"  saved in {config.path()}"))
        return 0
    # save: the model must be there. The Prometheus is --prom, else the one the context
    # already reads, else the kube context's; the template is -t, else the context's.
    try:
        name = config.check_context_name(args.name)
    except ValueError as e:
        raise SystemExit(f"scaling-advisor: {e}") from None
    kube.check()
    old = config.get_context(name)
    if old and old.get("cluster") != kube.current_context():
        old = {}                                # another kube context: nothing carries over
    found = discover.pick_model(kube, args.namespace, args.model, args.pool)
    args.context_prom = (old or {}).get("prometheus")
    p = _prom(args, kube)
    tpl = args.template or (old or {}).get("template")
    if args.template:
        template.load(tpl)                      # a TemplateError names what is wrong
        if os.path.isfile(tpl):
            tpl = os.path.abspath(tpl)
    existed = old is not None
    path = config.save_context(name, {"cluster": kube.current_context(),
                                      "namespace": found["namespace"], "model": found["name"],
                                      "prometheus": p.ep.to_dict(), "template": tpl,
                                      "parameters": (old or {}).get("parameters")})
    ok, msg = prom.probe(prom.Prom(kube, p.ep, timeout=15))
    print(f"{'updated' if existed else 'saved'} context {name} in {path}")
    print(_wrap(_describe_context(config.get_context(name)), 2))
    if not ok:
        print(warn(f"  the Prometheus is unreachable: {msg}"))
    return 0


def cmd_prom(args, kube: Kube) -> int:
    ctx = kube.current_context()
    if args.action == "show":
        saved = config.get_prometheus(ctx)
        if not saved:
            print(f"no Prometheus saved for kube context {ctx}; `scaling-advisor prom select` picks one")
            return 1
        ep = prom.Endpoint.from_dict(saved)
        ok, msg = prom.probe(prom.Prom(kube, ep, timeout=15))
        print(f"{ep.describe()}  ({ep.source})  {'ok' if ok else 'unreachable'}: {msg}")
        print(f"kube context {ctx}, saved in {config.path()}")
        return 0 if ok else 1
    if args.action == "forget":
        config.set_prometheus(ctx, None)
        print(f"forgot the Prometheus choice for kube context {ctx}")
        return 0
    if args.action == "set":
        if not args.arg:
            raise SystemExit("scaling-advisor: usage: scaling-advisor prom set URL [--token] "
                             "[--insecure] [--prom-tenant TENANT]")
        ep = prom.with_tenant(prom.Endpoint(kind="url", source="scaling-advisor prom set",
                                            url=prom.base_url(args.arg), token=args.token,
                                            insecure=args.insecure), args.prom_tenant)
        ok, msg = prom.probe(prom.Prom(kube, ep, timeout=15))
        config.set_prometheus(ctx, ep.to_dict())
        auth = "with the kubeconfig token" if ep.token else "without a token"
        print(f"saved {ep.describe()} ({auth}) for kube context {ctx}; "
              f"{'ok' if ok else 'unreachable'}: {msg}")
        return 0
    eps, notes = prom.discover(kube, args.prom_tenant)
    _notes(notes)
    if args.action == "list":
        if not eps:
            print("no Prometheus endpoint found")
            return 1
        prom.print_candidates(kube, eps, probe_them=not args.no_probe, out=sys.stdout)
        saved = config.get_prometheus(ctx)
        if saved:
            print(f"selected: {prom.Endpoint.from_dict(saved).describe()}")
        return 0
    if args.arg:
        if not args.arg.isdigit() or not 1 <= int(args.arg) <= len(eps):
            raise SystemExit(f"scaling-advisor: pick a number between 1 and {len(eps)} "
                             "(see `scaling-advisor prom list`)")
        ep = eps[int(args.arg) - 1]
        path = config.set_prometheus(ctx, ep.to_dict())
        print(f"using {ep.describe()} for kube context {ctx} (saved in {path})")
        return 0
    config.set_prometheus(ctx, None)
    prom.select(kube, interactive=True, tenant=args.prom_tenant)
    return 0


# ---------------------------------------------------------------- argument parsing

def _globals(p: argparse.ArgumentParser, suppress: bool) -> None:
    d = {"default": argparse.SUPPRESS} if suppress else {}
    g = p.add_argument_group("cluster")
    g.add_argument("--context", metavar="KUBE_CONTEXT", help="kube context (passed to kubectl)",
                   **d)
    g.add_argument("--kubeconfig", help="kubeconfig file (passed to kubectl)", **d)
    g.add_argument("--prom", metavar="URL", help="Prometheus URL; skips discovery", **d)
    g.add_argument("--prom-token", action="store_true",
                   help="send the kubeconfig user's bearer token to --prom", **d)
    g.add_argument("--insecure", action="store_true", help="skip TLS verification for --prom", **d)
    g.add_argument("--prom-tenant", metavar="TENANT",
                   help="Grafana Mimir (or Cortex) tenant: sent as the X-Scope-OrgID header", **d)
    g.add_argument("--use", metavar="CONTEXT", help="a saved context (see `scaling-advisor "
                                                     "context list`): its kube context, "
                                                     "namespace, model, "
                                                     "Prometheus and template", **d)


def _model_args(p: argparse.ArgumentParser, template_required: bool = True) -> None:
    if template_required:
        p.add_argument("template", nargs="?",
                       help="built-in template name (see `scaling-advisor templates`) or a "
                            "template file; default: the --use context's")
    g = p.add_argument_group("which model")
    g.add_argument("-n", "--namespace", help="the model's namespace (default: search all)")
    g.add_argument("--model", help="the model: its pods' llm-d.ai/model label (needed when "
                                   "there is more than one)")
    g.add_argument("--pool", help="name the model by an InferencePool (or Coordinator) in "
                                  "front of it")
    if template_required:
        g.add_argument("--set", action="append", metavar="NAME=VALUE",
                       help="override a template parameter or a discovered value; repeatable")
        g.add_argument("--no-deployed", action="store_true",
                       help="use the template's defaults, not the values the deployed "
                            "ScaledObjects set")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="scaling-advisor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    _globals(ap, suppress=False)
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")

    st = sub.add_parser("templates", help="list the built-in templates")
    _globals(st, suppress=True)

    sd = sub.add_parser("discover", help="find the models, their workloads by role, the "
                                         "InferencePools in front of them, and the values a "
                                         "template would get")
    _globals(sd, suppress=True)
    _model_args(sd, template_required=False)
    sd.add_argument("-t", "--template", help="look for this template's roles "
                                             "(default: prefill and decode)")
    sd.add_argument("--no-prom", action="store_true",
                    help="skip Prometheus: no check of the EPP job or role labels")

    sh = sub.add_parser("show", help="print a template filled in for a model: values, bounds, "
                                     "behavior, formulas and queries")
    _globals(sh, suppress=True)
    _model_args(sh)
    sh.add_argument("--no-prom", action="store_true",
                    help="skip Prometheus: no check of the EPP job or role labels")

    sr = sub.add_parser("run", help="recommend replicas for each role, every interval")
    _globals(sr, suppress=True)
    _model_args(sr)
    sr.add_argument("-i", "--interval", type=parse_duration,
                    help="time between recommendations (default: the template's pollingInterval)")
    sr.add_argument("--once", action="store_true", help="print one recommendation and exit")
    sr.add_argument("--count", type=int, help="stop after this many recommendations")
    sr.add_argument("--show-signals", action="store_true",
                    help="also print each trigger's latest value")

    sc = sub.add_parser("check", help="check, without replaying anything, that a model is "
                                      "compatible with a template: its objects, metrics "
                                      "and ScaledObjects")
    _globals(sc, suppress=True)
    _model_args(sc)

    sk = sub.add_parser("capacity", help="how close each model server is to its hard "
                                         "capacity, whatever the template: its limits, "
                                         "and which resource binds")
    _globals(sk, suppress=True)
    _model_args(sk, template_required=False)
    sk.add_argument("--set", action="append", metavar="NAME=VALUE",
                    help="override a discovered value (e.g. decode.deployment=NAME); repeatable")
    sk.add_argument("--source", choices=["auto", "prom", "pods"], default="auto",
                    help="read Prometheus, or the pods through the API server's pod proxy "
                         "(default: Prometheus when it answers, else the pods)")
    sk.add_argument("-w", "--window", type=parse_duration, default=30.0,
                    help="the window rates are read over (default 30s)")
    sk.add_argument("--range", type=parse_duration,
                    help="prom: judge every window over this much history (e.g. 6h)")
    sk.add_argument("--all", action="store_true", help="--range: print every reading")
    sk.add_argument("--count", type=int, default=1,
                    help="pods: take this many readings, one per window (default 1)")
    sk.add_argument("--json", action="store_true", help="print the readings and verdicts as JSON")

    sb = sub.add_parser("dashboard", help="serve a local web dashboard: signals, replicas, "
                                          "SLO attainment and predictions")
    _globals(sb, suppress=True)
    sb.add_argument("--port", type=int, default=8787, help="port on 127.0.0.1 (default 8787; "
                                                          "0 picks a free one)")
    sb.add_argument("--open", action="store_true", help="open the dashboard in a browser")

    sp = sub.add_parser("prom", help="find, select and save the cluster's Prometheus")
    _globals(sp, suppress=True)
    sp.add_argument("action", choices=["list", "select", "show", "set", "forget"])
    sp.add_argument("arg", nargs="?", help="select: candidate number; set: URL")
    sp.add_argument("--no-probe", action="store_true", help="list: do not test each candidate")
    sp.add_argument("--token", action="store_true", help="set: send the kubeconfig bearer token")

    ss = sub.add_parser("context", help="save, list and remove contexts: a kube context, a "
                                      "model and the Prometheus to read")
    _globals(ss, suppress=True)
    ss.add_argument("action", choices=["list", "show", "save", "remove", "reset"])
    ss.add_argument("name", nargs="?", help="the context's name")
    _model_args(ss, template_required=False)
    ss.add_argument("-t", "--template", help="save: the template to use with the context")
    ss.add_argument("--yes", action="store_true", help="reset: do it")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if not args.cmd:
        ap.print_help()
        return 2
    if args.use and args.cmd not in ("context", "templates"):
        use_context(args)
    if args.cmd in ("show", "run", "check") and not args.template:
        ap.error(f"{args.cmd}: name a template, or --use a context saved with one")
    kube = Kube(args.context, args.kubeconfig)
    if args.cmd not in ("templates", "context"):
        kube.check()
        migrate_context(args, kube)
    cmds = {"templates": cmd_templates, "discover": cmd_discover, "show": cmd_show,
            "run": cmd_run, "prom": cmd_prom, "dashboard": cmd_dashboard, "check": cmd_check,
            "context": cmd_context, "capacity": cmd_capacity}
    try:
        return cmds[args.cmd](args, kube)
    except (template.TemplateError, discover.DiscoveryError) as e:
        print(f"scaling-advisor: {e}", file=sys.stderr)
        return 1
    except prom.PromError as e:
        print(f"scaling-advisor: Prometheus query failed: {e}", file=sys.stderr)
        print("scaling-advisor: `scaling-advisor prom list` shows the candidates; "
              "`scaling-advisor prom select` picks another", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
