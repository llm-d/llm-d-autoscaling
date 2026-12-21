"""The model's incoming and outgoing prompt-token rates, whatever the template.

Incoming is the prompt tokens per second that reach the model; outgoing is the prompt
tokens per second its model servers finish. Their difference is the rate at which work
piles up. Both are read from the model, not from the template's triggers.

Outgoing reads vllm:prompt_tokens_total on the prefill pods in P/D, else on the decode
ones. Incoming is the requests arriving per second times the mean prompt length vLLM
counts on those same pods (vllm:request_prompt_tokens, over PLEN_WINDOW), so both are in
vLLM's tokens. The EPP's prefix cache producers count the tokens of its token producer,
whose default `estimate` backend packs about 4 bytes into a token without a tokenizer (the
EPP creates it when no token-producer is declared); that count can differ from vLLM's by a
factor that depends on the text. Which metrics give the arrivals depends on the EPP:

  Flow Control off  the EPP dispatches a request when it arrives, and its prefix cache
                    producer counts the request then (llm_d_epp_prefix_prompt_tokens, at
                    PreRequest), so the rate of its count is the arrival rate.
  Flow Control on   the EPP counts requests when it dispatches them, which may be long
                    after they arrived. Requests then arrive at the rate Flow Control
                    finalizes them (llm_d_epp_flow_control_requests_total: dispatched,
                    rejected or evicted) plus the rate its queue grows
                    (llm_d_epp_flow_control_queue_size). The growth is the queue's change
                    over the window, delta(): with two or three samples a minute, deriv()'s
                    least-squares slope strays further from it.

The EPPs are those that see each request once: the prefill EPPs behind a Coordinator with
an EPP per role (prefill.epp.selector), else every EPP in front of the model. Their
requests are those of the prefill profile in P/D (endpoint_role="prefill"), else of the
decode one.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Set

from .collect import range_rows
from .prom import Prom, PromError

WINDOW = "1m"       # both rates, so they compare over the same window
WINDOW_SECONDS = 60
PLEN_WINDOW = "5m"  # the mean prompt length, which moves slowly


def arrivals(epp: str) -> str:
    """The requests per second arriving at an EPP with Flow Control on: those it finalized
    over WINDOW plus its queue's growth over WINDOW. The EPP's own request counts are taken
    at dispatch, so they drop while Flow Control holds requests."""
    return (f"(sum(rate(llm_d_epp_flow_control_requests_total{{{epp}}}[{WINDOW}])) + "
            f"(sum(delta(llm_d_epp_flow_control_queue_size{{{epp}}}[{WINDOW}])) / "
            f"{WINDOW_SECONDS} or vector(0)))")


def _present(prom: Prom, expr: str, at: float) -> List[dict]:
    try:
        return prom.query(expr, at)
    except PromError:
        return []


def plan(prom: Prom, values: Dict[str, str], roles: List[str], at: float, span: float,
         flow_control: Optional[bool], producers: Set[str], config_source: str,
         epp_calls: int = 1, coordinator: str = "") -> dict:
    """The two rates' queries and how each is computed. `flow_control` and `producers` come
    from the EPP's configuration; None and an empty set when it cannot be read, and then
    Prometheus decides from the series it holds over the range. `epp_calls` is how many
    requests one client request can make to the EPP read, through Coordinator
    `coordinator`: one per phase when one EPP places every role."""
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
    if len(named) > 1 and not flow_control:   # with Flow Control on, no producer is read
        notes.append(f"Several prefix cache producers record prompt tokens ({', '.join(named)}); "
                     f"the rates read {producer}.")

    out = {"flowControl": flow_control, "role": role, "notes": notes,
           "incoming": None, "outgoing": None}
    out["outgoing"] = {
        "name": "outgoing", "says": "outgoing rate", "unit": "tokens/s",
        "query": f"sum(rate(vllm:prompt_tokens_total{{{pods}}}[{WINDOW}]))",
        "text": (f"The prompt tokens per second the {role} pods finish, cached or not, over "
                 f"{WINDOW}: vLLM counts a request's prompt once its prefill is done.")}
    if flow_control and epp_calls > 1:
        # Flow Control counts and holds every phase call in one queue, which does not say
        # which calls a request makes for this role; dispatched calls alone under-read.
        out["incoming"] = {
            "name": "incoming", "says": "incoming rate", "unit": "tokens/s", "query": "",
            "text": (f"{fc_how} Coordinator {coordinator} sends each request through this "
                     f"EPP up to {epp_calls} times, once per phase, and Flow Control counts and "
                     f"holds those calls in one queue that does not say which are for {role}. "
                     f"So the requests arriving for {role} cannot be counted: those dispatched "
                     f"to it are a lower bound while Flow Control holds requests. Behind one "
                     f"EPP per role, the {role} EPP sees each request once.")}
        return out
    if not producer:
        out["incoming"] = {
            "name": "incoming", "says": "incoming rate", "unit": "tokens/s", "query": "",
            "text": ("The EPP records no prompt tokens: it runs no prefix cache producer "
                     "(approx- or precise-prefix-cache-producer), whose "
                     "llm_d_epp_prefix_prompt_tokens is the only prompt count taken before "
                     "a request is served. " + fc_how)}
        return out
    plen = (f"(sum(rate(vllm:request_prompt_tokens_sum{{{pods}}}[{PLEN_WINDOW}])) / "
            f"sum(rate(vllm:request_prompt_tokens_count{{{pods}}}[{PLEN_WINDOW}])))")
    in_tokens = (f"times the mean prompt length vLLM counts on the {role} pods over "
                 f"{PLEN_WINDOW}, so that incoming and outgoing are in the same tokens. It "
                 f"counts each prompt whole, cached or not.")
    if not flow_control:
        sel = f'{epp},plugin_name="{producer}",endpoint_role="{role}"'
        out["incoming"] = {
            "name": "incoming", "says": "incoming rate", "unit": "tokens/s",
            "query": f"sum(rate(llm_d_epp_prefix_prompt_tokens_count{{{sel}}}[{WINDOW}])) * {plen}",
            "text": (f"{fc_how} The EPP dispatches each request when it arrives, so the "
                     f"requests its {producer} counts per second, over {WINDOW}, are the "
                     f"arrival rate. That, {in_tokens}")}
        return out
    out["incoming"] = {
        "name": "incoming", "says": "incoming rate", "unit": "tokens/s",
        "query": f"{arrivals(epp)} * {plen}",
        "text": (f"{fc_how} The EPP counts requests only when it dispatches them, so that "
                 f"count stops growing while Flow Control holds requests. Requests arrive at "
                 f"the rate Flow Control finalizes them (dispatched, rejected or evicted, over "
                 f"{WINDOW}) plus the rate its queue grows (the queue size's change over "
                 f"{WINDOW}). That, {in_tokens}")}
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
