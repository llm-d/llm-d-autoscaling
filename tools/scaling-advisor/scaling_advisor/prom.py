"""Find a Prometheus-compatible query endpoint on the cluster and query it.

Two ways in:
  service  the API server's service proxy (`kubectl get --raw .../services/NAME:PORT/proxy/...`),
           so the query rides kubectl's own credentials; needs `services/proxy` in that namespace.
           A query that carries headers (a Mimir tenant) goes through `kubectl proxy` instead,
           which `get --raw` cannot do.
  url      a plain HTTP(S) URL (an OpenShift Route, an ingress, a port-forward, --prom), with the
           kubeconfig user's bearer token when the endpoint is behind an auth proxy.

Grafana Mimir serves the Prometheus API under a prefix (/prometheus by default) and, with
multi-tenancy on (its default), answers only a query whose X-Scope-OrgID header names the
tenant.

Adapted from llm-d-autoscaling-research tools/cv.
"""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from typing import Dict, List, Optional, Tuple

from . import config
from .kube import Kube, KubectlError

# Namespaces tried one by one when the user cannot list cluster-wide.
FALLBACK_NAMESPACES = [
    "monitoring", "prometheus", "observability", "kube-prometheus", "prometheus-system",
    "llm-d-monitoring", "openshift-monitoring", "openshift-user-workload-monitoring", "mimir",
]
NAME_RE = re.compile(r"prometheus|thanos-quer|thanos-query|vmselect|victoria-metrics|"
                     r"mimir-query-frontend|mimir-gateway|mimir-nginx", re.I)
SKIP_RE = re.compile(r"exporter|alertmanager|operator|kube-state|pushgateway|adapter|node-|"
                     r"blackbox|grafana|-config-reloader|webhook|thanos-sidecar|-rules|discovery|"
                     r"mimir-.*-headless", re.I)
MIMIR_RE = re.compile(r"mimir", re.I)
MIMIR_PREFIX = "/prometheus"
TENANT_HEADER = "X-Scope-OrgID"
QUERY_PORT_NAMES = ["web", "http-web", "http", "query", "http-query", "prometheus", "https",
                    "http-metrics"]
QUERY_PORT_NUMBERS = [9090, 9091, 10902, 8481, 9009, 80, 443, 8080]
PROBE = "count(llm_d_epp_request_total)"
RETRIES = 2


@dataclass
class Endpoint:
    kind: str                      # "service" | "url"
    source: str                    # how it was found, for display
    namespace: str = ""
    name: str = ""
    port: str = ""
    scheme: str = "http"
    url: str = ""
    token: bool = False            # send the kubeconfig bearer token
    insecure: bool = False         # skip TLS verification (url kind)
    params: Dict[str, str] = field(default_factory=dict)  # added to every query
    path: str = ""                 # API prefix on the service (Mimir's /prometheus)
    headers: Dict[str, str] = field(default_factory=dict)  # sent with every query

    @property
    def key(self) -> Tuple:
        return (self.kind, self.namespace, self.name, str(self.port), self.url, self.path,
                tuple(sorted(self.headers.items())))

    @property
    def tenant(self) -> str:
        return self.headers.get(TENANT_HEADER, "")

    @property
    def mimir(self) -> bool:
        """Whether it is a Grafana Mimir: read under its prefix, or for a tenant."""
        return self.path == MIMIR_PREFIX or bool(self.tenant)

    def describe(self) -> str:
        if self.kind == "service":
            pfx = "https:" if self.scheme == "https" else ""
            where = f"svc/{self.namespace}/{pfx}{self.name}:{self.port}{self.path}"
        else:
            where = self.url.rstrip("/") + self.path
        return where + (f" (tenant {self.tenant})" if self.tenant else "")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Endpoint":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


def with_tenant(ep: Endpoint, tenant: Optional[str]) -> Endpoint:
    """A copy of `ep` that names a Mimir (or Cortex) tenant; `ep` itself when none is given."""
    tenant = (tenant or "").strip()
    if not tenant:
        return ep
    return replace(ep, headers={**ep.headers, TENANT_HEADER: tenant})


def set_tenant(ep: Endpoint, tenant: Optional[str]) -> Endpoint:
    """A copy of `ep` that names `tenant`, or no tenant when it is empty."""
    headers = {k: v for k, v in ep.headers.items() if k != TENANT_HEADER}
    return with_tenant(replace(ep, headers=headers), tenant)


API_RE = re.compile(r"/api/v1(/.*)?$")


def base_url(url: str) -> str:
    """The base of a query URL as a user may paste it: without a query string, and without
    the API path the advisor adds itself (`.../api/v1/query?query=up` gives `...`)."""
    u = urllib.parse.urlsplit(url.strip())
    path = API_RE.sub("", u.path.rstrip("/")).rstrip("/")
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, "", ""))


def mimir_url(url: str) -> Tuple[str, str]:
    """A Mimir URL split into its base and the prefix it serves the Prometheus API under:
    `https://m.example.com/prometheus`, `https://m.example.com/prometheus/api/v1/query` and
    `https://m.example.com` all give (`https://m.example.com`, `/prometheus`)."""
    url = base_url(url)
    if url.endswith(MIMIR_PREFIX):
        url = url[:-len(MIMIR_PREFIX)]
    return url, MIMIR_PREFIX


class PromError(RuntimeError):
    pass


class Prom:
    def __init__(self, kube: Kube, ep: Endpoint, timeout: float = 120):
        self.kube = kube
        self.ep = ep
        self.timeout = timeout
        self._token: Optional[str] = None

    def _token_value(self) -> Optional[str]:
        if os.environ.get("SCALING_ADVISOR_PROM_TOKEN"):
            return os.environ["SCALING_ADVISOR_PROM_TOKEN"]
        if self._token is None:
            self._token = self.kube.bearer_token() or ""
        return self._token or None

    def _fetch(self, url: str, token: bool) -> str:
        req = urllib.request.Request(url, headers=dict(self.ep.headers))
        if token:
            tok = self._token_value()
            if tok:
                req.add_header("Authorization", f"Bearer {tok}")
        ctx = None
        if self.ep.insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        # Ingress routers do not all behave alike (one OpenShift router pod served a certificate
        # the others did not), so retry connection failures and 502/503 a couple of times.
        # Every attempt verifies TLS as configured.
        for attempt in range(RETRIES + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout, context=ctx) as r:
                    return r.read().decode()
            except urllib.error.HTTPError as e:
                if e.code not in (502, 503) or attempt == RETRIES:
                    raise
            except (urllib.error.URLError, OSError) as e:
                timed_out = isinstance(getattr(e, "reason", e), socket.timeout)
                if attempt == RETRIES or timed_out:
                    raise PromError(str(getattr(e, "reason", e))) from None
            time.sleep(0.5 * (attempt + 1))
        raise AssertionError("unreachable")

    @staticmethod
    def _http_error(e: urllib.error.HTTPError) -> PromError:
        detail = e.read().decode(errors="replace")[:300]
        return PromError(f"HTTP {e.code}: {detail}")

    def _get(self, api: str, params: Dict[str, str]) -> dict:
        qs = urllib.parse.urlencode({**self.ep.params, **params})
        if self.ep.kind == "service":
            pfx = "https:" if self.ep.scheme == "https" else ""
            path = (f"/api/v1/namespaces/{self.ep.namespace}/services/"
                    f"{pfx}{self.ep.name}:{self.ep.port}/proxy{self.ep.path}/api/v1/{api}?{qs}")
            try:
                if self.ep.headers:
                    body = self._fetch(self.kube.proxy_url() + path, False)
                else:
                    body = self.kube.get_raw(path, timeout=self.timeout)
            except KubectlError as e:
                raise PromError(e.stderr or str(e)) from None
            except urllib.error.HTTPError as e:
                raise self._http_error(e) from None
        else:
            url = self.ep.url.rstrip("/") + f"{self.ep.path}/api/v1/{api}?{qs}"
            try:
                body = self._fetch(url, self.ep.token)
            except urllib.error.HTTPError as e:
                # Behind an auth proxy (OpenShift kube-rbac-proxy, oauth-proxy): retry once with
                # the kubeconfig token, and keep sending it if that works.
                if e.code in (401, 403) and not self.ep.token and self._token_value():
                    try:
                        body = self._fetch(url, True)
                    except urllib.error.HTTPError as e2:
                        raise self._http_error(e2) from None
                    self.ep.token = True
                else:
                    raise self._http_error(e) from None
        try:
            res = json.loads(body)
        except ValueError:
            raise PromError(f"not a Prometheus API response: {body[:200]!r}") from None
        if res.get("status") != "success":
            raise PromError(f"{res.get('errorType', 'error')}: {res.get('error', body[:200])}")
        return res["data"]

    def query(self, expr: str, at: Optional[float] = None) -> List[dict]:
        p = {"query": expr}
        if at is not None:
            p["time"] = f"{at:.3f}"
        return self._get("query", p)["result"]

    def query_range(self, expr: str, start: float, end: float, step: float) -> List[dict]:
        return self._get("query_range", {"query": expr, "start": f"{start:.3f}",
                                         "end": f"{end:.3f}", "step": f"{step:g}"})["result"]

    def scalar(self, expr: str, at: Optional[float] = None) -> Optional[float]:
        r = self.query(expr, at)
        if not r:
            return None
        v = float(r[0]["value"][1])
        return None if v != v else v  # NaN -> None


# ---------------------------------------------------------------- discovery

def _pick_port(ports: List[dict]) -> Optional[dict]:
    by_name = {p.get("name", ""): p for p in ports}
    for n in QUERY_PORT_NAMES:
        if n in by_name:
            return by_name[n]
    by_num = {p.get("port"): p for p in ports}
    for n in QUERY_PORT_NUMBERS:
        if n in by_num:
            return by_num[n]
    return ports[0] if len(ports) == 1 else None


def _list(kube: Kube, resource: str, namespaces: List[str], notes: List[str]) -> List[dict]:
    """List a resource cluster-wide, or namespace by namespace if that is forbidden."""
    try:
        return kube.json(["get", resource, "-A"], timeout=30).get("items", [])
    except KubectlError as e:
        if e.not_found:
            return []
        if not e.forbidden:
            notes.append(f"{resource}: {e.stderr.splitlines()[-1] if e.stderr else e}")
            return []
    items = []
    for ns in namespaces:
        try:
            items += kube.json(["get", resource, "-n", ns], timeout=30).get("items", [])
        except KubectlError as e:
            if e.not_found and "resource type" in e.stderr:
                return items
    if not items:
        notes.append(f"{resource}: cannot list cluster-wide; none readable in {', '.join(namespaces)}")
    return items


def _service_endpoint(svc: dict, source: str) -> Optional[Endpoint]:
    md = svc.get("metadata", {})
    port = _pick_port(svc.get("spec", {}).get("ports", []) or [])
    if not port:
        return None
    pname = port.get("name") or str(port.get("port"))
    https = pname in ("https",) or port.get("port") in (443, 9091) or \
        (port.get("appProtocol") or "").lower() == "https"
    name = md.get("name", "")
    mimir = bool(MIMIR_RE.search(name))
    return Endpoint(kind="service", source="Mimir Service" if mimir else source,
                    namespace=md.get("namespace", ""), name=name, port=pname,
                    scheme="https" if https else "http", path=MIMIR_PREFIX if mimir else "")


def _openshift_apps_domain(kube: Kube) -> Optional[str]:
    try:
        server = kube.run(["config", "view", "--minify", "-o",
                           "jsonpath={.clusters[0].cluster.server}"]).strip()
    except KubectlError:
        return None
    host = urllib.parse.urlparse(server).hostname or ""
    return "apps." + host[len("api."):] if host.startswith("api.") else None


def _is_openshift(kube: Kube) -> bool:
    try:
        return bool(kube.run(["api-resources", "--api-group=route.openshift.io", "-o", "name"],
                             timeout=30).strip())
    except KubectlError:
        return False


def discover(kube: Kube, tenant: Optional[str] = None) -> Tuple[List[Endpoint], List[str]]:
    """Every candidate query endpoint, and notes on what could not be searched. `tenant`
    names the tenant of each Mimir endpoint found."""
    notes: List[str] = []
    namespaces = list(dict.fromkeys([kube.current_namespace()] + FALLBACK_NAMESPACES))
    found: Dict[Tuple, Endpoint] = {}

    def add(ep: Optional[Endpoint]):
        if ep and ep.path == MIMIR_PREFIX:
            ep = with_tenant(ep, tenant)
        if ep and ep.key not in found:
            found[ep.key] = ep

    # Prometheus Operator: each Prometheus CR gets the prometheus-operated governing service.
    for cr in _list(kube, "prometheuses.monitoring.coreos.com", namespaces, notes):
        md = cr.get("metadata", {})
        add(Endpoint(kind="service", source=f"Prometheus CR {md.get('name')}",
                     namespace=md.get("namespace", ""), name="prometheus-operated", port="web"))

    for svc in _list(kube, "services", namespaces, notes):
        md = svc.get("metadata", {})
        labels = " ".join(f"{k}={v}" for k, v in (md.get("labels") or {}).items())
        name = md.get("name", "")
        if not (NAME_RE.search(name) or NAME_RE.search(labels)) or SKIP_RE.search(name):
            continue
        if md.get("name") == "prometheus-operated" and any(
                e.namespace == md.get("namespace") and e.name == "prometheus-operated"
                for e in found.values()):
            continue
        add(_service_endpoint(svc, "Service"))

    openshift = _is_openshift(kube)
    if openshift:
        routes = _list(kube, "routes.route.openshift.io", namespaces, notes)
        for rt in routes:
            md, spec = rt.get("metadata", {}), rt.get("spec", {})
            if not NAME_RE.search(md.get("name", "")) or SKIP_RE.search(md.get("name", "")):
                continue
            scheme = "https" if spec.get("tls") else "http"
            mimir = bool(MIMIR_RE.search(md.get("name", "")))
            add(Endpoint(kind="url", source=f"Route {md.get('namespace')}/{md.get('name')}",
                         url=f"{scheme}://{spec.get('host')}", token=True,
                         path=MIMIR_PREFIX if mimir else ""))
        # Cluster monitoring's querier, behind kube-rbac-proxy; most users cannot read its Route.
        domain = _openshift_apps_domain(kube)
        if domain and not any("thanos-querier" in e.url for e in found.values()):
            add(Endpoint(kind="url", source="OpenShift thanos-querier (guessed Route)",
                         url=f"https://thanos-querier-openshift-monitoring.{domain}", token=True))
    return list(found.values()), notes


def probe(prom: Prom) -> Tuple[bool, str]:
    try:
        n = prom.scalar(PROBE)
    except PromError as e:
        msg = str(e).splitlines()[0]
        if "CERTIFICATE_VERIFY_FAILED" in msg:
            return False, "TLS certificate not trusted (self-signed?); retry with --insecure"
        if not prom.ep.tenant and ("no org id" in msg.lower() or (
                prom.ep.path == MIMIR_PREFIX and "unauthorized" in msg.lower())):
            return False, ("Mimir needs a tenant (no X-Scope-OrgID header): name it, "
                           "with --prom-tenant on the command line")
        if msg.startswith(("HTTP 401", "HTTP 403")):
            hint = "" if prom.ep.token else "; try --token"
            return False, msg[:100] + hint
        return False, msg[:100]
    if n is None:
        return True, "reachable, no llm-d router series"
    return True, f"reachable, {int(n)} llm_d_epp_request_total series"


# ---------------------------------------------------------------- selection

def _ask(prompt: str, n: int) -> int:
    while True:
        sys.stderr.write(prompt)
        sys.stderr.flush()
        ans = sys.stdin.readline()
        if not ans:
            raise SystemExit("scaling-advisor: no selection made")
        ans = ans.strip()
        if ans.isdigit() and 1 <= int(ans) <= n:
            return int(ans) - 1


def print_candidates(kube: Kube, eps: List[Endpoint], probe_them: bool = True,
                     out=sys.stderr) -> None:
    for i, ep in enumerate(eps, 1):
        status = ""
        if probe_them:
            ok, msg = probe(Prom(kube, ep, timeout=15))
            status = ("  ok: " if ok else "  unreachable: ") + msg
        out.write(f"  [{i}] {ep.describe():<70} ({ep.source}){status}\n")


def select(kube: Kube, interactive: Optional[bool] = None,
           tenant: Optional[str] = None) -> Endpoint:
    """Discover, ask the user to pick when there is more than one, save the choice."""
    ctx = kube.current_context()
    eps, notes = discover(kube, tenant)
    for n in notes:
        sys.stderr.write(f"scaling-advisor: note: {n}\n")
    if not eps:
        raise SystemExit("scaling-advisor: no Prometheus endpoint found. Pass --prom URL (for example a "
                         "`kubectl port-forward` to it) or run `scaling-advisor prom set URL`.")
    if len(eps) == 1:
        ep = eps[0]
    else:
        if interactive is None:
            interactive = sys.stdin.isatty()
        sys.stderr.write(f"scaling-advisor: {len(eps)} Prometheus endpoints found for kube context {ctx}:\n")
        print_candidates(kube, eps)
        if not interactive:
            raise SystemExit("scaling-advisor: more than one candidate; pick one with `scaling-advisor prom select N` "
                             "or pass --prom URL")
        ep = eps[_ask(f"Select [1-{len(eps)}]: ", len(eps))]
    p = config.set_prometheus(ctx, ep.to_dict())
    sys.stderr.write(f"scaling-advisor: using {ep.describe()} for kube context {ctx} (saved in {p})\n")
    return ep


def resolve(kube: Kube, url: Optional[str] = None, token: bool = False,
            insecure: bool = False, saved: Optional[dict] = None,
            tenant: Optional[str] = None) -> Prom:
    """--prom's URL, else `saved` (a saved context's endpoint), else the kube context's
    choice. `tenant` (--prom-tenant) replaces the tenant the endpoint names."""
    if url:
        return Prom(kube, with_tenant(Endpoint(kind="url", source="--prom", url=base_url(url),
                                               token=token, insecure=insecure), tenant))
    saved = saved or config.get_prometheus(kube.current_context())
    ep = Endpoint.from_dict(saved) if saved else select(kube, tenant=tenant)
    return Prom(kube, with_tenant(ep, tenant))
