"""The stack's incoming and outgoing prompt-token rates, whatever the template.

Incoming is the prompt tokens per second that reach the stack; outgoing is the prompt
tokens per second its model servers finish. Their difference is the rate at which work
piles up. Both are read from the stack, not from the template's triggers, and which
metrics give the incoming rate depends on the EPP:

  Flow Control off  the EPP dispatches a request when it arrives, and its prefix cache
                    producer records the request's prompt tokens then
                    (llm_d_epp_prefix_prompt_tokens, at PreRequest), so their rate is the
                    arrival rate.
  Flow Control on   the EPP records them when it dispatches, which may be long after the
                    request arrived. Requests then arrive at the rate Flow Control
                    finalizes them (llm_d_epp_flow_control_requests_total: dispatched,
                    rejected or evicted) plus the rate its queue grows
                    (llm_d_epp_flow_control_queue_size), in requests, times the mean prompt
                    length of the requests it dispatched.

The EPP is the one that sees each request once: the prefill EPP behind a Coordinator with
an EPP per role (prefill.epp.selector), else the stack's EPP. Its prompt tokens are those
of the prefill profile in P/D (endpoint_role="prefill"), else of the decode one. Outgoing
reads vllm:prompt_tokens_total on the prefill pods in P/D, else on the decode ones.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Set

from .collect import range_rows
from .prom import Prom, PromError

WINDOW = "1m"       # both rates, so they compare over the same window
PLEN_WINDOW = "5m"  # the mean prompt length, which moves slowly


def _present(prom: Prom, expr: str, at: float) -> List[dict]:
    try:
        return prom.query(expr, at)
    except PromError:
        return []


def plan(prom: Prom, values: Dict[str, str], roles: List[str], at: float, span: float,
         flow_control: Optional[bool], producers: Set[str], config_source: str) -> dict:
    """The two rates' queries and how each is computed. `flow_control` and `producers` come
    from the EPP's configuration; None and an empty set when it cannot be read, and then
    Prometheus decides from the series it holds over the range."""
    pd = "prefill" in roles
    role = "prefill" if pd else "decode"
    epp = values.get(f"{role}.epp.selector") or values.get("epp.selector", "")
    pods = values.get(f"{role}.selector", "")
    lookback = f"{max(60, int(math.ceil(span / 60)) * 60)}s"
    notes = []

    if flow_control is None:
        found = _present(prom, f"count(last_over_time(llm_d_epp_flow_control_queue_size"
                               f"{{{epp}}}[{lookback}]))", at)
        flow_control = bool(found)
        fc_how = ("The EPP's configuration cannot be read, so Flow Control is taken to be "
                  + ("on: the EPP has Flow Control series in this range."
                     if flow_control else "off: the EPP has no Flow Control series in this "
                                          "range."))
    else:
        fc_how = (f"Flow Control is {'on' if flow_control else 'off'}, from the EPP's "
                  f"configuration ({config_source}).")

    rows = _present(prom, f"count by (plugin_name) (last_over_time("
                          f"llm_d_epp_prefix_prompt_tokens_count{{{epp},endpoint_role="
                          f'"{role}"}}[{lookback}]))', at)
    seen = sorted({r.get("metric", {}).get("plugin_name", "") for r in rows} - {""})
    named = sorted(set(seen) & producers) or seen or sorted(producers)
    producer = named[0] if named else ""
    if len(named) > 1:
        notes.append(f"Several prefix cache producers record prompt tokens ({', '.join(named)}); "
                     f"the rates read {producer}.")

    out = {"flowControl": flow_control, "role": role, "notes": notes,
           "incoming": None, "outgoing": None}
    out["outgoing"] = {
        "name": "outgoing", "says": "outgoing rate", "unit": "tokens/s",
        "query": f"sum(rate(vllm:prompt_tokens_total{{{pods}}}[{WINDOW}]))",
        "text": (f"The prompt tokens per second the {role} pods finish, cached or not, over "
                 f"{WINDOW}: vLLM counts a request's prompt once its prefill is done.")}
    if not producer:
        out["incoming"] = {
            "name": "incoming", "says": "incoming rate", "unit": "tokens/s", "query": "",
            "text": ("The EPP records no prompt tokens: it runs no prefix cache producer "
                     "(approx- or precise-prefix-cache-producer), whose "
                     "llm_d_epp_prefix_prompt_tokens is the only prompt count taken before "
                     "a request is served. " + fc_how)}
        return out
    sel = f'{epp},plugin_name="{producer}",endpoint_role="{role}"'
    dispatched = f"sum(rate(llm_d_epp_prefix_prompt_tokens_sum{{{sel}}}[{WINDOW}]))"
    if not flow_control:
        out["incoming"] = {
            "name": "incoming", "says": "incoming rate", "unit": "tokens/s",
            "query": dispatched,
            "text": (f"{fc_how} The EPP dispatches each request when it arrives, so the "
                     f"prompt tokens its {producer} records per second, over {WINDOW}, are "
                     f"the arrival rate. They count each prompt whole, cached or not.")}
        return out
    plen = (f"(sum(rate(llm_d_epp_prefix_prompt_tokens_sum{{{sel}}}[{PLEN_WINDOW}])) / "
            f"sum(rate(llm_d_epp_prefix_prompt_tokens_count{{{sel}}}[{PLEN_WINDOW}])))")
    arrivals = (f"(sum(rate(llm_d_epp_flow_control_requests_total{{{epp}}}[{WINDOW}])) + "
                f"(sum(deriv(llm_d_epp_flow_control_queue_size{{{epp}}}[{WINDOW}])) "
                f"or vector(0)))")
    out["incoming"] = {
        "name": "incoming", "says": "incoming rate", "unit": "tokens/s",
        "query": f"{arrivals} * {plen}",
        "text": (f"{fc_how} The EPP counts prompt tokens only when it dispatches a request, "
                 f"so their rate stops growing while Flow Control holds requests. Requests "
                 f"arrive at the rate Flow Control finalizes them (dispatched, rejected or "
                 f"evicted, over {WINDOW}) plus the rate its queue grows (the slope of the "
                 f"queue size over {WINDOW}). That, times the mean prompt length of the "
                 f"requests it dispatched over {PLEN_WINDOW} ({producer}), gives prompt "
                 f"tokens per second. It counts each prompt whole, cached or not.")}
    return out


def series(prom: Prom, rate: dict, times: List[float], step: int) -> List[Optional[float]]:
    """The rate at each time; None where Prometheus has no value."""
    if not rate or not rate.get("query"):
        return [None] * len(times)
    try:
        rows = range_rows(prom, rate["query"], times, step)
    except PromError:
        return [None] * len(times)
    by_t: Dict[int, float] = {}
    for r in rows[:1]:
        for t, v in r.get("values", []):
            x = float(v)
            if math.isfinite(x):
                by_t[int(round(float(t)))] = max(0.0, x)
    return [by_t.get(int(round(t))) for t in times]
