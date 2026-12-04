"""Translate a Guardian math-block formula body from LaTeX into JavaScript.

Guardian compiles these with `@cortex-js/compute-engine` inside policy-service.
That package is not a dgz dependency and pulling it in would make an offline
linter depend on a browser maths stack, so this module handles the subset the
compute engine is actually asked for by a policy: arithmetic, fractions, min/max,
an indexed sum, and calls to other formulas in the same block.

The subset is deliberately small and the translator refuses anything outside it.
A formula it cannot translate is reported, not guessed at — a parity harness that
silently substitutes its own arithmetic for the registry's would manufacture
agreement, which is the one failure mode this whole stage exists to catch.
"""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Tuple

# Emitted JavaScript needs braces, and the translator treats a leftover LaTeX
# brace as an unsupported construct. Emit with sentinels and restore at the end,
# so the two kinds of brace never have to be told apart by position.
_LB, _RB = "\x01", "\x02"


class LatexUnsupported(Exception):
    """The body uses a construct this translator does not implement."""


def _match(src: str, open_at: int, opener: str, closer: str) -> int:
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == opener:
            depth += 1
        elif src[i] == closer:
            depth -= 1
            if depth == 0:
                return i
    raise LatexUnsupported("unbalanced %s%s" % (opener, closer))


_SUM = re.compile(r"\\sum_\{\s*([A-Za-z]\w*)\s*=\s*([^}]+)\}\^")
_RESIDUAL = re.compile(r"\\[a-zA-Z]+")


def _sums(src: str) -> str:
    """`\\sum_{n=1}^{UPPER} BODY` -> an accumulating loop over the rest of the term.

    One sum per expression is all the subset allows, because an unbraced summand
    runs to the end of the expression — which is also how the compute engine
    reads it. A second sum can only appear inside the body, and the recursive
    `_to_js` call below picks it up there.
    """
    m = _SUM.search(src)
    if not m:
        return src
    var, lower = m.group(1), m.group(2)
    rest = src[m.end():]
    if not rest.startswith("{"):
        raise LatexUnsupported("sum upper bound must be braced")
    close = _match(rest, 0, "{", "}")
    upper, body = rest[1:close], rest[close + 1:]
    loop = (
        "(function(){L}var __s=0;for(var {v}=({lo});{v}<=({hi});{v}++){L}"
        "__s+=({b});{R}return __s;{R})()"
    ).format(L=_LB, R=_RB, v=var, lo=_to_js(lower), hi=_to_js(upper), b=_to_js(body))
    return src[: m.start()] + loop


def _fracs(src: str) -> str:
    while True:
        i = src.find("\\frac")
        if i < 0:
            return src
        j = src.index("{", i)
        j_end = _match(src, j, "{", "}")
        k = src.index("{", j_end)
        k_end = _match(src, k, "{", "}")
        src = (
            src[:i]
            + "((%s)/(%s))" % (_to_js(src[j + 1: j_end]), _to_js(src[k + 1: k_end]))
            + src[k_end + 1:]
        )


def _to_js(src: str) -> str:
    src = src.strip()
    if not src:
        return "0"

    # Grouping first: \left( \right) carry no meaning beyond precedence.
    for a, b in (("\\left(", "("), ("\\right)", ")"),
                 ("\\left[", "("), ("\\right]", ")"),
                 ("\\left\\{", "("), ("\\right\\}", ")")):
        src = src.replace(a, b)

    # A named symbol (an argument), or a call to another formula / built-in.
    src = re.sub(r"\\operatorname\s*\{\s*([A-Za-z]\w*)\s*\}", r"\1", src)
    src = re.sub(r"\\(?:mathrm|text|mathit)\s*\{\s*([A-Za-z]\w*)\s*\}", r"\1", src)

    src = src.replace("\\times", "*").replace("\\cdot", "*").replace("\\div", "/")
    src = re.sub(r"\\(min|max)\b", lambda m: "Math." + m.group(1), src)
    for noise in ("\\,", "\\;", "\\:", "\\!", "\\ "):
        src = src.replace(noise, " ")

    # These two emit JavaScript, so they run once the LaTeX around them is gone.
    src = _fracs(src)
    src = _sums(src)

    residual = _RESIDUAL.search(src)
    if residual:
        raise LatexUnsupported("unsupported construct %r" % residual.group(0))
    if "{" in src or "}" in src:
        raise LatexUnsupported("unsupported grouping")
    return src.replace(_LB, "{").replace(_RB, "}")


# Built-ins the compute engine provides that a formula body may call.
JS_PRELUDE = """
function Length(x){ return (x && x.length) ? x.length : 0; }
function At(x, n){ var v = x ? x[n-1] : undefined; return v === undefined ? 0 : Number(v); }
function size(x){ return Length(x); }
function Round(x){ return Math.round(x); }
function Abs(x){ return Math.abs(x); }
"""


def compile_formula(params: List[str], body: str) -> str:
    """JS source for one formula: `function (a, b) { return <expr>; }`."""
    return "function(%s){ return (%s); }" % (", ".join(params), _to_js(body))


def compile_formulas(formulas: List[dict]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Compile every FUNCTION-type formula in a math block.

    Returns (compiled, failures). A formula with no params is a VARIABLE in
    Guardian's model — not callable from `EQ()` — and is skipped, not failed.
    """
    compiled: Dict[str, str] = {}
    failures: Dict[str, str] = {}
    for f in formulas or []:
        name = f.get("name")
        params = f.get("params") or []
        if not name or not params:
            continue
        try:
            compiled[name] = compile_formula(params, f.get("body") or "")
        except (LatexUnsupported, ValueError, IndexError) as exc:
            failures[name] = str(exc)
    return compiled, failures


def load_block_formulas(math_json_path: str) -> Optional[dict]:
    """Read a `<block>.math.json` written alongside the block source, if present."""
    if not os.path.exists(math_json_path):
        return None
    with open(math_json_path, encoding="utf-8") as fh:
        return json.load(fh)
