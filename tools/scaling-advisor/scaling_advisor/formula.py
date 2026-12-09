"""KEDA scalingModifiers formulas.

KEDA evaluates `advanced.scalingModifiers.formula` with expr-lang, trigger names as variables.
This module parses the arithmetic subset llm-d formulas use: numbers, names, + - * / **,
comparisons, && || !, `and` `or` `not`, `cond ? a : b`, and the functions max, min, abs,
ceil, floor and round. Division by zero gives +Inf, as it does in expr-lang. `%` is refused,
as expr-lang refuses it on the float variables KEDA declares. expr-lang also wants booleans
around && || ! and in a condition; this module takes any number there (0 is false).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Tuple, Union

TOKEN = re.compile(r"\s*(?:(\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?|([A-Za-z_][\w]*)|"
                   r"(\*\*|&&|\|\||==|!=|<=|>=|[-+*/^<>!?:(),]))")

FUNCTIONS = {
    "max": lambda *a: max(a),
    "min": lambda *a: min(a),
    "abs": abs,
    "ceil": math.ceil,
    "floor": math.floor,
    "round": lambda x: math.copysign(math.floor(abs(x) + 0.5), x),
}


class FormulaError(ValueError):
    pass


@dataclass
class Num:
    value: float


@dataclass
class Name:
    name: str


@dataclass
class Unary:
    op: str
    arg: "Node"


@dataclass
class Binary:
    op: str
    left: "Node"
    right: "Node"


@dataclass
class Cond:
    test: "Node"
    then: "Node"
    other: "Node"


@dataclass
class Call:
    fn: str
    args: List["Node"]


Node = Union[Num, Name, Unary, Binary, Cond, Call]

# Binary operators, lowest precedence first.
LEVELS = [("||", "or"), ("&&", "and"), ("==", "!=", "<", ">", "<=", ">="), ("+", "-"),
          ("*", "/")]


def _tokens(text: str) -> List[str]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise FormulaError(f"unexpected character at {pos}: {text[pos:pos + 10]!r}")
        out.append(m.group(0).strip())
        pos = m.end()
    return out


class _Parser:
    def __init__(self, text: str):
        self.toks = _tokens(text)
        self.i = 0

    def peek(self) -> str:
        return self.toks[self.i] if self.i < len(self.toks) else ""

    def take(self, want: str = "") -> str:
        t = self.peek()
        if want and t != want:
            raise FormulaError(f"expected {want!r}, found {t or 'end of formula'!r}")
        self.i += 1
        return t

    def parse(self) -> Node:
        n = self.cond()
        if self.peek():
            raise FormulaError(f"unexpected {self.peek()!r}")
        return n

    def cond(self) -> Node:
        n = self.binary(0)
        if self.peek() == "?":
            self.take()
            a = self.cond()
            self.take(":")
            return Cond(n, a, self.cond())
        return n

    def binary(self, level: int) -> Node:
        if level == len(LEVELS):
            return self.unary()
        n = self.binary(level + 1)
        while self.peek() in LEVELS[level]:
            op = {"or": "||", "and": "&&"}.get(self.take(), self.toks[self.i - 1])
            n = Binary(op, n, self.binary(level + 1))
        return n

    def unary(self) -> Node:
        # `**` binds tighter than a sign, as in expr-lang: -a ** 2 is -(a ** 2).
        if self.peek() in ("-", "+", "!", "not"):
            op = {"not": "!"}.get(self.take(), self.toks[self.i - 1])
            return Unary(op, self.unary())
        return self.power()

    def power(self) -> Node:
        n = self.atom()
        if self.peek() in ("**", "^"):
            self.take()
            return Binary("**", n, self.unary())
        return n

    def atom(self) -> Node:
        t = self.take()
        if not t:
            raise FormulaError("formula ends early")
        if t == "(":
            n = self.cond()
            self.take(")")
            return n
        if t[0].isdigit() or t[0] == ".":
            return Num(float(t))
        if re.match(r"[A-Za-z_]", t):
            if self.peek() == "(":
                if t not in FUNCTIONS:
                    raise FormulaError(f"unknown function {t}()")
                self.take()
                args = [self.cond()]
                while self.peek() == ",":
                    self.take()
                    args.append(self.cond())
                self.take(")")
                return Call(t, args)
            return Name(t)
        raise FormulaError(f"unexpected {t!r}")


def parse(text: str) -> Node:
    return _Parser(text).parse()


def names(n: Node) -> List[str]:
    if isinstance(n, Name):
        return [n.name]
    if isinstance(n, Unary):
        return names(n.arg)
    if isinstance(n, Binary):
        return names(n.left) + names(n.right)
    if isinstance(n, Cond):
        return names(n.test) + names(n.then) + names(n.other)
    if isinstance(n, Call):
        return [x for a in n.args for x in names(a)]
    return []


def _div(a: float, b: float) -> float:
    if b == 0:
        return math.nan if a == 0 else math.copysign(math.inf, a)
    return a / b


def evaluate(n: Node, env: Dict[str, float]) -> float:
    if isinstance(n, Num):
        return n.value
    if isinstance(n, Name):
        if n.name not in env:
            raise FormulaError(f"unknown variable {n.name}")
        return float(env[n.name])
    if isinstance(n, Unary):
        v = evaluate(n.arg, env)
        return -v if n.op == "-" else (float(not v) if n.op == "!" else v)
    if isinstance(n, Cond):
        return evaluate(n.then if evaluate(n.test, env) else n.other, env)
    if isinstance(n, Call):
        return float(FUNCTIONS[n.fn](*[evaluate(a, env) for a in n.args]))
    a, b = evaluate(n.left, env), evaluate(n.right, env)
    op = n.op
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        return _div(a, b)
    if op == "**":
        return a ** b
    if op == "&&":
        return float(bool(a) and bool(b))
    if op == "||":
        return float(bool(a) or bool(b))
    return float({"==": a == b, "!=": a != b, "<": a < b, ">": a > b,
                  "<=": a <= b, ">=": a >= b}[op])


def terms(n: Node) -> List[Node]:
    """The arguments of the formula's outer max(), each carried through any outer scaling
    (`max(a, b) / k` gives `a / k` and `b / k`), so each can be evaluated on its own and the
    largest names what sized the pool. A formula without an outer max() is a single term."""
    if isinstance(n, Call) and n.fn == "max":
        return [t for a in n.args for t in terms(a)]
    if isinstance(n, Binary) and n.op in ("/", "*") and not _has_max(n.right):
        inner = terms(n.left)
        if len(inner) > 1:
            return [Binary(n.op, t, n.right) for t in inner]
    if isinstance(n, Binary) and n.op == "*" and not _has_max(n.left):
        inner = terms(n.right)
        if len(inner) > 1:
            return [Binary(n.op, n.left, t) for t in inner]
    return [n]


def _has_max(n: Node) -> bool:
    if isinstance(n, Call):
        return n.fn == "max" or any(_has_max(a) for a in n.args)
    if isinstance(n, Binary):
        return _has_max(n.left) or _has_max(n.right)
    if isinstance(n, Unary):
        return _has_max(n.arg)
    if isinstance(n, Cond):
        return _has_max(n.test) or _has_max(n.then) or _has_max(n.other)
    return False


def compile_formula(text: str) -> Tuple[Node, List[Node]]:
    n = parse(text)
    return n, terms(n)
