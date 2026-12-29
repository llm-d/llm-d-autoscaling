"""`scaling-advisor dashboard`: a local web page backed by the advisor.

A standard-library HTTP server on 127.0.0.1 serves the page in `web/` and a JSON API
(docs/plans/scaling-advisor/dashboard.md). It reads the cluster with the user's kubectl
credentials, so every API call must carry `X-Scaling-Advisor: 1` and come from the page's own
origin: another site cannot send that header without a CORS preflight, which this server
never answers.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import (capacity, check, config, deployed, discover, metrics, pages, prom, template,
               throughput, timeline, topology)
from .cli import Setup
from .kube import Kube, KubectlError

WEB = Path(__file__).parent / "web"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".woff2": "font/woff2",
         ".txt": "text/plain; charset=utf-8"}
# Discovery is kept this long; the workloads' sizes are re-read on every call.
MODEL_TTL = 600
# A namespace's ScaledObjects are listed at most this often: the page and its template
# details share one listing.
SO_TTL = 10
# The capacity check: its limits and whether Prometheus answers are re-read this often;
# read from the pods, a reading spans at least CAPACITY_WINDOW seconds, follows on from the
# last one when that is under CAPACITY_STALE seconds old, and the last CAPACITY_KEEP stay.
CAPACITY_TTL = 300
CAPACITY_WINDOW = 10
CAPACITY_STALE = 600
CAPACITY_KEEP = 720


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


class State:
    """Per-cluster kubectl and Prometheus, and the models discovered so far. A cluster is a
    kube context.

    A call may name a saved context (`use`): its Prometheus, when it has one, replaces the
    cluster's."""

    def __init__(self, kubeconfig: Optional[str], context: Optional[str],
                 prom_url: Optional[str], prom_token: bool, insecure: bool,
                 tenant: Optional[str] = None):
        self.kubeconfig = kubeconfig
        self.context = context
        self.tenant = tenant              # --prom-tenant: the tenant of a Mimir found or given
        # --prom applies to the cluster it was given with: --context, or the current one.
        self.override = ((context or self.kube(None).current_context()), prom_url, prom_token,
                         insecure) if prom_url else None
        self.lock = threading.Lock()
        self.proms: Dict[Tuple, prom.Prom] = {}       # (cluster, endpoint key or None)
        self.candidates: Dict[str, List[prom.Endpoint]] = {}
        self.models: Dict[Tuple, Tuple[float, discover.Model]] = {}
        self.listed: Dict[Tuple[str, str], Tuple[float, List[dict]]] = {}
        self.locks: Dict[Tuple, threading.Lock] = {}
        self.capacities: Dict[Tuple, dict] = {}        # (cluster, ns, model, endpoint key)
        self.probed: Dict[Tuple, Tuple[float, bool]] = {}

    def kube(self, cluster: Optional[str]) -> Kube:
        return Kube(cluster or self.context, self.kubeconfig)

    def clusters(self) -> dict:
        k = self.kube(None)
        names = [n for n in k.run(["config", "get-contexts", "-o", "name"]).split() if n]
        return {"clusters": names, "current": self.context or k.current_context()}

    def saved(self, cluster: str, name: Optional[str]) -> Optional[dict]:
        """The saved context `name`, or None when no name is given. It must be on `cluster`."""
        if not name:
            return None
        st = config.get_context(str(name))
        if st is None:
            raise ApiError(404, f"There is no saved context named {name}.")
        if st.get("cluster") != cluster:
            raise ApiError(400, f"Context {name} is on cluster {st.get('cluster')}, not {cluster}.")
        return st

    def prom_for(self, cluster: str, use: Optional[str] = None) -> prom.Prom:
        saved = self.saved(cluster, use)
        if saved and saved.get("prometheus"):
            ep = prom.Endpoint.from_dict(saved["prometheus"])
            with self.lock:
                return self.proms.setdefault((cluster, ep.key), prom.Prom(self.kube(cluster), ep))
        with self.lock:
            if (cluster, None) in self.proms:
                return self.proms[(cluster, None)]
        kube = self.kube(cluster)
        if self.override and self.override[0] == cluster:
            _, url, tok, ins = self.override
            p = prom.Prom(kube, prom.with_tenant(prom.Endpoint(
                kind="url", source="--prom", url=prom.base_url(url), token=tok, insecure=ins),
                self.tenant))
        else:
            saved = config.get_prometheus(cluster)
            if saved:
                p = prom.Prom(kube, prom.with_tenant(prom.Endpoint.from_dict(saved),
                                                     self.tenant))
            else:
                eps, _ = prom.discover(kube, self.tenant)
                if len(eps) != 1:
                    with self.lock:
                        self.candidates[cluster] = eps
                    raise ApiError(409, "Pick the Prometheus to read for this cluster."
                                   if eps else "No Prometheus found on this cluster. Enter "
                                   "its URL.", needProm=True)
                config.set_prometheus(cluster, eps[0].to_dict())
                p = prom.Prom(kube, eps[0])
        with self.lock:
            self.proms[(cluster, None)] = p
        return p

    def prom_info(self, cluster: str, use: Optional[str] = None, find: bool = False) -> dict:
        """The Prometheus in use, and the candidates discovery finds: only when none is in
        use, or with `find` (discovery is slow)."""
        saved = self.saved(cluster, use)
        try:
            p = self.prom_for(cluster, use)
            out = {"selected": {"describe": p.ep.describe(), "source": p.ep.source,
                                "own": bool(saved and saved.get("prometheus")),
                                "mimir": p.ep.mimir, "tenant": p.ep.tenant}}
        except ApiError:
            out = {"selected": None}
        eps: List[prom.Endpoint] = []
        if find:
            eps, _ = prom.discover(self.kube(cluster), self.tenant)
            with self.lock:
                self.candidates[cluster] = eps
        elif out["selected"] is None:
            eps = self.candidates.get(cluster, [])
        out["candidates"] = [{"index": i, "describe": e.describe(), "source": e.source,
                              "mimir": e.mimir}
                             for i, e in enumerate(eps, 1)]
        return out

    def endpoint(self, cluster: str, choice: dict) -> prom.Endpoint:
        """The Prometheus a choice names, once it answers: `{"url", "token", "insecure"}` or
        a discovered candidate's `{"index"}`, either with a Mimir `tenant`. A URL with
        `"backend": "mimir"` is read under Mimir's /prometheus prefix, given or not."""
        kube = self.kube(cluster)
        if isinstance(choice.get("endpoint"), prom.Endpoint):
            ep = choice["endpoint"]
        elif choice.get("url"):
            url, path = prom.base_url(str(choice["url"])), ""
            if choice.get("backend") == "mimir":
                url, path = prom.mimir_url(url)
            ep = prom.Endpoint(kind="url", source="dashboard", url=url, path=path,
                               token=bool(choice.get("token")),
                               insecure=bool(choice.get("insecure")))
        else:
            eps = self.candidates.get(cluster) or prom.discover(kube, self.tenant)[0]
            i = choice.get("index")
            if not isinstance(i, int) or not 1 <= i <= len(eps):
                raise ApiError(400, f"Pick a candidate between 1 and {len(eps)}.")
            ep = eps[i - 1]
        ep = prom.with_tenant(ep, str(choice.get("tenant") or ""))
        ok, msg = prom.probe(prom.Prom(kube, ep, timeout=15))
        if not ok:
            raise ApiError(502, f"Prometheus at {ep.describe()} is unreachable: {msg}")
        return ep

    def set_prom(self, body: dict) -> dict:
        cluster = str(body.get("cluster") or "")
        if not cluster:
            raise ApiError(400, "No cluster given.")
        kube = self.kube(cluster)
        name = body.get("use") or None
        saved = self.saved(cluster, name)
        ep = self.endpoint(cluster, body)
        with self.lock:
            if saved is not None:           # the context keeps its own choice
                config.save_context(name, {**saved, "prometheus": ep.to_dict()})
            else:
                config.set_prometheus(cluster, ep.to_dict())
                self.proms[(cluster, None)] = prom.Prom(kube, ep)
            self.models = {k: v for k, v in self.models.items() if k[0] != cluster}
            self.listed = {k: v for k, v in self.listed.items() if k[0] != cluster}
        return self.prom_info(cluster, name)

    def list_models(self, cluster: str, namespace: Optional[str]) -> dict:
        """The models in `namespace` (or every one the user may list), as /api/models lists
        them. A saved context of this cluster and namespace that still names an
        InferencePool is rewritten with the model that pool serves (`migrated`)."""
        kube = self.kube(cluster)
        found, scope = discover.models(kube, namespace)
        migrated = []
        with self.lock:
            for name, ctx in config.saved_contexts().items():
                if ctx.get("model") or not ctx.get("pool") or ctx.get("cluster") != cluster:
                    continue
                mine = [m for m in found if m["namespace"] == ctx.get("namespace") and (
                    ctx["pool"] == m["name"] or ctx["pool"] in m["coordinators"]
                    or any(p["name"] == ctx["pool"] for p in m["pools"]))]
                if len(mine) == 1:
                    config.set_context_model(name, mine[0]["name"])
                    migrated.append(name)
        return {"models": found, "namespace": scope, "migrated": migrated}

    def list_contexts(self) -> dict:
        out = []
        for name, st in sorted(config.saved_contexts().items()):
            ep = st.get("prometheus")
            out.append({"name": name, **{k: st.get(k) for k in config.CONTEXT_FIELDS
                                         if k != "prometheus"},
                        # Saved before models: the InferencePool it names, until it is used.
                        **({"pool": st.get("pool")} if not st.get("model") else {}),
                        "prometheus": prom.Endpoint.from_dict(ep).describe() if ep else None,
                        "mimir": prom.Endpoint.from_dict(ep).mimir if ep else None,
                        "tenant": prom.Endpoint.from_dict(ep).tenant if ep else None})
        return {"contexts": out}

    def save_context(self, body: dict) -> dict:
        """Create or edit a saved context. `previous` names
        the one being edited, so a new `name` renames it. `prometheus` is "default" (the
        cluster's, the default), "keep" (the one `previous` has) or a choice for
        `endpoint`."""
        cluster = str(body.get("cluster") or "")
        ns, model = str(body.get("namespace") or ""), str(body.get("model") or "")
        if not cluster or not ns or not model:
            raise ApiError(400, "A context needs a cluster, a namespace and a model.")
        try:
            name = config.check_context_name(str(body.get("name") or ""))
        except ValueError as e:
            raise ApiError(400, _sentence(str(e))) from None
        previous = str(body.get("previous") or "") or None
        old = config.get_context(previous) if previous else None
        if previous and old is None:
            raise ApiError(404, f"There is no saved context named {previous}.")
        if name != previous and config.get_context(name) is not None:
            raise ApiError(409, f"A context named {name} already exists.")
        choice = body.get("prometheus") or "default"
        if choice == "default":
            ep = None
        elif choice == "keep" or isinstance(choice, dict) and choice.get("keep"):
            ep = (old or {}).get("prometheus") if (old or {}).get("cluster") == cluster else None
            if ep and isinstance(choice, dict):
                # Keep the endpoint, with the tenant the form names now (none clears it).
                e = prom.set_tenant(prom.Endpoint.from_dict(ep), str(choice.get("tenant") or ""))
                ep = self.endpoint(cluster, {"endpoint": e}).to_dict()
        elif isinstance(choice, dict):
            ep = self.endpoint(cluster, choice).to_dict()
        else:
            raise ApiError(400, "prometheus is \"default\", \"keep\", {\"keep\": true, "
                                "\"tenant\"} or a choice.")
        with self.lock:
            config.save_context(name, {"cluster": cluster, "namespace": ns, "model": model,
                                     "prometheus": ep,
                                     "template": str(body.get("template") or "") or None,
                                     # Edited by /api/contexts/parameters; a rename keeps
                                     # them, and a new context may start from the page's.
                                     "parameters": (old or {}).get("parameters") if old
                                     else _parameters(body.get("parameters"))})
            if previous and previous != name:
                config.remove_context(previous)
            self.models = {k: v for k, v in self.models.items() if k[0] != cluster}
            self.listed = {k: v for k, v in self.listed.items() if k[0] != cluster}
        return {**self.list_contexts(), "saved": name}

    def save_parameters(self, body: dict) -> dict:
        """Set the parameter values a saved context uses with one template."""
        name, tpl = str(body.get("name") or ""), str(body.get("template") or "")
        values = body.get("parameters") or {}
        if not tpl or not isinstance(values, dict):
            raise ApiError(400, "Give a template and its parameters as an object.")
        values = {str(k): str(v) for k, v in values.items() if v is not None and str(v) != ""}
        with self.lock:
            try:
                config.set_context_parameters(name, tpl, values)
            except KeyError:
                raise ApiError(404, f"There is no saved context named {name}.") from None
        return self.list_contexts()

    def remove_context(self, body: dict) -> dict:
        name = str(body.get("name") or "")
        if not config.remove_context(name):
            raise ApiError(404, f"There is no saved context named {name}.")
        return self.list_contexts()

    def reset(self) -> dict:
        """Factory settings for contexts: no saved context, no Prometheus chosen per
        cluster. A --prom given to the dashboard still applies."""
        with self.lock:
            removed = config.reset_contexts()
            self.proms.clear()
            self.candidates.clear()
            self.models.clear()
            self.listed.clear()
        return {**self.list_contexts(), "removed": removed}

    def scaledobjects(self, kube: Kube, cluster: str, ns: str) -> Optional[List[dict]]:
        """The namespace's ScaledObjects, listed at most every SO_TTL seconds; None when
        they cannot be listed."""
        now = time.time()
        with self.lock:
            hit = self.listed.get((cluster, ns))
        if hit and now - hit[0] < SO_TTL:
            return hit[1]
        try:
            items = deployed.scaledobjects(kube, ns)
        except KubectlError:
            return None
        with self.lock:
            self.listed[(cluster, ns)] = (now, items)
        return items

    def setup(self, body: dict, refresh: bool = True):
        """The template on the model, and the lock that guards the model's sizes. Without
        `refresh`, a cached model keeps the sizes last read, and nothing waits on the lock."""
        cluster = str(body.get("cluster") or self.context or self.kube(None).current_context())
        tpl = str(body.get("template") or "")
        if not tpl:
            raise ApiError(400, "No template given.")
        given = {str(k): str(v) for k, v in (body.get("set") or {}).items()
                 if v is not None and str(v) != ""}
        ns, name = body.get("namespace") or None, body.get("model") or None
        kube = self.kube(cluster)
        p = self.prom_for(cluster, body.get("use") or None)
        deps = tuple(sorted((k, v) for k, v in given.items() if k.endswith(".deployment")))
        # Templates that scale the same roles share one discovery of the model.
        key = (cluster, ns, name, tuple(sorted(template.load(tpl).roles())), deps, p.ep.key)
        with self.lock:
            lock = self.locks.setdefault(key, threading.Lock())
            cached = self.models.get(key)
        if cached and time.time() - cached[0] > MODEL_TTL:
            cached = None
        objs = self.scaledobjects(kube, cluster, cached[1].namespace) if cached else None
        s = Setup(kube, tpl, ns, name, given, p, cached[1] if cached else None,
                  scaledobjects=objs)
        if cached and refresh:
            with lock:                  # the Model is shared by every call on it
                s.refresh(kube)
        elif not cached:
            with self.lock:
                self.models[key] = (time.time(), s.model)
                if s.scaledobjects is not None:
                    self.listed[(cluster, s.model.namespace)] = (time.time(), s.scaledobjects)
        return s, lock

    def check(self, body: dict) -> dict:
        """`scaling-advisor check` for the page: is the model compatible with the template?"""
        cluster = str(body.get("cluster") or self.context or self.kube(None).current_context())
        tpl = str(body.get("template") or "")
        if not tpl:
            raise ApiError(400, "No template given.")
        given = {str(k): str(v) for k, v in (body.get("set") or {}).items()
                 if v is not None and str(v) != ""}
        use = body.get("use") or None
        self.saved(cluster, use)
        try:
            p = self.prom_for(cluster, use)
        except ApiError:
            p = None                        # check reports the missing Prometheus itself
        rep = check.check(self.kube(cluster), p, tpl, body.get("namespace") or None,
                          body.get("model") or None, given)
        return {"template": tpl, "failed": rep.failed, "broken": rep.broken,
                "warned": rep.warned, "verdict": rep.verdict,
                "results": [{"area": r.area, "status": r.status, "text": r.text,
                             "fix": r.fix, "runtime": r.runtime} for r in rep.results]}

    def filled(self, body: dict) -> dict:
        """The template filled in for the selection, beside the ScaledObjects KEDA runs."""
        # It reads the model as the last refresh left it: waiting for the page's timeline,
        # which holds the model's lock while it queries Prometheus, would stall it.
        s, _ = self.setup(body, refresh=False)
        return pages.filled_page(s)

    def timeline(self, body: dict) -> dict:
        s, lock = self.setup(body)
        pred = body.get("predict") or {}
        try:
            start = float(body.get("start", -3600))
            end = body.get("end")
            end = None if end is None else float(end)
            horizon = float(pred.get("horizon", 1800))
        except (TypeError, ValueError):
            raise ApiError(400, "start, end and horizon must be numbers.") from None
        with lock:
            d = timeline.build(s, start, end, horizon, kube=self.kube(s.context))
        d["throughput"] = throughput.attach(d)
        return d

    def capacity(self, body: dict) -> dict:
        """`scaling-advisor capacity` for the page: each model server against its hard
        capacity, whatever the template. From Prometheus over the range when it answers,
        else from the pods through the API server's pod proxy: then each call adds one
        reading, since the last call or over CAPACITY_WINDOW, to a history kept here."""
        cluster = str(body.get("cluster") or self.context or self.kube(None).current_context())
        ns, name = body.get("namespace") or None, body.get("model") or None
        use = body.get("use") or None
        try:
            start = float(body.get("start", -3600))
            end = body.get("end")
            end = None if end is None else float(end)
        except (TypeError, ValueError):
            raise ApiError(400, "start and end must be numbers.") from None
        kube = self.kube(cluster)
        p = self._capacity_prom(cluster, use)
        key = (cluster, ns, name, p.ep.key if p else None)
        with self.lock:
            st = self.capacities.setdefault(key, {"lock": threading.Lock(), "t": 0.0})
        with st["lock"]:
            if time.time() - st["t"] > CAPACITY_TTL:
                found = discover.pick_model(kube, ns, name)
                roles = list(discover.scalable_roles(found.get("roles") or {})) or ["decode"]
                m = discover.model(kube, p, found, roles)
                st.update(t=time.time(), plan=capacity.plan(kube, m), notes=list(m.notes))
            pl = st["plan"]
            if not pl.engines:
                raise ApiError(404, f"No Running model server of "
                               f"{pl.model.roles[pl.role].workload()}.")
            notes: List[str] = []
            now = time.time()
            if p is not None:
                begin = now + start if start <= 0 else start
                times, step = capacity.prom_grid(begin, end)
                results = capacity.prom_results(p, pl, times, step, step, notes)
                source = "prometheus"
            else:
                if end is not None:
                    raise ApiError(400, "Without a Prometheus that answers, the capacity check "
                                   "reads the pods live: it has no history to show.")
                results = self._capacity_scrape(kube, st, pl, notes)
                since = now + start if start <= 0 else start
                results = [x for x in results if x[0].t >= since]
                source = "pods"
        out = capacity.series(pl, results)
        out.update(source=source, notes=st["notes"] + out["notes"] + notes,
                   start=(now + start if start <= 0 else start),
                   end=end if end is not None else now, live=end is None, now=now)
        return out

    def _capacity_prom(self, cluster: str, use: Optional[str]) -> Optional[prom.Prom]:
        """The Prometheus to read, None when it does not answer (probed every CAPACITY_TTL)."""
        try:
            p = self.prom_for(cluster, use)
        except ApiError:
            return None
        with self.lock:
            hit = self.probed.get((cluster, p.ep.key))
        if not hit or time.time() - hit[0] > CAPACITY_TTL:
            ok, _ = prom.probe(prom.Prom(self.kube(cluster), p.ep, timeout=15))
            hit = (time.time(), ok)
            with self.lock:
                self.probed[(cluster, p.ep.key)] = hit
        return p if hit[1] else None

    def _capacity_scrape(self, kube: Kube, st: dict, pl, notes: List[str]) -> list:
        """One more reading of the pods: from the last snapshot when it is recent enough,
        else from two snapshots CAPACITY_WINDOW apart. Keeps CAPACITY_KEEP readings."""
        sc = capacity.Scraper(kube, pl.model.namespace, pl.engines, pl.epp_pods)
        prev = st.get("snapshot")
        if prev is None or time.time() - prev[0] > CAPACITY_STALE:
            prev = sc.snapshot()
            time.sleep(CAPACITY_WINDOW)
        elif time.time() - prev[0] < CAPACITY_WINDOW:
            time.sleep(CAPACITY_WINDOW - (time.time() - prev[0]))
        cur = sc.snapshot()
        st["snapshot"] = cur
        notes += sc.notes
        rd = sc.reading(prev, cur)
        hist = st.setdefault("history", [])
        if rd.pods:
            hist.append((rd, capacity.evaluate(pl, rd)))
            del hist[:-CAPACITY_KEEP]
        return list(hist)


def _templates() -> dict:
    out = []
    for name in template.builtin_names():
        t = template.load(name)
        out.append({"name": t.name, "description": t.description, "source": t.source,
                    "parameters": t.parameters, "model": t.model,
                    "calibrate": bool(t.calibration)})
    return {"templates": out}


def _parameters(by) -> Optional[Dict[str, Dict[str, str]]]:
    """Parameter values by template, as a context stores them; None when there are none."""
    if not isinstance(by, dict):
        return None
    out = {str(t): {str(k): str(v) for k, v in vs.items() if v is not None and str(v) != ""}
           for t, vs in by.items() if isinstance(vs, dict)}
    return {t: vs for t, vs in out.items() if vs} or None


def _topology(kube: Kube, namespace: str, name: str, saved: Optional[dict] = None) -> dict:
    """The model `name` in `namespace`, as the contexts dialog describes it, and the template
    that fits it. A saved context's parameter values apply to the requirements checked."""
    if not namespace or not name:
        raise ApiError(400, "Name the namespace and the model.")
    found = [m for m in discover.models(kube, namespace)[0] if m["name"] == name]
    if not found:
        raise ApiError(404, f"There is no model {name} in {namespace}.")
    return topology.read(kube, found[0], {n: config.context_parameters(saved, n)
                                          for n in template.builtin_names()} if saved else None)


def _template(name: str) -> dict:
    """One built-in template's page. Only built-in names: the page reads no file."""
    if name not in template.builtin_names():
        raise ApiError(404, f"No built-in template {name or 'given'}.")
    return pages.template_page(template.load(name))


def _metrics(body: dict) -> dict:
    """The metrics a chart's queries read, each with the indexes of the queries that read it."""
    qs = body.get("queries")
    if not isinstance(qs, list) or not all(isinstance(q, str) for q in qs):
        raise ApiError(400, "queries must be a list of strings.")
    used: Dict[str, List[int]] = {}
    for i, q in enumerate(qs):
        for name in metrics.in_query(q):
            used.setdefault(name, []).append(i)
    return {"metrics": [{**metrics.entry(name), "queries": where}
                        for name, where in used.items()]}


class Handler(BaseHTTPRequestHandler):
    state: State
    server_version = "scaling-advisor"

    def log_message(self, fmt, *args):      # quiet: errors are returned to the page
        pass

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, allow_nan=False, default=str).encode(),
                   "application/json")

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return False
        return self.headers.get("X-Scaling-Advisor") == "1"

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        files = {p.name: p for p in WEB.iterdir() if p.is_file()} if WEB.is_dir() else {}
        f = files.get(name)
        if f is None:
            self._json(404, {"error": "Not found."})
            return
        self._send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))

    def _api(self, method: str, path: str, query: dict, body: dict) -> None:
        st = self.state
        cluster = (query.get("cluster") or [None])[0]
        try:
            if method == "GET" and path == "/api/clusters":
                out = st.clusters()
            elif method == "GET" and path == "/api/models":
                ns = ((query.get("namespace") or [""])[0] or "").strip() or None
                out = st.list_models(cluster or st.kube(None).current_context(), ns)
            elif method == "GET" and path == "/api/topology":
                out = _topology(st.kube(cluster), (query.get("namespace") or [""])[0],
                                (query.get("model") or [""])[0],
                                st.saved(cluster, (query.get("use") or [None])[0] or None))
            elif method == "GET" and path == "/api/auth":
                out = st.kube(cluster).credentials()
            elif method == "GET" and path == "/api/namespaces":
                k = st.kube(cluster)
                out = {"namespaces": discover.namespaces(k), "current": k.current_namespace()}
            elif method == "GET" and path == "/api/templates":
                out = _templates()
            elif method == "GET" and path == "/api/template":
                out = _template((query.get("name") or [""])[0])
            elif method == "POST" and path == "/api/template":
                out = st.filled(body)
            elif method == "POST" and path == "/api/metrics":
                out = _metrics(body)
            elif method == "GET" and path == "/api/prom":
                out = st.prom_info(cluster or st.kube(None).current_context(),
                                   (query.get("use") or [None])[0] or None,
                                   find=(query.get("find") or [""])[0] == "1")
            elif method == "POST" and path == "/api/prom":
                out = st.set_prom(body)
            elif method == "POST" and path == "/api/timeline":
                out = st.timeline(body)
            elif method == "POST" and path == "/api/check":
                out = st.check(body)
            elif method == "POST" and path == "/api/capacity":
                out = st.capacity(body)
            elif method == "GET" and path == "/api/contexts":
                out = st.list_contexts()
            elif method == "POST" and path == "/api/contexts":
                out = st.save_context(body)
            elif method == "POST" and path == "/api/contexts/parameters":
                out = st.save_parameters(body)
            elif method == "POST" and path == "/api/contexts/remove":
                out = st.remove_context(body)
            elif method == "POST" and path == "/api/contexts/reset":
                out = st.reset()
            else:
                raise ApiError(404, "Not found.")
        except ApiError as e:
            self._json(e.status, {"error": str(e), **e.extra})
            return
        except (template.TemplateError, discover.DiscoveryError, timeline.RangeError) as e:
            self._json(400, {"error": _sentence(str(e))})
            return
        except (prom.PromError, KubectlError) as e:
            self._json(502, {"error": _sentence(f"The cluster call failed: {e}")})
            return
        except SystemExit as e:           # prom selection and kubectl lookups exit the CLI
            self._json(502, {"error": _sentence(str(e.code).removeprefix("scaling-advisor: "))})
            return
        except Exception as e:  # noqa: BLE001  (the page gets a sentence, not a dropped socket)
            self._json(500, {"error": _sentence(f"The advisor failed: "
                                                f"{type(e).__name__}: {e}")})
            return
        try:
            self._json(200, out)
        except ValueError as e:           # a NaN or infinity slipped into the response
            self._json(500, {"error": _sentence(f"The advisor built an invalid "
                                                f"response: {e}")})

    def _route(self, method: str) -> None:
        u = urllib.parse.urlparse(self.path)
        if not u.path.startswith("/api/"):
            if method != "GET":
                self._json(405, {"error": "Method not allowed."})
            else:
                self._static(u.path)
            return
        if not self._allowed():
            self._json(403, {"error": "Forbidden."})
            return
        body = {}
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self._json(415, {"error": "Send JSON."})
                return
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                self._json(400, {"error": "The request body is not a JSON object."})
                return
        self._api(method, u.path, urllib.parse.parse_qs(u.query), body)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


def _sentence(s: str) -> str:
    s = s.strip()
    s = s[:1].upper() + s[1:]
    return s if s.endswith((".", "?", "!")) else s + "."


def serve(state: State, port: int, open_browser: bool, context: Optional[str] = None) -> int:
    """`context` opens the page on a saved context."""
    handler = type("BoundHandler", (Handler,), {"state": state})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    if context:
        url += "#" + urllib.parse.urlencode({"context": context}, quote_via=urllib.parse.quote)
    print(f"scaling-advisor dashboard on {url}  (Ctrl-C stops it)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
