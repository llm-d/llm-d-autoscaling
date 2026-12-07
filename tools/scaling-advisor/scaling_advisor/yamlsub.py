"""The block-YAML subset the templates use: mappings, sequences, quoted and plain scalars,
`|` block scalars and `#` comments. Flow collections other than {} and [] are not read.

Adapted from .claude/skills/blis-evaluation/scripts/so_to_policy.py, with comment stripping.
"""
from __future__ import annotations

import re


def _strip_comment(v: str) -> str:
    quote = ""
    for i, c in enumerate(v):
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or v[i - 1] in " \t"):
            return v[:i].rstrip()
    return v


def _scalar(v: str):
    v = _strip_comment(v).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?(\d+\.\d*|\d*\.\d+)(e-?\d+)?", v):
        return float(v)
    return {"true": True, "false": False, "null": None, "~": None, "{}": {}, "[]": []}.get(v, v)


def load(text: str):
    lines = [ln.rstrip() for ln in text.splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]

    def indent(ln):
        return len(ln) - len(ln.lstrip(" "))

    def block_scalar(i, ind):
        out = []
        while i < len(lines) and indent(lines[i]) > ind:
            out.append(lines[i])
            i += 1
        cut = min((indent(x) for x in out), default=0)
        return "\n".join(x[cut:] for x in out) + "\n", i

    def node(i, ind):
        if lines[i].lstrip().startswith("- "):
            return seq(i, indent(lines[i]))
        return mapping(i, ind)

    def mapping(i, ind):
        out = {}
        while i < len(lines):
            ln = lines[i]
            if indent(ln) != ind or ln.lstrip().startswith("- "):
                break
            key, _, rest = ln.strip().partition(":")
            key = key.strip().strip("\"'")
            rest = _strip_comment(rest).strip()
            i += 1
            if rest in ("|", "|-", ">", ">-"):
                out[key], i = block_scalar(i, ind)
            elif rest:
                out[key] = _scalar(rest)
            elif i < len(lines) and (indent(lines[i]) > ind or
                                     (indent(lines[i]) == ind and lines[i].lstrip().startswith("- "))):
                out[key], i = node(i, indent(lines[i]))
            else:
                out[key] = None
        return out, i

    def seq(i, ind):
        out = []
        while i < len(lines) and indent(lines[i]) == ind and lines[i].lstrip().startswith("- "):
            item = lines[i].lstrip()[2:]
            inner = ind + 2
            if re.match(r"^[\w.\-\"']+:(\s|$)", item):
                lines[i] = " " * inner + item   # the item's first key, at its mapping's indent
                val, i = mapping(i, inner)
            else:
                val, i = _scalar(item), i + 1
            out.append(val)
        return out, i

    doc, _ = mapping(0, 0) if lines else ({}, 0)
    return doc
