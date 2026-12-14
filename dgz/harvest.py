"""Deterministic harvest of what a methodology document contains.

The extractor and the coverage gate must agree on what the source holds,
otherwise the gate measures the extractor against a different document. Both
read from here.

Everything in this module is regex and string work over the parsed markdown.
No model is involved, so the counts are reproducible and a reader can check
them against the PDF by hand.

Three harvests:
    equations   `$$ ... $$ Eq. N` display blocks, bare `Eq. N` citations, the
                printed `(N)` labels Verra and most PDFs put after a formula, and
                `Equation (N)` / `Equations (2), (3) and (27)` citations
    parameters  the `Parameter ID | <code>` tables Gold Standard uses, and the
                `Data / Parameter | <symbol>` boxes Verra and others use
    conditions  clauses under scope, applicability and eligibility headings
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional

from .ingest import page_at

# `$$ math $$` immediately followed by an equation label.
DISPLAY_EQ = re.compile(
    r"\$\$(?P<body>.+?)\$\$\s*(?:<[^>]+>\s*)?Eq(?:uation)?\.?\s*(?P<num>\d{1,3}[a-z]?)\b",
    re.S | re.I,
)
# A label with no display math in front of it (marker lost the formula).
BARE_EQ = re.compile(r"Eq(?:uation)?\.?\s*(?P<num>\d{1,3}[a-z]?)\b", re.I)
# The printed label `(N)` most PDFs set at the right margin of a formula. Without
# an LLM pass marker keeps it, often with the formula itself lost: at the end of
# a line or table cell, on a line (or heading) of its own, or after the formula
# on the same line, followed by `Where:` or by leaked margin line numbers. The
# look-behind keeps journal volume(issue) pairs such as `15(12)` out.
LABEL_EQ = re.compile(r"(?<![\w.(])\((?P<num>\d{1,3}[a-z]?)\)")
# What may follow a label on its line: nothing, table or math debris, a dash,
# `Where`, or margin line numbers (3-4 digits).
LABEL_TAIL = re.compile(r"\s*(?:$|[|$\\\-–—]|Where\b|\d{3,4}(?:\s|$))", re.I)
# A formula in front of the label on the same line: a relation sign, LaTeX, or
# the private-use glyphs marker writes for a math font it cannot map
# (VM0032's equals sign comes out as U+0D4C).
MATH_MARK = re.compile(r"[=<>≤≥≈ൌ൏]|\\(?:frac|sum|times|left|mathrm)|\$")
# `Equation (13)`, `Equations (2), (3) and (27)`, `equations (17), (18), (19) and (27)`
CITED_EQ = re.compile(
    r"\bEq(?:uation)?s?\.?\s*(?P<list>\(\d{1,3}[a-z]?\)(?:\s*(?:,|and|or|&)?\s*(?:\d{3,4}\s+)?\(\d{1,3}[a-z]?\))*)",
    re.I,
)
LIST_NUM = re.compile(r"\((\d{1,3}[a-z]?)\)")

# Parameter blocks. Both standards render these as two-column tables.
PARAM_ID_ROW = re.compile(r"\|\s*Parameter\s*ID\s*\|\s*([^|\n]{1,60}?)\s*\|", re.I)
PARAM_NAME_ROW = re.compile(r"\|\s*Data\s*/\s*parameter\s*:?\s*\|\s*([^|\n]{1,300}?)\s*\|", re.I)
PARAM_UNIT_ROW = re.compile(r"\|\s*(?:Data\s+)?unit\s*:?\s*\|\s*([^|\n]{0,80}?)\s*\|", re.I)
PARAM_DESC_ROW = re.compile(r"\|\s*Description\s*:?\s*\|\s*([^|\n]{0,300}?)\s*\|", re.I)
PARAM_SOURCE_ROW = re.compile(r"\|\s*Source\s+of\s+data\s*:?\s*\|\s*([^|\n]{0,200}?)\s*\|", re.I)

APPLICABILITY_HEADINGS = ("applicability", "scope", "eligib", "entry into force", "exclusion")
MONITORED_HEADINGS = ("data and parameters monitored", "parameters monitored")
NOT_MONITORED_HEADINGS = ("data and parameters not monitored",)

STOPWORDS = {
    "the", "a", "an", "of", "and", "or", "to", "in", "for", "is", "are", "be", "shall",
    "must", "may", "with", "that", "this", "these", "those", "as", "by", "on", "at",
    "from", "it", "its", "which", "where", "when", "such", "any", "all", "not", "no",
    "if", "than", "then", "there", "their", "have", "has", "been", "will", "can", "shall",
}


# marker's page separator, e.g. `{8}------------------------------------------`
PAGE_SEPARATOR = re.compile(r"\{\d+\}-{4,}")


def _clean(text: str) -> str:
    text = PAGE_SEPARATOR.sub(" ", text)
    text = re.sub(r"<br\s*/?>", " ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _truncate(text: str, limit: int) -> str:
    """Cut on a word boundary so a clause never ends mid-word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:.") + "…"


def tokens(text: str) -> set:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if w not in STOPWORDS and len(w) > 2}


def similarity(a: str, b: str) -> float:
    """Token overlap, normalised by the smaller side.

    Deterministic and explainable: a reader can recompute it. Used to decide
    whether a paraphrased registry entry corresponds to a source clause.
    """
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


# --------------------------------------------------------------------------
# equations
# --------------------------------------------------------------------------


def harvest_equations(markdown: str, doc: str, offsets) -> List[Dict[str, Any]]:
    """Every equation label in the document, with its LaTeX where it survived.

    The methodology numbers its own equations; the numbering is not guaranteed
    contiguous and this function does not repair it. A number the document
    prints is a number the digitization has to account for.
    """
    found: Dict[str, Dict[str, Any]] = {}

    for m in DISPLAY_EQ.finditer(markdown):
        num = m.group("num").strip()
        body = _clean(m.group("body"))
        rec = found.setdefault(
            num,
            {
                "number": num,
                "latex": "",
                "has_math": False,
                "mentions": 0,
                "offset": m.start(),
                "page": page_at(offsets, m.start()),
                "doc": doc,
                "snippet": "",
            },
        )
        rec["mentions"] += 1
        if not rec["has_math"]:
            rec["latex"] = body[:600]
            rec["has_math"] = True
            rec["offset"] = m.start()
            rec["page"] = page_at(offsets, m.start())
            rec["snippet"] = _clean(markdown[m.start() : m.end() + 160])[:300]

    def mention(num: str, pos: int, end: int) -> None:
        rec = found.get(num)
        if rec is None:
            rec = found[num] = {
                "number": num,
                "latex": "",
                "has_math": False,
                "mentions": 0,
                "offset": pos,
                "page": page_at(offsets, pos),
                "doc": doc,
                "snippet": _clean(markdown[max(0, pos - 140) : end + 160])[:300],
            }
        rec["mentions"] += 1

    for m in BARE_EQ.finditer(markdown):
        mention(m.group("num").strip(), m.start(), m.end())

    cited = set()
    for m in CITED_EQ.finditer(markdown):
        for n in LIST_NUM.finditer(m.group("list")):
            pos = m.start("list") + n.start()
            cited.add(pos)
            mention(n.group(1), pos, pos + len(n.group(0)))

    for m in LABEL_EQ.finditer(markdown):
        if m.start() in cited:
            continue
        line_start = markdown.rfind("\n", 0, m.start()) + 1
        line_end = markdown.find("\n", m.end())
        head = markdown[line_start : m.start()]
        tail = markdown[m.end() : len(markdown) if line_end < 0 else line_end]
        if LABEL_TAIL.match(tail) or MATH_MARK.search(head):
            mention(m.group("num"), m.start(), m.end())

    return sorted(found.values(), key=lambda r: (int(re.sub(r"\D", "", r["number"]) or 0), r["number"]))


def numbering_holes(equations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Equation numbers missing between the lowest and highest label the parse found.

    A methodology numbers its equations 1..N, so a number missing in between is
    almost always a label the parser lost (marker without an LLM pass drops some,
    usually with the formula), not an equation the document skipped. Each hole
    carries its neighbours and their pages, so whoever fills it - the agent
    reading rendered pages, or a person - knows exactly where to look.
    """
    plain = sorted((int(e["number"]), e) for e in equations if str(e.get("number", "")).isdigit())
    holes: List[Dict[str, Any]] = []
    for (a, ea), (b, eb) in zip(plain, plain[1:]):
        for n in range(a + 1, b):
            holes.append({"number": str(n), "after": str(a), "after_page": ea.get("page"),
                          "before": str(b), "before_page": eb.get("page"), "doc": ea.get("doc")})
    return holes


# --------------------------------------------------------------------------
# parameters
# --------------------------------------------------------------------------


def harvest_parameters(markdown: str, doc: str, offsets) -> List[Dict[str, Any]]:
    """The methodology's own parameter blocks.

    Gold Standard numbers them: anchored on `Parameter ID`, then the following
    rows of the same table are read for name, unit, description and source.
    Verra (and CLEAR) boxes have no ID row and open with `Data / Parameter |
    <symbol>`; the symbol is then both code and name. A `Data / Parameter` row
    inside a Gold Standard table belongs to that table and is not read twice.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    claimed: List[tuple] = []  # spans of the tables anchored on Parameter ID

    for m in PARAM_ID_ROW.finditer(markdown):
        code = _clean(m.group(1))
        if not code or code.lower() in ("parameter id", ""):
            continue
        # Window forward to the end of this table block.
        window = markdown[m.end() : m.end() + 4000]
        stop = window.find("\n\n#")
        if stop > 0:
            window = window[:stop]
        claimed.append((m.start(), m.end() + len(window)))

        name_m = PARAM_NAME_ROW.search(window)
        unit_m = PARAM_UNIT_ROW.search(window)
        desc_m = PARAM_DESC_ROW.search(window)
        src_m = PARAM_SOURCE_ROW.search(window)

        name = _clean(name_m.group(1)) if name_m else ""
        if not name:
            continue
        key = re.sub(r"[^a-z0-9]+", "", code.lower())
        if key in seen:
            continue
        seen.add(key)

        out.append(
            {
                "code": code,
                "name": name[:240],
                "unit": _clean(unit_m.group(1))[:60] if unit_m else "",
                "description": _clean(desc_m.group(1))[:300] if desc_m else "",
                "source": _clean(src_m.group(1))[:200] if src_m else "",
                "monitored": _monitored_context(markdown, m.start()),
                "page": page_at(offsets, m.start()),
                "offset": m.start(),
                "doc": doc,
                "snippet": _clean(markdown[m.start() : m.start() + 260])[:300],
            }
        )

    for m in PARAM_NAME_ROW.finditer(markdown):
        if any(start <= m.start() < end for start, end in claimed):
            continue
        # NFKC turns the mathematical italic letters some PDFs print symbols in
        # (𝐵𝐸𝑦) into plain ones (BEy); without it the key below is empty.
        symbol = unicodedata.normalize("NFKC", _clean(m.group(1)))
        if not symbol or symbol.lower().startswith("data"):
            continue
        # The rest of this box: the table's following rows, up to the next box.
        rows = []
        for line in markdown[m.end() :].splitlines()[1:]:
            if not line.strip().startswith("|") or PARAM_NAME_ROW.search(line):
                break
            rows.append(line)
        window = "\n".join(rows)
        key = re.sub(r"[^a-z0-9]+", "", symbol.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        unit_m = PARAM_UNIT_ROW.search(window)
        desc_m = PARAM_DESC_ROW.search(window)
        src_m = PARAM_SOURCE_ROW.search(window)
        out.append(
            {
                "code": symbol[:60],
                "name": symbol[:240],
                "unit": _clean(unit_m.group(1))[:60] if unit_m else "",
                "description": _clean(desc_m.group(1))[:300] if desc_m else "",
                "source": _clean(src_m.group(1))[:200] if src_m else "",
                "monitored": _monitored_context(markdown, m.start()),
                "page": page_at(offsets, m.start()),
                "offset": m.start(),
                "doc": doc,
                "snippet": _clean(markdown[m.start() : m.start() + 260])[:300],
            }
        )
    return out


def _monitored_context(markdown: str, pos: int) -> Optional[bool]:
    """Whether this parameter sits under a monitored or not-monitored heading."""
    head = markdown[:pos]
    last_mon = max(
        (head.lower().rfind(h) for h in MONITORED_HEADINGS),
        default=-1,
    )
    last_not = max(
        (head.lower().rfind(h) for h in NOT_MONITORED_HEADINGS),
        default=-1,
    )
    if last_mon < 0 and last_not < 0:
        return None
    return last_mon > last_not


# --------------------------------------------------------------------------
# applicability
# --------------------------------------------------------------------------


def harvest_conditions(
    markdown: str, doc: str, offsets, sections: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Clauses under any scope, applicability or eligibility heading.

    A section's span runs to the next heading whose numeric prefix is not a
    descendant of it, which survives marker giving inconsistent heading levels.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    ordered = sorted(sections, key=lambda s: s.get("offset", 0))

    for i, sec in enumerate(ordered):
        title = (sec.get("title") or "").lower()
        if not any(h in title for h in APPLICABILITY_HEADINGS):
            continue
        if "table of" in title:
            continue
        prefix = _numeric_prefix(sec.get("title") or "")
        start = sec["offset"]
        end = len(markdown)
        for nxt in ordered[i + 1 :]:
            nxt_prefix = _numeric_prefix(nxt.get("title") or "")
            if prefix and nxt_prefix and nxt_prefix.startswith(prefix + "."):
                continue  # descendant, stay inside
            end = nxt["offset"]
            break
        body = markdown[start:end]
        if len(body) > 40000:
            body = body[:40000]

        for clause in _split_clauses(body):
            text = _clean(clause)
            if len(text) < 30 or len(text) > 600:
                continue
            if text.lower().startswith(("table ", "figure ", "annex ")):
                continue
            # A line ending in a colon introduces a list whose items are
            # harvested in their own right; counting the lead-in as well would
            # double-count the same requirement.
            if text.rstrip().endswith(":"):
                continue
            # A clause has to say something. Rows that are mostly punctuation
            # are layout debris from the parser rather than requirements.
            letters = sum(1 for c in text if c.isalpha())
            if letters < 20 or letters / len(text) < 0.5:
                continue
            key = re.sub(r"[^a-z0-9]+", "", text.lower())[:110]
            if not key or key in seen:
                continue
            seen.add(key)
            pos = start + clause_offset(body, clause)
            out.append(
                {
                    "text": _truncate(text, 400),
                    "section": sec.get("title", ""),
                    "page": page_at(offsets, pos),
                    "offset": pos,
                    "doc": doc,
                    "snippet": _truncate(text, 300),
                }
            )
    return out


def _numeric_prefix(title: str) -> str:
    m = re.match(r"\s*(\d+(?:\.\d+)*)", _clean(title))
    return m.group(1) if m else ""


BULLET = re.compile(r"^\s*(?:[-*•]|\(?[a-z]\)|\(?\d{1,2}[.)])\s+", re.M)


def _split_clauses(body: str) -> List[str]:
    """Bullets first; sentences from prose paragraphs when there are none."""
    chunks: List[str] = []
    lines = body.splitlines()
    buf: List[str] = []
    for line in lines:
        if line.strip().startswith("|"):
            continue  # table rows are handled by the parameter harvest
        if BULLET.match(line):
            if buf:
                chunks.append(" ".join(buf))
            buf = [BULLET.sub("", line).strip()]
        elif line.strip() == "":
            if buf:
                chunks.append(" ".join(buf))
                buf = []
        elif buf:
            buf.append(line.strip())
        else:
            buf = [line.strip()]
    if buf:
        chunks.append(" ".join(buf))

    out: List[str] = []
    for c in chunks:
        c = c.strip()
        if not c or c.startswith("#"):
            continue
        if len(c) > 600:
            out.extend(s.strip() for s in re.split(r"(?<=[.;])\s+(?=[A-Z])", c) if len(s.strip()) > 30)
        else:
            out.append(c)
    return out


def clause_offset(body: str, clause: str) -> int:
    probe = clause.strip()[:60]
    idx = body.find(probe)
    return idx if idx >= 0 else 0
