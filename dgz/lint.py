"""Policy linter.

Runs standalone against any exported Guardian policy bundle, whoever digitised
it. Each rule corresponds to a defect class first found by hand in a policy
under review. Written down, finding it becomes a command anyone can run.

Usage
    dgz lint <bundle> [<bundle> ...]

A bundle is a `.policy` file or its unzipped directory: policy.json plus
schemas/. The rule catalogue (titles, severities and documentation) is
rules.yaml, next to this file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import date, timedelta
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .contracts import LintFinding, LintReport, LintRule, now_iso, write_json

CATALOGUE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.yaml")


def load_catalogue(path: str = CATALOGUE_PATH) -> Dict[str, Any]:
    """The rule catalogue: every rule's title, severity and documentation.

    The prose lives in rules.yaml so that `dgz rules` and docs/lint-rules.md are
    generated from the same source the linter reports from.
    """
    import yaml

    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _flat(text: Any) -> str:
    return " ".join(str(text or "").split())


RULES: List[LintRule] = [
    LintRule(id=r["id"], title=r["title"], severity=r["severity"], rationale=_flat(r.get("why")))
    for r in load_catalogue()["rules"]
]

RULE_BY_ID = {r.id: r for r in RULES}

# Constants worth watching across a package. Name -> regex capturing the value.
WATCHED_CONSTANTS: Tuple[Tuple[str, str], ...] = (
    ("GWP_CH4", r"\bGWP[_\s]*CH4\b\s*[=:]\s*([0-9]+(?:\.[0-9]+)?)"),
    ("GWP_N2O", r"\bGWP[_\s]*N2O\b\s*[=:]\s*([0-9]+(?:\.[0-9]+)?)"),
    ("CARBON_TO_CO2", r"\b(?:44\s*/\s*12|3\.66[0-9]*|3\.67)\b"),
    ("BUFFER_PCT", r"\bbuffer(?:_?p(?:ct|ercent(?:age)?))?\b\s*[=:]\s*([0-9]*\.?[0-9]+)"),
    ("UNCERTAINTY_PCT", r"\buncertainty(?:_?p(?:ct|ercent(?:age)?))?\b\s*[=:]\s*([0-9]*\.?[0-9]+)"),
    ("DAF", r"\bDAF\b\s*[=:]\s*([0-9]*\.?[0-9]+)"),
    ("LEAKAGE_DEFAULT", r"\bleakage[_\s]*(?:default|factor)\b\s*[=:]\s*([0-9]*\.?[0-9]+)"),
)

NUMERIC_TYPES = ("number", "integer")


# --------------------------------------------------------------------------
# bundle loading
# --------------------------------------------------------------------------


_EXTRACTED: Dict[str, str] = {}


def _extract_policy(archive: str) -> str:
    """Unzip a `.policy` archive once per process and return the directory.

    Guardian exports a policy as a zip of policy.json, schemas/ and tools/. The
    rules read a directory, so an archive is unpacked into a temporary one that
    is removed when the process exits.
    """
    import atexit
    import shutil
    import tempfile
    import zipfile

    if archive in _EXTRACTED:
        return _EXTRACTED[archive]
    tmp = tempfile.mkdtemp(prefix="dgz-policy-")
    atexit.register(shutil.rmtree, tmp, True)
    root = os.path.realpath(tmp)
    with zipfile.ZipFile(archive) as z:
        for member in z.namelist():
            # refuse entries that would land outside the temporary directory
            target = os.path.realpath(os.path.join(tmp, member))
            if target != root and not target.startswith(root + os.sep):
                raise SystemExit(f"dgz: {archive}: unsafe path in archive: {member}")
        z.extractall(tmp)
    _EXTRACTED[archive] = tmp
    return tmp


def is_policy_archive(path: str) -> bool:
    import zipfile

    return os.path.isfile(path) and zipfile.is_zipfile(path)


class Bundle:
    """An exported policy: an unzipped directory or a `.policy` archive."""

    def __init__(self, path: str, name: str = ""):
        source = os.path.abspath(path)
        self.source = source
        if is_policy_archive(source):
            self.path = _extract_policy(source)
            default_name = os.path.splitext(os.path.basename(source))[0]
        else:
            self.path = source
            default_name = os.path.basename(source)
        self.name = name or default_name
        self.policy: Dict[str, Any] = {}
        self.schemas: Dict[str, Dict[str, Any]] = {}  # iri -> parsed document
        self.schema_meta: Dict[str, Dict[str, Any]] = {}
        self.blocks: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        pj = os.path.join(self.path, "policy.json")
        if os.path.exists(pj):
            with open(pj, encoding="utf-8") as fh:
                self.policy = json.load(fh)
        sd = os.path.join(self.path, "schemas")
        if os.path.isdir(sd):
            for fn in sorted(os.listdir(sd)):
                if not fn.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(sd, fn), encoding="utf-8") as fh:
                        raw = json.load(fh)
                except (json.JSONDecodeError, OSError):
                    continue
                doc = raw.get("document")
                if isinstance(doc, str):
                    try:
                        doc = json.loads(doc)
                    except json.JSONDecodeError:
                        doc = {}
                iri = raw.get("iri") or raw.get("$id") or fn
                self.schemas[iri] = doc or {}
                self.schema_meta[iri] = {
                    "name": raw.get("name") or "",
                    "file": fn,
                    "entity": raw.get("entity") or "",
                    "version": raw.get("version") or "",
                }
        self.blocks = list(_walk_blocks(self.policy))

    def title(self) -> str:
        return self.policy.get("name") or self.name


def _walk_blocks(node: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(node, dict):
        if "blockType" in node:
            yield node
        for v in node.values():
            yield from _walk_blocks(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_blocks(v)


def _fields(doc: Dict[str, Any]) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """Yield (name, definition) for properties and every $defs sub-schema."""
    for name, definition in (doc.get("properties") or {}).items():
        if isinstance(definition, dict):
            yield name, definition
    for _, sub in (doc.get("$defs") or {}).items():
        if isinstance(sub, dict):
            for name, definition in (sub.get("properties") or {}).items():
                if isinstance(definition, dict):
                    yield name, definition


def _comment(definition: Dict[str, Any]) -> Dict[str, Any]:
    raw = definition.get("$comment")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return {}


def _leaf_type(definition: Dict[str, Any]) -> str:
    t = definition.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "")
    if not t:
        items = definition.get("items")
        if isinstance(items, dict):
            return _leaf_type(items)
    return t or ""


def _has_unit(definition: Dict[str, Any], comment: Dict[str, Any]) -> bool:
    for key in ("unit", "unitSystem", "units"):
        if definition.get(key) or comment.get(key):
            return True
    # Guardian's Postfix field type stores the unit in the customType payload.
    if comment.get("customType") in ("postfix", "prefix") and comment.get("textPostfix"):
        return True
    return False


# --------------------------------------------------------------------------
# rules
# --------------------------------------------------------------------------


def rule_u001(b: Bundle) -> List[LintFinding]:
    out: List[LintFinding] = []
    total_numeric = 0
    with_unit = 0
    offenders: List[Tuple[str, str, str]] = []
    for iri, doc in b.schemas.items():
        meta = b.schema_meta.get(iri, {})
        for name, definition in _fields(doc):
            if _leaf_type(definition) not in NUMERIC_TYPES:
                continue
            total_numeric += 1
            c = _comment(definition)
            if _has_unit(definition, c):
                with_unit += 1
            else:
                offenders.append((meta.get("name") or iri, name, definition.get("title") or ""))
    if total_numeric and not with_unit:
        out.append(
            LintFinding(
                rule="U001",
                severity="high",
                target=b.name,
                location=f"{len(b.schemas)} schema files",
                message=(
                    f"{total_numeric:,} numeric fields across {len(b.schemas)} schemas, "
                    f"none carrying a unit."
                ),
                evidence="; ".join(f"{s}.{f}" for s, f, _ in offenders[:6]),
                data={"numeric_fields": total_numeric, "with_unit": 0, "schemas": len(b.schemas)},
            )
        )
    elif offenders:
        out.append(
            LintFinding(
                rule="U001",
                severity="high",
                target=b.name,
                location=f"{len(b.schemas)} schema files",
                message=(
                    f"{len(offenders):,} of {total_numeric:,} numeric fields carry no unit "
                    f"({with_unit:,} do)."
                ),
                evidence="; ".join(f"{s}.{f}" for s, f, _ in offenders[:6]),
                data={"numeric_fields": total_numeric, "with_unit": with_unit},
            )
        )
    return out


def rule_c001(b: Bundle) -> List[LintFinding]:
    out: List[LintFinding] = []
    sightings: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    for blk in b.blocks:
        expr = blk.get("expression")
        if not isinstance(expr, str) or not expr:
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        for const_name, pattern in WATCHED_CONSTANTS:
            for m in re.finditer(pattern, expr, re.I):
                val = m.group(1) if m.groups() else m.group(0)
                try:
                    norm = f"{float(val):g}"
                except ValueError:
                    norm = val.strip()
                if norm not in sightings[const_name][tag]:
                    sightings[const_name][tag].append(norm)
    for const_name, by_tag in sightings.items():
        values = sorted({v for vals in by_tag.values() for v in vals})
        if len(values) > 1:
            where = "; ".join(f"{t}={','.join(v)}" for t, v in list(by_tag.items())[:6])
            out.append(
                LintFinding(
                    rule="C001",
                    severity="critical",
                    target=b.name,
                    location=", ".join(sorted(by_tag)[:5]),
                    message=f"{const_name} resolves to {len(values)} different values: {', '.join(values)}.",
                    evidence=where,
                    data={"constant": const_name, "values": values},
                )
            )
    return out


def rule_f001_f002_f003_l001(b: Bundle) -> List[LintFinding]:
    out: List[LintFinding] = []
    formula_blocks: List[Tuple[str, Dict[str, Any]]] = []
    procedural_chars = 0
    procedural_blocks = 0

    for blk in b.blocks:
        bt = blk.get("blockType")
        tag = blk.get("tag") or blk.get("id") or "?"
        expr = blk.get("expression")
        if bt == "mathBlock":
            payload = expr
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except json.JSONDecodeError:
                    payload = {}
            if isinstance(payload, dict):
                formula_blocks.append((tag, payload))
        elif bt == "customLogicBlock" and isinstance(expr, str):
            procedural_chars += len(expr)
            procedural_blocks += 1

    # F001: formulas but no outputs
    total_formulas = 0
    total_outputs = 0
    empty_output_blocks: List[str] = []
    for tag, payload in formula_blocks:
        f = payload.get("formulas") or []
        o = payload.get("outputs") or []
        total_formulas += len(f)
        total_outputs += len(o)
        if f and not o:
            empty_output_blocks.append(f"{tag} ({len(f)} formulas)")
    if empty_output_blocks:
        out.append(
            LintFinding(
                rule="F001",
                severity="critical",
                target=b.name,
                location=", ".join(t.split(" ")[0] for t in empty_output_blocks),
                message=(
                    f"{total_formulas} declarative formulas across "
                    f"{len(empty_output_blocks)} block(s) produce {total_outputs} outputs."
                ),
                evidence="; ".join(empty_output_blocks),
                data={"formulas": total_formulas, "outputs": total_outputs},
            )
        )

    # L001: procedural mass vs declarative surface
    if procedural_chars and total_formulas >= 0:
        declarative_chars = sum(len(json.dumps(p)) for _, p in formula_blocks)
        if procedural_chars > max(declarative_chars * 3, 20000):
            out.append(
                LintFinding(
                    rule="L001",
                    severity="high",
                    target=b.name,
                    location=f"{procedural_blocks} customLogicBlock(s)",
                    message=(
                        f"{procedural_chars:,} characters of JavaScript against "
                        f"{total_formulas} reviewable formulas."
                    ),
                    evidence=f"declarative payload {declarative_chars:,} chars",
                    data={
                        "procedural_chars": procedural_chars,
                        "declarative_chars": declarative_chars,
                        "formulas": total_formulas,
                    },
                )
            )

    # F002: duplicated formula definitions
    digest: Dict[str, List[str]] = defaultdict(list)
    for tag, payload in formula_blocks:
        for f in payload.get("formulas") or []:
            body = (f or {}).get("body") or ""
            if not body:
                continue
            digest[hashlib.sha1(body.encode()).hexdigest()].append(f"{tag}:{(f or {}).get('name','?')}")
    dupes = {k: v for k, v in digest.items() if len(v) > 1}
    if dupes:
        biggest = sorted(dupes.items(), key=lambda kv: -len(kv[1]))[:4]
        out.append(
            LintFinding(
                rule="F002",
                severity="high",
                target=b.name,
                location=", ".join(sorted({v.split(":")[0] for vs in dupes.values() for v in vs})[:5]),
                message=f"{len(dupes)} formula bodies appear in more than one place.",
                evidence="; ".join(f"{len(v)}x {v[0]}" for _, v in biggest),
                data={"duplicate_bodies": len(dupes)},
            )
        )

    # F003: same formula name, different body
    by_name: Dict[str, set] = defaultdict(set)
    where: Dict[str, List[str]] = defaultdict(list)
    for tag, payload in formula_blocks:
        for f in payload.get("formulas") or []:
            name = (f or {}).get("name")
            body = (f or {}).get("body")
            if name and body:
                by_name[name].add(body)
                where[name].append(tag)
    divergent = {n: bodies for n, bodies in by_name.items() if len(bodies) > 1}
    for name, bodies in list(divergent.items())[:8]:
        blist = sorted(bodies)
        out.append(
            LintFinding(
                rule="F003",
                severity="critical",
                target=b.name,
                location=", ".join(sorted(set(where[name]))),
                message=f"Formula '{name}' ships {len(bodies)} different bodies.",
                evidence=f"A: {blist[0][:120]} || B: {blist[1][:120]}",
                data={"formula": name, "variants": len(bodies)},
            )
        )
    return out


NONFINITE_GUARD = re.compile(r"isFinite|Number\.isFinite|isNaN|Number\.isNaN|safeDiv", re.I)


def strip_js_noise(src: str) -> str:
    """Blank out comments, string literals and regex literals in JavaScript source.

    Counting `/` on raw source cannot tell a division from a `//` comment, a path
    inside a string, or a regex literal. Counted on raw source, every E001 the rule
    raised on the bundles it was calibrated on was one of those three, so the
    arithmetic it exists to find was never measured, and the best-commented block
    scored worst. Noise is
    replaced by spaces rather than removed, so line and column numbers still line
    up with the original source.
    """
    out = list(src)
    i, n = 0, len(src)
    prev = ""  # last significant character, to tell division from a regex literal

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j == -1 else j
            blank(i, j)
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            blank(i, j)
            i = j
            continue
        if c in "'\"`":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == c:
                    j += 1
                    break
                j += 1
            blank(i, j)
            i, prev = j, "x"
            continue
        if c == "/" and prev not in (")", "]", "x"):
            # A `/` here cannot be division: nothing precedes it that could end a
            # value, so it opens a regex literal.
            j, in_class = i + 1, False
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    j += 1
                    break
                elif src[j] == "\n":
                    break
                j += 1
            blank(i, j)
            i, prev = j, "x"
            continue
        if not c.isspace():
            prev = "x" if (c.isalnum() or c == "_") else c
        i += 1
    return "".join(out)


def count_divisions(src: str) -> int:
    """Division operators in JavaScript source, comments and literals excluded."""
    return len(re.findall(r"/(?![/*=])", strip_js_noise(src)))


def rule_e001(b: Bundle) -> List[LintFinding]:
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "customLogicBlock":
            continue
        expr = blk.get("expression")
        if not isinstance(expr, str) or len(expr) < 400:
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        divides = count_divisions(expr)
        if divides >= 3 and not NONFINITE_GUARD.search(expr):
            out.append(
                LintFinding(
                    rule="E001",
                    severity="critical",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} performs {divides} divisions and never tests a result for "
                        f"finiteness before done()."
                    ),
                    evidence=f"{len(expr):,} chars, no isFinite/isNaN guard",
                    data={"divisions": divides, "chars": len(expr)},
                )
            )
    return out


def _accepted_paths(
    schemas: Dict[str, Dict[str, Any]], iri: str, prefix: str = "", seen: Optional[set] = None
) -> set:
    seen = seen or set()
    if iri in seen:
        return set()
    seen.add(iri)
    acc: set = set()
    doc = schemas.get(iri) or {}
    defs = doc.get("$defs") or {}
    local = {**schemas, **{k: v for k, v in defs.items() if isinstance(v, dict)}}
    for name, definition in (doc.get("properties") or {}).items():
        if not isinstance(definition, dict):
            continue
        here = f"{prefix}.{name}" if prefix else name
        acc.add(here)
        ref = definition.get("$ref") or (definition.get("oneOf") or [{}])[0].get("$ref")
        items = definition.get("items") or {}
        item_ref = items.get("$ref") or (items.get("oneOf") or [{}])[0].get("$ref") if isinstance(items, dict) else None
        if ref and (ref in local or ref in schemas):
            acc |= _accepted_paths({**schemas, **local}, ref, here, seen)
        if item_ref and (item_ref in local or item_ref in schemas):
            acc |= _accepted_paths({**schemas, **local}, item_ref, f"{here}[]", seen)
    return acc


WRITE_PATTERN = re.compile(r"\b(?:cs|credentialSubject|subject|result|out)\s*\.\s*([A-Za-z_][\w.]*)\s*=", re.M)


def rule_s001(b: Bundle) -> List[LintFinding]:
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "customLogicBlock":
            continue
        expr = blk.get("expression")
        out_iri = blk.get("outputSchema")
        if not isinstance(expr, str) or not out_iri or out_iri not in b.schemas:
            continue
        accepted = _accepted_paths(b.schemas, out_iri)
        if not accepted:
            continue
        writes = {m.group(1) for m in WRITE_PATTERN.finditer(expr)}
        # Only judge single-segment and dotted writes that resolve with confidence.
        orphans = sorted(
            w
            for w in writes
            if w
            and not w.startswith("_")
            and w not in accepted
            and not any(a.startswith(w + ".") or a == w for a in accepted)
            and re.match(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$", w)
            and w.split(".")[-1] != "length"   # `rows.length = 0` truncates an array
        )
        if orphans:
            tag = blk.get("tag") or blk.get("id") or "?"
            out.append(
                LintFinding(
                    rule="S001",
                    severity="high",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} assigns {len(orphans)} field(s) that the output schema does "
                        f"not declare; additionalProperties is false."
                    ),
                    evidence=", ".join(orphans[:8]),
                    data={"orphans": orphans[:40], "output_schema": out_iri},
                )
            )
    return out


ALIAS_HINTS = (
    (r"^(.*)_?y$", "annual"),
)


def rule_a001(b: Bundle) -> List[LintFinding]:
    """Two field keys whose titles are identical inside one schema."""
    out: List[LintFinding] = []
    for iri, doc in b.schemas.items():
        by_title: Dict[str, List[str]] = defaultdict(list)
        for name, definition in _fields(doc):
            title = (definition.get("title") or "").strip().lower()
            if len(title) < 8:
                continue
            by_title[title].append(name)
        clashes = {t: ns for t, ns in by_title.items() if len(set(ns)) > 1}
        for title, names in list(clashes.items())[:4]:
            out.append(
                LintFinding(
                    rule="A001",
                    severity="medium",
                    target=b.name,
                    location=b.schema_meta.get(iri, {}).get("name") or iri,
                    message=f"{len(set(names))} field keys share the label '{title[:60]}'.",
                    evidence=", ".join(sorted(set(names))[:6]),
                    data={"keys": sorted(set(names))[:12]},
                )
            )
    return out


def rule_r001(b: Bundle, documents: Optional[List[Dict[str, Any]]] = None) -> List[LintFinding]:
    """A result document that declares its inputs but carries none of them."""
    out: List[LintFinding] = []
    if not documents:
        return out
    for rec in documents:
        label = rec.get("_label") or "result document"
        subject = rec.get("credentialSubject")
        if isinstance(subject, list) and subject:
            subject = subject[0]
        if not isinstance(subject, dict):
            continue
        iri = subject.get("type") or rec.get("_schema")
        doc = b.schemas.get(iri) if iri else None
        if not doc:
            continue
        declared = [n for n, _ in _fields(doc) if not n.startswith("@") and n not in ("type", "id")]
        carried = [k for k in subject if not k.startswith("@") and k not in ("type", "id")]
        if declared and len(carried) < max(3, len(declared) // 5):
            out.append(
                LintFinding(
                    rule="R001",
                    severity="critical",
                    target=b.name,
                    location=label,
                    message=(
                        f"Declares {len(declared)} properties and carries {len(carried)}. "
                        f"The asserted result cannot be recomputed from this record."
                    ),
                    evidence=f"carried: {', '.join(sorted(carried)[:8])}",
                    data={"declared": len(declared), "carried": len(carried)},
                )
            )
    return out


def rule_p001(b: Bundle) -> List[LintFinding]:
    total = 0
    without = 0
    for iri, doc in b.schemas.items():
        for name, definition in _fields(doc):
            if _leaf_type(definition) not in NUMERIC_TYPES:
                continue
            total += 1
            c = _comment(definition)
            desc = (definition.get("description") or "") + " " + json.dumps(c)
            if not re.search(r"\b(eq(?:uation)?\.?\s*\d|section\s*\d|annex|paragraph\s*\d|§)", desc, re.I):
                without += 1
    if total and without:
        return [
            LintFinding(
                rule="P001",
                severity="low",
                target=b.name,
                location=f"{len(b.schemas)} schemas",
                message=f"{without:,} of {total:,} numeric fields cite no equation or section.",
                evidence="",
                data={"numeric_fields": total, "without_reference": without},
            )
        ]
    return []


def _flat_formulas(items: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        if it.get("type") == "group":
            out.extend(_flat_formulas(it.get("items")))
        else:
            out.append(it)
    return out


_EQ_CALL = re.compile(r"""\bEQ\(\s*['"]([A-Za-z0-9_]+)['"]""")
_EQ_NUM = re.compile(r"Eq\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?", re.I)


def rule_f004(b: Bundle) -> List[LintFinding]:
    """A mathBlock whose declarative formulas and executed code disagree.

    A math block can carry two layers: formulas the reviewer reads, and code that
    actually runs. They drift, and when they do the reviewable artefact stops
    describing the executed one. Three ways that shows up, worst first:

      - the code calls a formula the block does not declare (throws at runtime)
      - an equation has a documentation-only formula and no executable counterpart,
        so the reviewer sees the methodology and the code does something else
      - an executable formula is declared and never called
    """
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "mathBlock":
            continue
        payload = blk.get("expression")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                continue
        if not isinstance(payload, dict):
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        formulas = _flat_formulas(payload.get("formulas"))
        code = payload.get("code") or ""
        if not formulas or not isinstance(code, str) or not code:
            continue

        called = set(_EQ_CALL.findall(code))
        executable = {f.get("name") for f in formulas if f.get("params")}

        missing = sorted(called - executable)
        if missing:
            out.append(
                LintFinding(
                    rule="F004",
                    severity="critical",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} calls {len(missing)} formula(s) it does not declare; "
                        f"the block throws when that branch runs."
                    ),
                    evidence=", ".join(missing[:8]),
                    data={"missing": missing},
                )
            )

        # An equation covered only by a documentation formula is the dangerous case:
        # the reviewable layer states the methodology and nothing executes it.
        def eq_numbers(f: Dict[str, Any]) -> List[int]:
            m = _EQ_NUM.match(str(f.get("description") or "").strip())
            if not m:
                return []
            lo = int(m.group(1))
            hi = int(m.group(2) or m.group(1))
            return list(range(lo, hi + 1)) if hi >= lo else [lo]

        exec_eqs, doc_eqs = set(), {}
        for f in formulas:
            for n in eq_numbers(f):
                if f.get("params"):
                    exec_eqs.add(n)
                else:
                    doc_eqs.setdefault(n, f.get("name"))
        orphan = sorted(n for n in doc_eqs if n not in exec_eqs)
        if orphan:
            out.append(
                LintFinding(
                    rule="F004",
                    severity="high",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} documents {len(orphan)} equation(s) with no executable "
                        f"formula; the code implements them by hand or not at all."
                    ),
                    evidence="; ".join(f"Eq.{n} {doc_eqs[n]}" for n in orphan[:8]),
                    data={"equations": orphan, "formulas": [doc_eqs[n] for n in orphan]},
                )
            )

        unused = sorted(n for n in (executable - called) if n)
        if unused:
            out.append(
                LintFinding(
                    rule="F004",
                    severity="medium",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} declares {len(unused)} executable formula(s) that nothing calls."
                    ),
                    evidence=", ".join(unused[:8]),
                    data={"unused": unused},
                )
            )
    return out


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------


# --- X001 -------------------------------------------------------------------
# Every pattern below maps to an exception string the Project Hub calculation
# engine returns for a payload of that shape.

# The tables VMD0055 reads from `calculationInputs.<module>.<unit>.csv_url`.
VMD0055_CSV_TABLES: Tuple[str, ...] = (
    "abovegroundTreeBiomassCarbonStock", "abovegroundTreeBiomassUncertainty",
    "belowgroundTreeBiomassCarbonStock", "belowgroundTreeBiomassUncertainty",
    "abovegroundNonTreeBiomassCarbonStock", "abovegroundNonTreeBiomassUncertainty",
    "belowgroundNonTreeBiomassCarbonStock", "belowgroundNonTreeBiomassUncertainty",
    "deadWoodCarbonStock", "deadWoodUncertainty",
    "litterCarbonStock", "litterUncertainty",
    "soilOrganicCarbonCarbonStock", "soilOrganicCarbonUncertainty",
    "harvestedWoodProductCarbonStock", "harvestedWoodProductUncertainty",
    "areaStratum", "emissionsBiomassBurning",
    "emissionsNitrogenApplication", "emissionsFromFossilFuelCombustionBaseline",
)

# `<key>: null` where the engine answers "Row N of Column <key> have empty value".
_NULL_COLUMN = re.compile(
    r"\b(monitoringPeriod|baselineValidityPeriod|sampleStratificationMap)\s*:\s*null\b"
)
# `integratedModules` is declared conditionally: the transformation initialises it to []
# and pushes the module only when the document's methodology table names it. A literal []
# therefore says nothing on its own — what matters is whether the gate can ever open.
_MODULE_GATE = re.compile(r"referenceCode\s*===?\s*['\"](VMD\d{4})['\"]")
_PROJECT_HUB = re.compile(r"calculationInputs|methodologyTemplate|projectSubmissionStatus", re.I)
# A day count fixed at 365 next to a term that names the vintage split.
_FIXED_YEAR = re.compile(
    r"(?:vintage|ratio|dayCount|days|portion)[\w.\[\]]*\s*[=(][^;\n]{0,80}\b365\b"
    r"|\b365\b[^;\n]{0,40}(?:vintage|ratio|portion)",
    re.I,
)


_PERIOD_TABLES = (
    "vintagePeriods",
    "baselineValidityPeriods",
    "monitoringPeriods",
    "totalEmissionsBaselineCarbonStockChange",
)


def _period_rows(node: Any, out: Optional[List[Tuple[str, Dict[str, Any]]]] = None) -> List[Tuple[str, Dict[str, Any]]]:
    """Every row of a dated-period table, wherever it sits in a document."""
    acc = out if out is not None else []
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _PERIOD_TABLES and isinstance(v, list):
                acc.extend((k, r) for r in v if isinstance(r, dict))
            _period_rows(v, acc)
    elif isinstance(node, list):
        for v in node:
            _period_rows(v, acc)
    return acc


def _reference_codes(node: Any, acc: Optional[set] = None) -> set:
    """Every `referenceCode` a document declares, wherever it sits."""
    out = acc if acc is not None else set()
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "referenceCode" and isinstance(v, str):
                out.add(v.strip())
            _reference_codes(v, out)
    elif isinstance(node, list):
        for v in node:
            _reference_codes(v, out)
    return out


def _bad_year_span(start: str, end: str) -> Optional[int]:
    """Days in [start, end] when the span claims to be one year but is not 365 or 366.

    A calculation year runs `start` to `start + 1 year - 1 day`. Writing that as a
    fixed 365 gives 2028-02-28 where the leap year requires 2028-02-29, and the
    day-count split then moves issuance into the wrong vintage.
    """
    try:
        s = date.fromisoformat(str(start)[:10])
        e = date.fromisoformat(str(end)[:10])
    except (TypeError, ValueError):
        return None
    days = (e - s).days + 1
    if not 360 <= days <= 370:
        return None  # not a one-year span; nothing to say about it
    try:
        want = date(s.year + 1, s.month, s.day) - timedelta(days=1)
    except ValueError:  # 29 February start
        want = date(s.year + 1, s.month, 28)
    return days if e != want else None


def rule_x001(b: Bundle, documents: Optional[List[Dict[str, Any]]] = None) -> List[LintFinding]:
    """A transformation whose output the registry engine will refuse."""
    out: List[LintFinding] = []

    for doc in documents or []:
        for table, row in _period_rows(doc):
            days = _bad_year_span(row.get("startDate"), row.get("endDate"))
            if days is None:
                continue
            label = row.get("periodId") or row.get("vintageYear") or row.get("year") or "?"
            out.append(LintFinding(
                rule="X001", severity="high", target=b.name, location=f"{table}[{label}]",
                message=(
                    f"{table} row {label} spans {days} days: {row.get('startDate')} to "
                    f"{row.get('endDate')}. A calculation year is start + 1 year - 1 day."
                ),
                evidence="VMD0055 workbook, CalculationYearConvToVintage: each calculation "
                         "year has 365 or 366 days depending on the start year",
                data={"check": "leap_year", "table": table, "days": days,
                      "startDate": row.get("startDate"), "endDate": row.get("endDate")},
            ))

    for blk in b.blocks:
        if blk.get("blockType") not in ("transformationUIAddon", "customLogicBlock"):
            continue
        expr = blk.get("expression")
        if not isinstance(expr, str) or not _PROJECT_HUB.search(expr):
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        # Two views of the source. `src` has comments and literals blanked, so a `365`
        # or a `null` inside a comment cannot fire. `expr` is raw, needed wherever the
        # thing being looked for legitimately lives inside a string — a table name used
        # as a key, or the contents of an `integratedModules` array.
        src = strip_js_noise(expr)
        # Which module family this payload is for. A standalone methodology such as
        # VM0047 carries no module, so an empty `integratedModules` is right for it and
        # the VMD0055 table list says nothing about it. Only judge what applies.
        modules = sorted(set(re.findall(r"\bVMD\d{4}\b", expr)))

        gated = sorted(set(_MODULE_GATE.findall(expr)))
        if gated and documents:
            declared = set()
            for doc in documents:
                declared |= _reference_codes(doc)
            unmet = [g for g in gated if g not in declared]
            if unmet:
                out.append(LintFinding(
                    rule="X001", severity="critical", target=b.name, location=tag,
                    message=(
                        f"{tag} declares {', '.join(unmet)} in integratedModules only when the "
                        f"methodology table carries that referenceCode, and no document does. "
                        f"integratedModules stays empty."
                    ),
                    evidence='engine: "VMD0055 is required for calculation"',
                    data={"check": "integratedModules", "gated": gated,
                          "unmet": unmet, "declared": sorted(declared)},
                ))

        nulls = sorted({m.group(1) for m in _NULL_COLUMN.finditer(src)})
        if nulls:
            out.append(LintFinding(
                rule="X001", severity="high", target=b.name, location=tag,
                message=f"{tag} writes literal null to {', '.join(nulls)}.",
                evidence='engine: "Row N of Column <name> have empty value"',
                data={"check": "null_column", "columns": nulls},
            ))

        if "csv_url" in expr and "VMD0055" in modules:
            missing = [t for t in VMD0055_CSV_TABLES if t not in expr]
            if missing:
                out.append(LintFinding(
                    rule="X001", severity="critical", target=b.name, location=tag,
                    message=(
                        f"{tag} builds csv_url without {len(missing)} of "
                        f"{len(VMD0055_CSV_TABLES)} VMD0055 tables: {', '.join(missing[:6])}"
                        + (" ..." if len(missing) > 6 else "")
                    ),
                    evidence='engine: "<name>-- CSV is null"',
                    data={"check": "csv_url", "missing": missing},
                ))

        m = _FIXED_YEAR.search(src)
        if m:
            out.append(LintFinding(
                rule="X001", severity="high", target=b.name, location=tag,
                message=(
                    f"{tag} fixes a calculation year at 365 days while splitting to vintages. "
                    f"A leap year moves issuance between adjacent vintages."
                ),
                evidence=src[max(0, m.start() - 30):m.end() + 30].strip(),
                data={"check": "leap_year"},
            ))
    return out


def _block_code(blk: Dict[str, Any]) -> str:
    """A block's JavaScript, whichever of Guardian's two shapes holds it.

    customLogicBlock keeps it in `expression` as a string; mathBlock keeps it in
    `expression.code` beside the formulas. A rule that knows only one shape reads
    half the policy and reports the other half as clean.
    """
    expr = blk.get("expression")
    if isinstance(expr, str):
        stripped = expr.strip()
        if stripped.startswith("{"):
            try:
                expr = json.loads(stripped)
            except json.JSONDecodeError:
                return expr
        else:
            return expr
    if isinstance(expr, dict):
        code = expr.get("code")
        if isinstance(code, str):
            return code
    code = blk.get("code")
    return code if isinstance(code, str) else ""


# A literal argument to EQ(). Matched on the comment-stripped source so a call
# inside a comment cannot fire, but the formula name is read back from the raw
# source at the same offset — `strip_js_noise` blanks string literals, so the
# name is whitespace by the time the scan sees it. Blanking preserves offsets,
# which is what makes that recovery safe.
_EQ_ARGS = re.compile(r"EQ\(\s*[^,()]*,\s*\[([^\]]*)\]")
_EQ_NAME = re.compile(r"EQ\(\s*['\"]([A-Za-z0-9_]+)['\"]")

# 0 and 1 are identities, 2..12 are indices or month counts, and 100/1000/3600
# are unit conversions. What is left is a methodology constant.
_BENIGN = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12",
           "24", "60", "100", "365", "1000", "3600", "0.0", "1.0"}


# --------------------------------------------------------------------------
# M001 / V001 / D001 / N001
#
# The four below were written after running policies end to end through Guardian
# 3.6.0 and a registry calculation engine. Each corresponds to something that run
# surfaced.
# --------------------------------------------------------------------------

# Guardian seeds these into MathEngine.validate() before any user symbol. `size`,
# `_` and `index` come from MathFormula.createSystemFunctions(); the five Lookup /
# EqualString functions are declared into the compute engine by Guardian 3.6.0 and
# do not exist in 3.5.0 -- read off the deployed bundle rather than the source, so
# that linting a 3.6 policy against a 3.5 checkout does not invent failures.
GUARDIAN_MATH_BUILTINS: Set[str] = {
    "size", "_", "index",
    "Lookup", "LookupTwo", "LookupMin", "LookupMax", "EqualString",
}

# The CortexJS standard library, as far as a formula body can reach it. Anything
# here resolves without being declared.
COMPUTE_ENGINE_SYMBOLS: Set[str] = {
    "Abs", "Add", "At", "Ceil", "Divide", "Equal", "Exp", "Floor", "If", "Length",
    "Ln", "Log", "Map", "Max", "Min", "Multiply", "Negate", "Power", "Product",
    "Range", "Root", "Round", "Sqrt", "Subtract", "Sum", "Total", "Filter",
    "Fold", "Reduce", "Sort", "Reverse", "First", "Last", "Rest", "Take", "Drop",
    "Head", "Tail", "Count", "Mean", "Median", "Variance", "StandardDeviation",
    "Erf", "Gamma", "Sign", "Mod", "Quotient", "Rational", "Sequence", "List",
    "Tuple", "String", "Delimiter", "InvisibleOperator", "Function", "Assign",
    "Pi", "ExponentialE", "ImaginaryUnit", "Nothing", "True", "False",
    "GreaterThan", "LessThan", "GreaterEqual", "LessEqual", "NotEqual", "And",
    "Or", "Not", "Boole", "Integrate", "D", "N",
}

# `\mathrm{Foo}` and `\operatorname{Foo}` are how a formula body names a function
# or a multi-letter variable. Three things deliberately excluded, each of which
# made this rule fire on a block that demonstrably runs:
#
#   \text{PA}      a string literal, not a symbol -- EqualString compares against it
#   \mathrm{i}     bound by the \mapsto to its left, so never unknown
#   single letters  the compute engine resolves them as symbols or constants
#
# A bare run of letters is parsed character by character and is a different defect
# (F004 territory), so only the wrapped names are read.
_LATEX_NAME = re.compile(r"\\(?:mathrm|operatorname|mathit)\s*\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}")

# Names introduced by a lambda: `\mathrm{i} \mapsto ...`, and the parenthesised
# form `(\mathrm{a},\mathrm{b}) \mapsto ...`.
_LAMBDA_HEAD = re.compile(r"((?:\\(?:mathrm|operatorname)\s*\{[^}]*\}|[\s,()])+?)\\mapsto")


def _bound_names(body: str) -> Set[str]:
    bound: Set[str] = set()
    for head in _LAMBDA_HEAD.findall(body or ""):
        bound |= set(_LATEX_NAME.findall(head))
    return bound


def _math_payload(blk: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    payload = blk.get("expression")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return None
    return payload if isinstance(payload, dict) else None


def _math_items(node: Any, out: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Flatten Guardian's tab groups. A formula on tab 2 is still a formula."""
    if out is None:
        out = []
    if isinstance(node, list):
        for item in node:
            _math_items(item, out)
    elif isinstance(node, dict):
        if node.get("type") == "group":
            _math_items(node.get("items") or [], out)
        else:
            out.append(node)
    return out


# --------------------------------------------------------------------------
# BP001..BP007 — Guardian's published methodology-digitalization best practices
#
# Every threshold below is a measurement of Verra's production policies for
# VM0047 and VM0051. Neither is in the public Methodology Library. They are the baseline a new methodology
# is expected to reach, so the rules say how far a bundle sits from them rather
# than asserting an abstract ideal.
# --------------------------------------------------------------------------

# Fraction of fields those two policies hide behind a condition: 5.6% and 9.3%.
# Half of the lower figure leaves room and still separates a form that hides
# almost nothing.
CONDITIONAL_VISIBILITY_FLOOR = 0.028

# Field names that mean "which instance of this project is this row about".
INSTANCE_LINK_KEYS = {
    "instanceid", "projectinstance", "instancename", "calculationunit", "unitname",
}

# A title that is a spreadsheet cell reference: G12, B7, AA103.
_CELL_TITLE = re.compile(r"^[A-Za-z]{1,2}\d{1,4}$")

_LAT = re.compile(r"lat(itude)?", re.I)
_LON = re.compile(r"lon(g|gitude)?", re.I)


def _schema_docs(b: Bundle) -> Iterable[Tuple[str, Dict[str, Any]]]:
    for iri, doc in b.schemas.items():
        name = (b.schema_meta.get(iri) or {}).get("name") or iri
        if isinstance(doc, dict):
            yield name, doc


def _walk_fields(doc: Dict[str, Any]):
    """Yield (key, definition) for every field, through $defs and array items."""
    seen: Set[int] = set()

    def walk(node: Any):
        if not isinstance(node, dict) or id(node) in seen:
            return
        seen.add(id(node))
        for key, definition in (node.get("properties") or {}).items():
            if isinstance(definition, dict):
                yield_key = key
                results.append((yield_key, definition))
                walk(definition)
        for holder in ("$defs", "definitions"):
            for _, sub in (node.get(holder) or {}).items():
                walk(sub)
        items = node.get("items")
        if isinstance(items, dict):
            walk(items)

    results: List[Tuple[str, Dict[str, Any]]] = []
    walk(doc)
    return results


def _report_schemas(b: Bundle) -> List[str]:
    """Schema names that look like a report a project files."""
    out = []
    for name, _ in _schema_docs(b):
        low = name.lower()
        if any(w in low for w in ("monitoring report", "project description", "validation report",
                                  "verification report", "monitoring-report", "pdd")):
            out.append(name)
    return out


# The seven practices Guardian publishes, in the order the page lists them, each
# paired with what can actually be counted in a bundle.
# `scale` marks a metric whose absolute size tracks how big the methodology is
# rather than how well it is built. A smaller methodology legitimately has fewer
# schemas and fewer fields, so those are compared as a proportion or not at all.
BEST_PRACTICES: Tuple[Tuple[str, str, str, str], ...] = (
    ("1", "Schema templates", "schemaCount", "scale"),
    ("2", "Cross-schema conditions", "conditionalVisibilityPct", "ratio"),
    ("3", "Repeatable field links", "instanceLinks", "count"),
    ("4", "Geo field types", "geoFields", "count"),
    ("5", "Calculations in the Math Block", "declaredFormulas", "count"),
    ("6", "Document validator blocks", "validatorBlocks", "count"),
    ("7", "Designing for UX and API", "documentedFieldsPct", "ratio"),
)


def practice_metrics(b: Bundle) -> Dict[str, Any]:
    """Measure a bundle against each published best practice.

    Counts only. The judgement of whether a number is good enough belongs to the
    caller, which compares it against a baseline bundle rather than an invented
    threshold.
    """
    fields = hidden = conditions = geo = documented = cell_titled = 0
    instance_links = repeating = files = 0
    for _, doc in _schema_docs(b):
        for key, definition in _walk_fields(doc):
            fields += 1
            comment = _comment(definition)
            if comment.get("hidden"):
                hidden += 1
            if comment.get("customType") == "geo":
                geo += 1
            if comment.get("customType") == "file":
                files += 1
            if key.lower() in INSTANCE_LINK_KEYS:
                instance_links += 1
            description = definition.get("description")
            if isinstance(description, str) and description.strip():
                documented += 1
            title = definition.get("title")
            if isinstance(title, str) and _CELL_TITLE.match(title.strip()):
                cell_titled += 1
            if definition.get("type") == "array" and isinstance(definition.get("items"), dict):
                if definition["items"].get("properties") or definition["items"].get("$ref"):
                    repeating += 1

        def count(node: Any):
            nonlocal conditions
            if isinstance(node, dict):
                for cond in (node.get("allOf") or []):
                    if isinstance(cond, dict) and "if" in cond and "then" in cond:
                        conditions += 1
                for v in node.values():
                    count(v)
            elif isinstance(node, list):
                for v in node:
                    count(v)

        count(doc)

    formulas = 0
    for blk in b.blocks:
        if blk.get("blockType") == "mathBlock":
            payload = _math_payload(blk)
            if payload:
                formulas += len(_math_items(payload.get("formulas")))
    block_types = defaultdict(int)
    for blk in b.blocks:
        block_types[blk.get("blockType") or "?"] += 1

    return {
        "name": b.name,
        "schemaCount": len(b.schemas),
        "fields": fields,
        "conditionalVisibility": hidden,
        "conditionalVisibilityPct": round(100 * hidden / fields, 2) if fields else 0.0,
        "conditions": conditions,
        "instanceLinks": instance_links,
        "repeatingTables": repeating,
        "geoFields": geo,
        "fileFields": files,
        "declaredFormulas": formulas,
        "mathBlocks": block_types.get("mathBlock", 0),
        "customLogicBlocks": block_types.get("customLogicBlock", 0),
        "validatorBlocks": block_types.get("documentValidatorBlock", 0),
        "documentedFields": documented,
        "documentedFieldsPct": round(100 * documented / fields, 2) if fields else 0.0,
        "cellTitledFields": cell_titled,
        "reportSchemas": len(set(_report_schemas(b))),
    }


def rule_bp001(b: Bundle) -> List[LintFinding]:
    """No cross-report validation at all."""
    validators = sum(1 for blk in b.blocks if blk.get("blockType") == "documentValidatorBlock")
    if validators:
        return []
    reports = _report_schemas(b)
    if len(reports) < 2:
        return []
    return [LintFinding(
        rule="BP001",
        severity="high",
        target=b.name,
        location="policy",
        message=(
            f"{len(reports)} report schemas and no documentValidatorBlock: nothing checks a "
            f"monitoring report against the project description it belongs to."
        ),
        evidence="; ".join(sorted(set(reports))[:6]),
        data={"reportSchemas": sorted(set(reports)), "validatorBlocks": 0},
    )]


def rule_bp002(b: Bundle) -> List[LintFinding]:
    """A form with almost no conditional visibility."""
    total = hidden = conditions = 0
    for _, doc in _schema_docs(b):
        for _, definition in _walk_fields(doc):
            total += 1
            if _comment(definition).get("hidden"):
                hidden += 1

        def count_conditions(node: Any):
            nonlocal conditions
            if isinstance(node, dict):
                for cond in (node.get("allOf") or []):
                    if isinstance(cond, dict) and "if" in cond and "then" in cond:
                        conditions += 1
                for v in node.values():
                    count_conditions(v)
            elif isinstance(node, list):
                for v in node:
                    count_conditions(v)

        count_conditions(doc)
    if total < 200:
        return []
    ratio = hidden / total
    if ratio >= CONDITIONAL_VISIBILITY_FLOOR:
        return []
    return [LintFinding(
        rule="BP002",
        severity="high",
        target=b.name,
        location="schemas",
        message=(
            f"{hidden} of {total:,} fields ({ratio:.2%}) are conditionally hidden, against "
            f"5.6% in Verra's production VM0047 policy and 9.3% in its VM0051 policy. "
            f"Every project is shown nearly every field."
        ),
        evidence=f"{conditions} if/then conditions across {len(b.schemas)} schemas",
        data={"fields": total, "hidden": hidden, "ratio": round(ratio, 5),
              "conditions": conditions},
    )]


def rule_bp003(b: Bundle) -> List[LintFinding]:
    """Arithmetic in procedural code with no declared formula anywhere."""
    declared = 0
    for blk in b.blocks:
        if blk.get("blockType") != "mathBlock":
            continue
        payload = _math_payload(blk)
        if payload:
            declared += len(_math_items(payload.get("formulas")))
    if declared:
        return []
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "customLogicBlock":
            continue
        code = strip_js_noise(_block_code(blk))
        # `a * b`, `a / b` on identifiers -- arithmetic, not string or index work
        operations = len(re.findall(r"[A-Za-z_$][\w$]*\s*[*/]\s*[A-Za-z_$(]", code))
        if operations < 20:
            continue
        out.append(LintFinding(
            rule="BP003",
            severity="medium",
            target=b.name,
            location=blk.get("tag") or "customLogicBlock",
            message=(
                f"~{operations} arithmetic operations in procedural code, and the policy "
                f"declares no math formula anywhere. What a validator can review and what "
                f"runs are then two different artefacts."
            ),
            evidence=f"{len(code):,} characters of code",
            data={"block": blk.get("tag"), "operations": operations, "declaredFormulas": 0},
        ))
    return out


def rule_bp004(b: Bundle) -> List[LintFinding]:
    """Coordinates as bare numbers rather than Guardian's geo field."""
    geo_fields = 0
    loose: List[str] = []
    for name, doc in _schema_docs(b):
        for key, definition in _walk_fields(doc):
            if _comment(definition).get("customType") == "geo":
                geo_fields += 1
                continue
            if _leaf_type(definition) not in NUMERIC_TYPES:
                continue
            if _LAT.search(key) or _LON.search(key):
                loose.append(f"{name}.{key}")
    if geo_fields or not loose:
        return []
    return [LintFinding(
        rule="BP004",
        severity="medium",
        target=b.name,
        location="schemas",
        message=(
            f"{len(loose)} coordinate fields are collected as plain numbers and the policy "
            f"uses Guardian's geo field type nowhere, so nothing checks that the coordinates "
            f"agree with the country and state also collected."
        ),
        evidence="; ".join(sorted(set(loose))[:6]),
        data={"looseCoordinateFields": sorted(set(loose)), "geoFields": 0},
    )]


def rule_bp005(b: Bundle) -> List[LintFinding]:
    """Repeating structures with nothing to name the instance."""
    has_link = False
    repeating = 0
    for _, doc in _schema_docs(b):
        for key, definition in _walk_fields(doc):
            if key.lower() in INSTANCE_LINK_KEYS:
                has_link = True
            if definition.get("type") == "array" and isinstance(definition.get("items"), dict):
                if (definition["items"].get("properties") or definition["items"].get("$ref")):
                    repeating += 1
    if has_link or repeating < 20:
        return []
    return [LintFinding(
        rule="BP005",
        severity="medium",
        target=b.name,
        location="schemas",
        message=(
            f"{repeating} repeating table(s) and no instance-link field. Verra's production "
            f"VM0047 and VM0051 policies both carry one, so a later report offers the "
            f"instance names already declared instead of asking for them again."
        ),
        evidence=f"looked for: {', '.join(sorted(INSTANCE_LINK_KEYS))}",
        data={"repeatingTables": repeating, "instanceLinkFields": 0},
    )]


def rule_bp006(b: Bundle) -> List[LintFinding]:
    """A cell-reference title is fine; one with no description is not."""
    orphans: List[str] = []
    for name, doc in _schema_docs(b):
        for key, definition in _walk_fields(doc):
            title = definition.get("title")
            if not isinstance(title, str) or not _CELL_TITLE.match(title.strip()):
                continue
            description = definition.get("description")
            if isinstance(description, str) and description.strip():
                continue
            orphans.append(f"{name}.{key} ({title})")
    if not orphans:
        return []
    return [LintFinding(
        rule="BP006",
        severity="medium",
        target=b.name,
        location="schemas",
        message=(
            f"{len(orphans)} field(s) are titled after a spreadsheet cell and carry no "
            f"description, so the form asks a question the reader cannot see."
        ),
        evidence="; ".join(orphans[:6]),
        data={"count": len(orphans), "fields": orphans[:40]},
    )]


def rule_bp007(b: Bundle) -> List[LintFinding]:
    """The same writable data point on two different reports."""
    where: Dict[str, Set[str]] = defaultdict(set)
    for name, doc in _schema_docs(b):
        low = name.lower()
        if "project description" in low or "pdd" in low:
            kind = "project description"
        elif "monitoring report" in low:
            kind = "monitoring report"
        else:
            continue
        for key, definition in _walk_fields(doc):
            if definition.get("readOnly"):
                continue
            if key.startswith("@") or key in ("type", "id", "policyId", "ref", "guardianVersion"):
                continue
            where[key].add(kind)
    both = sorted(k for k, kinds in where.items() if len(kinds) > 1)
    if len(both) < 5:
        return []
    return [LintFinding(
        rule="BP007",
        severity="medium",
        target=b.name,
        location="schemas",
        message=(
            f"{len(both)} writable field(s) are collected on both the project description "
            f"and the monitoring report. The two can disagree and nothing reconciles them."
        ),
        evidence=", ".join(both[:10]),
        data={"count": len(both), "fields": both[:60]},
    )]


def rule_m001(b: Bundle) -> List[LintFinding]:
    """A formula body naming something the engine has never heard of.

    Guardian resolves formulas by name against variables, other formulas and its
    own builtins. Anything left over is an unknown, and `MathEngine.validate()`
    answers by invalidating the entire block -- `createContext()` returns null and
    the worker throws 'Invalid block config'. One unresolvable name therefore
    costs every calculation in the block, which is why this is critical rather
    than a warning about one equation.
    """
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "mathBlock":
            continue
        payload = _math_payload(blk)
        if not payload:
            continue
        tag = blk.get("tag") or blk.get("blockType") or "?"
        formulas = _math_items(payload.get("formulas"))
        variables = _math_items(payload.get("variables"))
        declared: Set[str] = set(GUARDIAN_MATH_BUILTINS) | set(COMPUTE_ENGINE_SYMBOLS)
        declared |= {v.get("name") for v in variables if v.get("name")}
        declared |= {f.get("name") for f in formulas if f.get("name")}
        for formula in formulas:
            name = formula.get("name") or "?"
            body = formula.get("body") or ""
            params = set(formula.get("params") or [])
            bound = _bound_names(body)
            unknown = sorted({
                found for found in _LATEX_NAME.findall(body)
                if len(found) > 1
                and found not in declared
                and found not in params
                and found not in bound
            })
            if not unknown:
                continue
            out.append(
                LintFinding(
                    rule="M001",
                    severity="critical",
                    target=b.name,
                    location=f"{tag}.formulas.{name}",
                    message=(
                        f"`{name}` names {', '.join(unknown)}, which the math engine cannot "
                        f"resolve. MathEngine.validate() fails the whole `{tag}` block for "
                        f"this, so no equation in it runs."
                    ),
                    evidence=body[:220],
                    data={"block": tag, "formula": name, "unresolved": unknown},
                )
            )
    return out


def rule_v001(b: Bundle) -> List[LintFinding]:
    """Variables that exist to make the validator stop complaining.

    A documentation formula written in published notation (`EF_{b,useful}`) parses
    into single letters, each of which the engine then wants declared. Declaring
    them as document links makes validation pass and computes nothing. They are
    reported together, because one such variable is a typo and thirty is a
    deliberate workaround that the next person will read as real data bindings.
    """
    out: List[LintFinding] = []
    for blk in b.blocks:
        if blk.get("blockType") != "mathBlock":
            continue
        payload = _math_payload(blk)
        if not payload:
            continue
        tag = blk.get("tag") or "?"
        variables = _math_items(payload.get("variables"))
        formulas = _math_items(payload.get("formulas"))
        executable_bodies = " ".join(
            f.get("body") or "" for f in formulas if (f.get("params") or [])
        )
        code = _block_code(blk)
        suspects = []
        for var in variables:
            name = var.get("name") or ""
            if not name or len(name) > 2 or not name.isalpha():
                continue
            wrapped = f"{{{name}}}"
            if wrapped in executable_bodies or f"'{name}'" in code or f'"{name}"' in code:
                continue
            suspects.append((name, var.get("field") or ""))
        if len(suspects) < 3:
            continue
        paths = sorted({field for _, field in suspects if field})
        out.append(
            LintFinding(
                rule="V001",
                severity="high",
                target=b.name,
                location=f"{tag}.variables",
                message=(
                    f"{len(suspects)} single-letter variables in `{tag}` are bound to a "
                    f"document path and used by no executable formula"
                    + (f"; {len(paths)} distinct path(s), e.g. {paths[0]}" if paths else "")
                    + ". They read as data bindings and are not."
                ),
                evidence=", ".join(name for name, _ in suspects[:24]),
                data={"block": tag, "names": [n for n, _ in suspects], "paths": paths},
            )
        )
    return out


# A named function declaration in a block's JavaScript, with its body.
_JS_FUNCTION = re.compile(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(")


def _js_function_bodies(code: str) -> Dict[str, str]:
    """Name -> body text, by brace matching from each declaration."""
    bodies: Dict[str, str] = {}
    for match in _JS_FUNCTION.finditer(code):
        start = code.find("{", match.end() - 1)
        if start < 0:
            continue
        depth = 0
        for i in range(start, len(code)):
            ch = code[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    bodies[match.group(1)] = code[start:i + 1]
                    break
    return bodies


def rule_d001(b: Bundle) -> List[LintFinding]:
    """One helper, several blocks, one place it will get fixed.

    Copying a function into a second block doubles the cost of every correction
    and removes the signal that one was missed: the stale copy still parses, still
    runs, and answers differently.
    """
    seen: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for blk in b.blocks:
        code = _block_code(blk)
        if not code or len(code) < 400:
            continue
        tag = blk.get("tag") or blk.get("blockType") or "?"
        for name, body in _js_function_bodies(code).items():
            if len(body) < 300:  # a one-liner copied twice is not the problem
                continue
            seen[(name, hashlib.sha256(body.encode("utf-8")).hexdigest())].append(tag)
    out: List[LintFinding] = []
    for (name, digest), tags in sorted(seen.items()):
        unique = sorted(set(tags))
        if len(unique) < 2:
            continue
        out.append(
            LintFinding(
                rule="D001",
                severity="high",
                target=b.name,
                location=f"{unique[0]}.{name}",
                message=(
                    f"`{name}` is byte-identical across {len(unique)} blocks "
                    f"({', '.join(unique)}). A fix applied to one and not the others "
                    f"diverges silently."
                ),
                evidence=f"sha256 {digest[:16]}",
                data={"function": name, "blocks": unique, "sha256": digest},
            )
        )
    return out


# A quoted key in the block source. Column headers for an outbound CSV table are
# written as object keys, which is where the non-ASCII ones live. The character
# is usually spelled as a `\uXXXX` escape rather than typed literally, so both
# spellings are decoded before the check.
_QUOTED_KEY = re.compile(r"""['"]((?:[^'"\\\n]|\\u[0-9a-fA-F]{4}){1,80})['"]\s*:""")
_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _decode_js_key(raw: str) -> str:
    return _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), raw)


def rule_n001(b: Bundle) -> List[LintFinding]:
    """A key an external registry will not carry through unchanged.

    Only the blocks that build an outbound payload are read: a non-ASCII label
    inside Guardian is fine, and this is specifically about what survives a POST
    to a registry.
    """
    out: List[LintFinding] = []
    for blk in b.blocks:
        bt = blk.get("blockType") or ""
        tag = blk.get("tag") or bt or "?"
        if bt not in ("transformationUIAddon", "customLogicBlock", "mathBlock"):
            continue
        code = _block_code(blk)
        if not code or "csv" not in code.lower():
            continue
        offenders = sorted({
            decoded for decoded in (_decode_js_key(k) for k in _QUOTED_KEY.findall(code))
            if any(ord(ch) > 127 for ch in decoded)
        })
        for key in offenders:
            points = " ".join(f"U+{ord(ch):04X}" for ch in key if ord(ch) > 127)
            out.append(
                LintFinding(
                    rule="N001",
                    severity="high",
                    target=b.name,
                    location=f"{tag}",
                    message=(
                        f"the key {key!r} carries a non-ASCII character ({points}). "
                        f"Project Hub transliterates such a key on save and discards the "
                        f"value with it, then reports the column as empty."
                    ),
                    evidence=key,
                    data={"block": tag, "key": key, "codepoints": points},
                )
            )
    return out


def rule_k001(b: Bundle) -> List[LintFinding]:
    """A numeric literal handed to a declarative formula."""
    out: List[LintFinding] = []
    for blk in b.blocks:
        code = _block_code(blk)
        if not code:
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        src = strip_js_noise(code)
        hits: List[str] = []
        for m in _EQ_ARGS.finditer(src):
            literals = [
                a.strip()
                for a in m.group(1).split(",")
                if re.fullmatch(r"-?\d+(?:\.\d+)?", a.strip()) and a.strip() not in _BENIGN
            ]
            if not literals:
                continue
            named = _EQ_NAME.match(code, m.start())
            name = named.group(1) if named else "EQ"
            hits.append(f"{name}(… {', '.join(literals)} …)")
        if hits:
            out.append(
                LintFinding(
                    rule="K001",
                    severity="high",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} passes {len(hits)} numeric literal(s) into declarative "
                        f"formulas; a methodology default belongs in a schema field."
                    ),
                    evidence="; ".join(sorted(set(hits))[:6]),
                    data={"literals": sorted(set(hits))},
                )
            )
    return out


_FALLBACK_CALL = re.compile(r"\b(firstNumber|firstValue|coalesce|num)\s*\(")


def _call_args(src: str, open_paren: int) -> Optional[List[str]]:
    """The top-level arguments of the call whose `(` sits at `open_paren`.

    Brackets are balanced, so `num({ v }, ...)` inside `xs.reduce(..., 0)` keeps its
    own arguments and the reduce's initial 0 is not read as the chain's last
    resort. Strings and comments are already blanked by strip_js_noise. None when
    the call does not close within 4000 characters.
    """
    depth, start, args = 0, open_paren + 1, []
    for i in range(open_paren, min(len(src), open_paren + 4000)):
        ch = src[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(src[start:i])
                return [a.strip() for a in args]
        elif ch == "," and depth == 1:
            args.append(src[start:i])
            start = i + 1
    return None


def rule_z001(b: Bundle) -> List[LintFinding]:
    """A resolution chain whose last resort is a literal zero."""
    out: List[LintFinding] = []
    for blk in b.blocks:
        code = _block_code(blk)
        if not code:
            continue
        tag = blk.get("tag") or blk.get("id") or "?"
        src = strip_js_noise(code)
        hits: List[str] = []
        for m in _FALLBACK_CALL.finditer(src):
            fn, parts = m.group(1), _call_args(src, m.end() - 1)
            if not parts:
                continue
            # One or two candidates is a default; a long chain ending in 0 is a
            # search that gave up, and the caller cannot tell the two apart.
            if len(parts) >= 3 and parts[-1] in ("0", "0.0"):
                hits.append(f"{fn}(… {len(parts)} candidates … , 0)")
        if hits:
            out.append(
                LintFinding(
                    rule="Z001",
                    severity="high",
                    target=b.name,
                    location=tag,
                    message=(
                        f"{tag} has {len(hits)} lookup chain(s) ending in a literal 0; "
                        f"a missing input becomes a computed zero with no error."
                    ),
                    evidence="; ".join(hits[:4]),
                    data={"chains": hits},
                )
            )
    return out


# Wording that says a condition changes how the numbers are produced, not merely
# whether the project is eligible. "The technology shall have an output below
# 150kW" is for a VVB to check; "may use a representative sample in lieu of 100%
# metering" changes what the engine must compute, and if nothing reads the field
# the engine keeps computing the other thing.
_ALTERS_CALCULATION = re.compile(
    r"in lieu of|instead of|alternative (?:approach|method|monitoring)|exemption|"
    r"flexibility|shall not apply|may (?:use|utilise|utilize|apply)\b[^.]{0,80}"
    r"(?:sampl|extrapolat|estimat)|representative sample|revolving|"
    r"sampling|extrapolat",
    re.I,
)


def rule_b001(b: Bundle) -> List[LintFinding]:
    """An applicability field that promises a different calculation, read by nobody.

    Most `cond_*` fields are declarations a VVB reviews and no code should touch.
    Only the ones whose own text offers an alternative way of producing the
    numbers are reported, because those are the ones where collecting the claim
    and ignoring it yields a confident wrong answer.
    """
    candidates: Dict[str, str] = {}
    for doc in b.schemas.values():
        for name, definition in _fields(doc):
            if not re.match(r"^cond_\d+(_\d+)+$", name):
                continue
            text = " ".join(
                str(definition.get(k) or "") for k in ("title", "description")
            )
            if _ALTERS_CALCULATION.search(text):
                candidates.setdefault(name, text)
    if not candidates:
        return []
    code = "\n".join(_block_code(blk) or "" for blk in b.blocks)
    unused = sorted(c for c in candidates if c not in code)
    if not unused:
        return []
    return [
        LintFinding(
            rule="B001",
            severity="medium",
            target=b.name,
            location=f"{len(unused)} of {len(candidates)} calculation-altering condition(s)",
            message=(
                f"{len(unused)} applicability condition(s) offer an alternative way of "
                f"producing the numbers, and no block reads them; a project claiming "
                f"one is calculated as though it had not."
            ),
            evidence=", ".join(unused[:8]),
            data={"unused": unused, "statements": {k: candidates[k][:160] for k in unused[:4]}},
        )
    ]



# --------------------------------------------------------------------------- #
# H — registry document fidelity
#
# Defect classes in registry-bound documents that survive a green end-to-end
# run. They survive because the only automated check on the submit path is the
# registry's calculation endpoint, which reads calculationInputs and never looks
# at otherJsonContents, where the whole narrative document lives, unvalidated.
# These rules read the transformation and the schema tree directly, so they
# need no network and no registry account.
# --------------------------------------------------------------------------- #

_HUB_RULE_PATH = re.compile(r"hub\s*:\s*'([^']+)'")
_HUB_RULE_GUARDIAN = re.compile(r"guardian\s*:\s*(?:'([^']*)'|([A-Za-z_$][\w$]*)\s*\+\s*'([^']*)'|null)")
_METH_TOKEN = re.compile(r"\b(vmd\d{4}|vmr\d{4}|vm\d{4}|am\d{4})", re.IGNORECASE)


def _own_methodologies(bundle: Bundle) -> Set[str]:
    """The methodology and modules this policy is for.

    Taken from the policy's own name and from the values its transformation
    hardcodes into methodologyTemplate / integratedModules, because those are
    what the registry is told the document is.
    """
    own: Set[str] = set()
    for text in (bundle.policy.get("name") or "", bundle.policy.get("description") or ""):
        own |= {m.lower() for m in _METH_TOKEN.findall(text)}
    for block in bundle.blocks:
        code = block.get("expression") or ""
        if not isinstance(code, str):
            continue
        # what the policy tells the registry it is: methodologyTemplate and the
        # integratedModules array it declares alongside it
        for m in re.finditer(
            r"hub:\s*'(?:methodologyTemplate\w*|integratedModules|integratedTools|integratedMethodologies)'"
            r"[^}]*?hardcode:\s*(\[[^\]]*\]|'[^']*')", code):
            own |= {t.lower() for t in _METH_TOKEN.findall(m.group(1))}
    # and the tools it ships, which are modules by another name
    for tool in _bundle_tools(bundle):
        own |= {t.lower() for t in _METH_TOKEN.findall(tool)}
    return own


def _bundle_tools(bundle: Bundle) -> List[str]:
    """Names of the tools shipped inside the bundle. A tool is a module."""
    out: List[str] = []
    tools_dir = os.path.join(bundle.path, "tools")
    if not os.path.isdir(tools_dir):
        return out
    for fn in sorted(os.listdir(tools_dir)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(tools_dir, fn), encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        out.append((raw.get("name") or "") + " " + (raw.get("description") or ""))
    return out


def _transformations(bundle: Bundle) -> List[Tuple[str, str]]:
    return [(b.get("tag", ""), b["expression"]) for b in bundle.blocks
            if b.get("blockType") == "transformationUIAddon" and isinstance(b.get("expression"), str)]


def rule_h001(bundle: Bundle) -> List[LintFinding]:
    """A transformation writes a registry path belonging to another methodology."""
    own = _own_methodologies(bundle)
    if not own:
        return []
    out: List[LintFinding] = []
    for tag, code in _transformations(bundle):
        seen: Dict[str, List[int]] = defaultdict(list)
        for line_no, line in enumerate(code.split("\n"), 1):
            if line.lstrip().startswith("//"):
                continue
            for path in _HUB_RULE_PATH.findall(line):
                for token in {t.lower() for t in _METH_TOKEN.findall(path)}:
                    # vm0047v111 -> vm0047; a version suffix is still the same methodology
                    if token in own or any(token.startswith(o) or o.startswith(token) for o in own):
                        continue
                    seen[token].append(line_no)
        for token, lines in sorted(seen.items()):
            out.append(LintFinding(
                rule="H001", severity="critical", target=bundle.name,
                location=f"{tag}:{lines[0]}",
                message=f"transformation writes {len(lines)} registry field(s) under '{token}', "
                        f"which is not this policy's methodology ({', '.join(sorted(own))})",
                evidence=f"lines {', '.join(str(n) for n in lines[:6])}"
                         + (" ..." if len(lines) > 6 else ""),
                data={"foreign": token, "own": sorted(own), "lines": lines, "block": tag},
            ))
    return out


def rule_h002(bundle: Bundle) -> List[LintFinding]:
    """A mapped value has a string method applied before the undefined guard.

    Guardian shows the thrown message as a red toast and keeps the form
    unsubmitted, so one unanswered optional field takes the whole document down:
    a rule carrying `lowercase: true`, with the call above
    `if (value === undefined) continue`, throws
    "TypeError: Cannot read properties of undefined (reading 'toLowerCase')"
    whenever its source field is blank.
    """
    out: List[LintFinding] = []
    for tag, code in _transformations(bundle):
        lines = code.split("\n")
        for i, line in enumerate(lines):
            m = re.search(r"value\s*=\s*value\.(toLowerCase|toUpperCase|trim|split|replace|charAt|slice)\s*\(", line)
            if not m:
                continue
            window = "\n".join(lines[max(0, i - 12):i])
            guarded = re.search(r"value\s*===?\s*undefined|typeof\s+value\s*===?\s*'string'|value\s*&&", window)
            if guarded:
                continue
            after = "\n".join(lines[i:i + 20])
            if re.search(r"if\s*\(\s*value\s*===?\s*undefined\s*\)\s*continue", after):
                sources = [n + 1 for n, ln in enumerate(lines) if "lowercase" in ln and "hub:" in ln]
                out.append(LintFinding(
                    rule="H002", severity="critical", target=bundle.name,
                    location=f"{tag}:{i + 1}",
                    message=f"value.{m.group(1)}() runs before the `value === undefined` guard; any "
                            f"rule reaching it with an unanswered source throws and the submit is lost",
                    evidence=(f"rules that reach it: lines {', '.join(str(n) for n in sources[:8])}"
                              if sources else line.strip()[:120]),
                    data={"block": tag, "line": i + 1, "method": m.group(1), "source_rules": sources},
                ))
    return out


def rule_h003(bundle: Bundle) -> List[LintFinding]:
    """A mapping rule reads a Guardian path the schema does not define.

    getByPath returns undefined, the rule is skipped, and the registry receives
    a document with that field absent or blank. Nothing reports it: the submit
    succeeds, the calculation is unaffected, and the gap is only visible by
    looking at the rendered form on the registry.
    """
    roots = _document_roots(bundle)
    if not roots:
        return []
    known: Set[str] = set()
    for iri in roots:
        known |= set(_schema_paths(bundle, iri))
    if not known:
        return []
    out: List[LintFinding] = []
    for tag, code in _transformations(bundle):
        consts = {m.group(1): m.group(2) for m in
                  re.finditer(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*'([^']*)'\s*;", code)}
        broken: List[Tuple[int, str, str]] = []
        for line_no, line in enumerate(code.split("\n"), 1):
            if line.lstrip().startswith("//") or "hub:" not in line:
                continue
            hub_m = _HUB_RULE_PATH.search(line)
            g_m = _HUB_RULE_GUARDIAN.search(line)
            if not hub_m or not g_m:
                continue
            if g_m.group(1) is not None:
                path = g_m.group(1)
            elif g_m.group(2) is not None:
                path = consts.get(g_m.group(2), "") + (g_m.group(3) or "")
            else:
                continue
            if not path:
                continue
            norm = _normalise_index(path)
            # A rule may read a whole array (a file list such as kmlFile); the
            # walk records an array field only as `name[]`.
            if norm not in known and norm + "[]" not in known:
                broken.append((line_no, hub_m.group(1), path))
        if broken:
            out.append(LintFinding(
                rule="H003", severity="high", target=bundle.name, location=f"{tag}:{broken[0][0]}",
                message=f"{len(broken)} mapping rule(s) read a Guardian path the document schema "
                        f"does not define; each lands on the registry as an unanswered field",
                evidence="; ".join(f"{p} -> {h.split('.')[-1]}" for _, h, p in broken[:4])
                         + (" ..." if len(broken) > 4 else ""),
                data={"block": tag, "broken": [{"line": n, "hub": h, "guardian": p} for n, h, p in broken]},
            ))
    return out


def rule_h004(bundle: Bundle) -> List[LintFinding]:
    """One module's parameter set is duplicated under a second module tag.

    A policy can carry a full parameter set under `vmd0003` that repeats, field
    for field, the one under `vmd0055`. When the registry template has no
    vmd0003 node, every one of them is a question asked twice and answerable
    nowhere.
    """
    own = _own_methodologies(bundle)
    out: List[LintFinding] = []
    for iri in _document_roots(bundle):
        paths = list(_schema_paths(bundle, iri))
        groups: Dict[str, Set[str]] = defaultdict(set)
        for p in paths:
            for token in {t.lower() for t in _METH_TOKEN.findall(p)}:
                # the tail after the module segment is the parameter set's shape
                idx = p.lower().find(token)
                groups[token].add(p[idx + len(token):])
        tokens = sorted(groups)
        for i, a in enumerate(tokens):
            for b in tokens[i + 1:]:
                shared = groups[a] & groups[b]
                if len(shared) < 20:
                    continue
                # containment, not similarity: the defect is that one module's whole
                # field set reappears inside another's, which a symmetric ratio hides
                # whenever the two sets are different sizes.
                smaller, larger = sorted((a, b), key=lambda t: len(groups[t]))
                overlap = len(shared) / max(1, len(groups[smaller]))
                if overlap < 0.9:
                    continue
                stray = smaller
                out.append(LintFinding(
                    rule="H004", severity="high", target=bundle.name,
                    location=f"{bundle.schema_meta.get(iri, {}).get('name', iri)}",
                    message=f"every one of '{smaller}'s {len(groups[smaller])} fields also exists "
                            f"under '{larger}' ({overlap:.0%} contained): '{smaller}' is a copy of "
                            f"the other's parameter set, and the developer is asked for each value twice",
                    evidence=", ".join(sorted(shared)[:3]),
                    data={"modules": [larger, smaller], "shared": len(shared), "stray": stray,
                          "own": sorted(own), "root": iri},
                ))
    return out


def rule_h005(bundle: Bundle) -> List[LintFinding]:
    """A parameter symbol carries its subscript as a literal underscore.

    Project Hub renders the symbol typeset -- `C<sub>AB_tree,i</sub>`, verified
    in the live form -- so the underscore separating base from subscript becomes
    the subscript itself. Guardian carries the whole thing as one flat string,
    `C_AB_tree,i`, and a validator checking the form against the methodology has
    to transliterate every symbol by hand.

    Underscores *inside* a subscript are correct and are not flagged: Project
    Hub keeps `AB_tree` too. What is flagged is the first underscore, the one
    that should have been the base/subscript boundary.
    """
    # A parameter symbol, then the underscore that ought to be a subscript
    # boundary. The base has to look like a symbol: a capital or a Greek letter,
    # optionally with a digit. Matching any short word flagged n_, year_ and
    # GWP_ on VM0047 -- ordinary snake_case identifiers, not typeset symbols --
    # which is noise reported to another team as a defect.
    #
    # Plain text cannot show where a subscript starts, so the rule flags the two shapes that
    # are a boundary for certain: a one-letter base (C_AB, A_i, E_BSL), or a short base
    # followed by a capital (APA_Udef, AD_PA, EA_EF). `CAB_tree,i` is Project Hub's own
    # label with the <sub> tags removed (C<sub>AB_tree,i</sub>): the underscore is inside
    # the subscript, and flagging it reports correct symbols as defects.
    # Only schemas a user can see are read; hidden calculation copies are not a label.
    snake = re.compile(r"\b(?:([A-Z]|[\u0391-\u03c9])_[A-Za-z0-9]|([A-Z][A-Za-z0-9]{1,2})_[A-Z0-9])")
    ORDINARY = {"GWP", "ID", "URL", "CSV", "PDF", "GIS", "QA", "QC", "UN", "EU", "US"}
    overall: Dict[str, int] = defaultdict(int)
    where: Dict[str, str] = {}
    hits_by: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for name, node in _visible_schema_nodes(bundle):
        hits = hits_by[name]
        for key, definition in (node.get("properties") or {}).items():
            if not isinstance(definition, dict) or _comment(definition).get("hidden"):
                continue
            label = definition.get("description") or definition.get("title") or ""
            if not isinstance(label, str):
                continue
            for one, short in snake.findall(label):
                token = one or short
                if token in ORDINARY:
                    continue
                hits[token] += 1
    for name, hits in hits_by.items():
        for token, n in hits.items():
            overall[token] += n
            where.setdefault(token, name)
    if sum(overall.values()) < 4:
        return []
    ranked = sorted(overall, key=lambda k: -overall[k])
    return [LintFinding(
        rule="H005", severity="medium", target=bundle.name,
        location=where[ranked[0]],
        message=f"{len(overall)} parameter symbol(s) carry the subscript boundary as a literal "
                f"underscore; the registry typesets it (C<sub>AB_tree,i</sub>)",
        evidence=", ".join(ranked[:8]) + (" ..." if len(ranked) > 8 else ""),
        data={"tokens": {k: overall[k] for k in ranked[:40]}, "distinct": len(overall)},
    )]


def rule_h006(bundle: Bundle) -> List[LintFinding]:
    """Description, unit and equation are crammed into one label.

    The registry keeps them as separate cells because they are separate things:
    the unit constrains the answer, and the equation reference is a field the
    user fills, not help text. Merged into one paragraph none of them can be
    read back, validated, or mapped.
    """
    marks = re.compile(r"Data\s*/\s*Parameter\s*:|Data\s*unit\s*:|Equation\(s\)\s*:", re.IGNORECASE)
    merged: List[Tuple[str, str, str]] = []
    for iri, doc in bundle.schemas.items():
        name = bundle.schema_meta.get(iri, {}).get("name", iri)
        for key, definition in _fields(doc):
            label = definition.get("description") or ""
            if not isinstance(label, str):
                continue
            found = {m.group(0).lower().replace(" ", "") for m in marks.finditer(label)}
            if len(found) >= 2:
                merged.append((name, key, label))
    if not merged:
        return []
    return [LintFinding(
        rule="H006", severity="medium", target=bundle.name, location=merged[0][0],
        message=f"{len(merged)} label(s) carry two or more of Data/Parameter, Data unit and "
                f"Equation(s) in a single string; the registry keeps them in separate cells",
        evidence=merged[0][2][:150].replace("\n", " | "),
        data={"fields": [f"{a}:{b}" for a, b, _ in merged][:60], "count": len(merged)},
    )]


def rule_h007(bundle: Bundle) -> List[LintFinding]:
    """A section number does not extend its parent's.

    Numbering is how a validator finds a clause in the registry's template. A
    "3.3.2 Data and Parameters Monitored" inside "5 Monitoring" makes the form
    disagree with the document it is meant to reproduce.
    """
    number = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,3})\s+(?=[A-Za-z])")
    out: List[LintFinding] = []
    for iri in _document_roots(bundle):
        labelled: Dict[str, str] = {}
        for path, label in _schema_labels(bundle, iri).items():
            m = number.match((label or "").strip())
            if m:
                labelled[path] = m.group(1)
        for path, mine in sorted(labelled.items()):
            parent = path
            while "." in parent:
                parent = parent.rsplit(".", 1)[0]
                if parent in labelled:
                    break
            else:
                continue
            if parent not in labelled:
                continue
            theirs = labelled[parent]
            if mine == theirs or mine.startswith(theirs + "."):
                continue
            out.append(LintFinding(
                rule="H007", severity="medium", target=bundle.name, location=path,
                message=f"section '{mine}' is nested inside section '{theirs}'; its number does not "
                        f"extend its parent's",
                evidence=f"{theirs} ... -> {mine} ...",
                data={"path": path, "number": mine, "parent_number": theirs, "root": iri},
            ))
    return out


# -- H010-H015: form structure ---------------------------------------------- #

_SECTION_NO = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){0,4})\s+(?=\S)")


def _section_key(num: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in num.split("."))


def _all_schema_nodes(bundle: Bundle) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """Every schema object in every file: documents, $defs and inline sub-schemas.

    A sub-schema is inlined into every ancestor's $defs, and the renderer resolves
    through whichever copy it reaches, so each copy is a separate thing to check.
    """
    seen: Set[int] = set()

    names = {iri: meta.get("name", iri) for iri, meta in bundle.schema_meta.items()}

    def walk(name: str, node: Any) -> Iterable[Tuple[str, Dict[str, Any]]]:
        if not isinstance(node, dict) or id(node) in seen:
            return
        seen.add(id(node))
        # an inlined copy carries its own $id; name it after the schema it copies
        own = names.get(node.get("$id") or "", name)
        if isinstance(node.get("properties"), dict):
            yield own, node
        for sub in (node.get("$defs") or {}).values():
            yield from walk(own, sub)
        for spec in (node.get("properties") or {}).values():
            if isinstance(spec, dict):
                yield from walk(own, spec)
                if isinstance(spec.get("items"), dict):
                    yield from walk(own, spec["items"])

    for iri, doc in bundle.schemas.items():
        yield from walk(names.get(iri, iri), doc)


_SCHEMA_IRI = re.compile(r"#[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:&[0-9.]+)?")


def _visible_iris(bundle: Bundle) -> Set[str]:
    """Schemas a user can see: named by a block, then reached through fields that are not
    hidden (condition branches included). An orphan schema, or the sub-schema of a hidden
    field, renders nowhere, so a finding on it is noise. A bundle without blocks counts
    every schema."""
    cached = getattr(bundle, "_visible_iris", None)
    if cached is not None:
        return cached
    start = {i for i in _SCHEMA_IRI.findall(json.dumps(bundle.policy)) if i in bundle.schemas}
    if not start:
        bundle._visible_iris = set(bundle.schemas)
        return bundle._visible_iris
    seen: Set[str] = set()
    todo = list(start)

    def refs(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for spec in (node.get("properties") or {}).values():
            if not isinstance(spec, dict) or _comment(spec).get("hidden"):
                continue
            for ref in (spec.get("$ref"), (spec.get("items") or {}).get("$ref")):
                if isinstance(ref, str):
                    todo.append(ref)
        for cond in node.get("allOf") or []:
            for part in ("then", "else"):
                refs(cond.get(part) or {})

    while todo:
        iri = todo.pop()
        if iri in seen or iri not in bundle.schemas:
            continue
        seen.add(iri)
        refs(bundle.schemas[iri])
    bundle._visible_iris = seen
    return seen


def _visible_schema_nodes(bundle: Bundle) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """_all_schema_nodes, limited to copies of schemas a user can see."""
    visible = _visible_iris(bundle)
    for name, node in _all_schema_nodes(bundle):
        nid = node.get("$id")
        if not nid or nid in visible:
            yield name, node


def rendered_order(node: Dict[str, Any]) -> List[str]:
    """Property keys in the order Guardian's form renders them.

    Mirrors interfaces/src/helpers/schema-helper.ts: `field.order = orderPosition || -1`,
    unpositioned fields first in declaration order, then the positioned ones sorted.
    orderPosition 0 counts as unpositioned.
    """
    unpositioned, positioned = [], []
    for key, spec in (node.get("properties") or {}).items():
        if key in ("@context", "type", "id", "policyId", "ref", "guardianVersion") or not isinstance(spec, dict):
            continue
        pos = _comment(spec).get("orderPosition")
        if isinstance(pos, (int, float)) and pos:
            positioned.append((pos, key))
        else:
            unpositioned.append(key)
    positioned.sort(key=lambda t: t[0])
    return unpositioned + [k for _, k in positioned]


def rule_h010(bundle: Bundle) -> List[LintFinding]:
    """Numbered sibling sections render out of numeric order."""
    out: List[LintFinding] = []
    reported: Set[Tuple[str, ...]] = set()
    for name, node in _visible_schema_nodes(bundle):
        props = node.get("properties") or {}
        numbered = []
        for key in rendered_order(node):
            spec = props[key]
            label = spec.get("description") or spec.get("title") or ""
            m = _SECTION_NO.match(label if isinstance(label, str) else "")
            if m:
                numbered.append((key, m.group(1)))
        if len(numbered) < 2:
            continue
        nums = [n for _, n in numbered]
        if nums == sorted(nums, key=_section_key):
            continue
        sig = tuple(nums)
        if sig in reported:
            continue
        reported.add(sig)
        inversions = [f"{a} before {b}" for a, b in zip(nums, nums[1:]) if _section_key(a) > _section_key(b)]
        shown = nums if len(nums) <= 6 else None
        out.append(LintFinding(
            rule="H010", severity="medium", target=bundle.name, location=name,
            message=(f"sections render as {', '.join(shown)}; their numbers say "
                     f"{', '.join(sorted(shown, key=_section_key))}") if shown else
                    f"{len(inversions)} numbered section(s) render out of order: {', '.join(inversions[:4])}",
            evidence=", ".join(f"{n} ({k}, orderPosition "
                               f"{_comment(props[k]).get('orderPosition', '-')})" for k, n in numbered),
            data={"rendered": nums, "keys": [k for k, _ in numbered]},
        ))
    return out


REQUIRED_SHARE_MAX = 0.25


def _leaf_stats(bundle: Bundle, iri: str) -> Tuple[int, int]:
    """(answerable leaves, required leaves) under one document root, hidden fields excluded."""
    total = required = 0

    def walk(doc: Dict[str, Any], defs: Dict[str, Any], seen: Set[str], depth: int) -> None:
        nonlocal total, required
        if depth > 14:
            return
        local = dict(defs)
        local.update(doc.get("$defs", {}) or {})
        req = set(doc.get("required") or [])
        for key, spec in (doc.get("properties") or {}).items():
            if key in ("@context", "type", "id", "policyId", "ref", "guardianVersion") or not isinstance(spec, dict):
                continue
            if _comment(spec).get("hidden"):
                continue
            node = (spec.get("items") or {}) if spec.get("type") == "array" else spec
            ref = node.get("$ref") or spec.get("$ref")
            if ref:
                if ref in seen:
                    continue
                sub = local.get(ref) or bundle.schemas.get(ref)
                if sub:
                    walk(sub, local, seen | {ref}, depth + 1)
                continue
            if _leaf_type(spec) in ("null", ""):
                continue
            total += 1
            if key in req:
                required += 1

    walk(bundle.schemas.get(iri) or {}, {}, {iri}, 0)
    return total, required


def rule_h011(bundle: Bundle, threshold: Optional[float] = None) -> List[LintFinding]:
    """Required-field share per registry-bound document."""
    limit = REQUIRED_SHARE_MAX if threshold is None else threshold
    out: List[LintFinding] = []
    for iri in _document_roots(bundle):
        doc = bundle.schemas.get(iri) or {}
        parts = []
        for key, spec in (doc.get("properties") or {}).items():
            if key.endswith(("_project_description", "_monitoring_report")) and isinstance(spec, dict) and spec.get("$ref"):
                t, r = _leaf_stats(bundle, spec["$ref"])
                if t:
                    parts.append((key, t, r))
        total, req = _leaf_stats(bundle, iri)
        if not total:
            continue
        share = req / total
        worst_key, worst = max([(k, r / t) for k, t, r in parts] + [("overall", share)], key=lambda x: x[1])
        if worst <= limit:
            continue
        name = bundle.schema_meta.get(iri, {}).get("name", iri)
        out.append(LintFinding(
            rule="H011", severity="medium", target=bundle.name, location=name,
            message=f"{req} of {total} answerable fields are required ({share:.0%})"
                    + (f"; {worst_key} alone {worst:.0%}" if worst_key != "overall" else "")
                    + f"; the limit is {limit:.0%}",
            evidence="; ".join(f"{k}: {r}/{t} ({r / t:.0%})" for k, t, r in parts) or name,
            data={"root": iri, "required": req, "total": total, "share": round(share, 4),
                  "documents": [{"key": k, "total": t, "required": r} for k, t, r in parts]},
        ))
    return out


_GEO_KEY = re.compile(r"(continent|countr(?:y|yarea)|state(?:province)?|province)$", re.IGNORECASE)


def _geo_kind(key: str) -> str:
    k = key.lower()
    if k.endswith("continent"):
        return "continent"
    if "countr" in k:
        return "country"
    return "state"


def rule_h012(bundle: Bundle) -> List[LintFinding]:
    """Location triple not using Guardian's geo customTypes."""
    bad: Dict[Tuple[str, str], str] = {}
    for name, node in _visible_schema_nodes(bundle):
        for key, spec in (node.get("properties") or {}).items():
            if not isinstance(spec, dict) or not _GEO_KEY.search(key):
                continue
            label = spec.get("description") or spec.get("title") or ""
            if not isinstance(label, str) or "?" in label or len(label) > 60 or spec.get("$ref"):
                continue
            want = _geo_kind(key)
            have = _comment(spec).get("customType")
            if have != want:
                bad[(name, key)] = f"{have or spec.get('type')}"
    if not bad:
        return []
    keys = sorted({k for _, k in bad})
    return [LintFinding(
        rule="H012", severity="medium", target=bundle.name, location=sorted(bad)[0][0],
        message=f"{len(bad)} continent/country/state field(s) in {len({n for n, _ in bad})} schema(s) "
                f"do not use Guardian's geo field types ({', '.join(keys)})",
        evidence="; ".join(f"{n}.{k}: {t}" for (n, k), t in sorted(bad.items())[:4]),
        data={"fields": [{"schema": n, "key": k, "type": t} for (n, k), t in sorted(bad.items())]},
    )]


# H013 counts upper-case cell names only (G5, AA12). BP006 uses _CELL_TITLE above,
# which also accepts lower case, because it reports only the ones with no question.
_CELL_NAME_TITLE = re.compile(r"^\s*[A-Z]{1,2}\d{1,4}\s*$")


def rule_h013(bundle: Bundle) -> List[LintFinding]:
    """Titles that are spreadsheet cell references."""
    hits: Set[Tuple[str, str]] = set()
    total: Set[Tuple[str, str]] = set()
    for name, node in _all_schema_nodes(bundle):
        for key, spec in (node.get("properties") or {}).items():
            if not isinstance(spec, dict) or key in ("@context", "type", "id", "policyId", "ref"):
                continue
            total.add((name, key))
            title = spec.get("title")
            if isinstance(title, str) and _CELL_NAME_TITLE.match(title):
                hits.add((name, key))
    if not hits:
        return []
    sample = sorted(hits)[:4]
    return [LintFinding(
        rule="H013", severity="low", target=bundle.name, location=sample[0][0],
        message=f"{len(hits)} of {len(total)} fields are titled with a spreadsheet cell name (G5, G12, ...)",
        evidence=", ".join(f"{n}.{k}" for n, k in sample),
        data={"count": len(hits), "total": len(total)},
    )]


# Concepts that belong to one methodology and mean nothing in another. A key that
# carries one, in a policy for a different methodology, is clone residue even when
# no methodology code appears in it. Extend as reviews find them.
FOREIGN_CONCEPTS: Dict[str, Tuple[str, ...]] = {
    "vm0047": ("census", "areabased", "deltacwp", "performancebenchmark", "stockingindex"),
}
_PATH_LITERAL = re.compile(r"'((?:otherJsonContents|calculationInputs)(?:\.[^'\s]+)+)'|\"((?:otherJsonContents|calculationInputs)(?:\.[^\"\s]+)+)\"")
_SEGMENT_METH = re.compile(r"^(vmd\d{4}|vmr\d{4}|vm\d{4}|am\d{4})(?:v\d+)?$", re.IGNORECASE)


def foreign_segments(path: str, own: Set[str]) -> List[str]:
    """Methodology codes and concepts in a dotted path that are not the policy's own.

    Only whole path segments count: Project Hub reuses control ids such as
    'vm0010-application_of_methodology-...' across methodologies, and those are
    not a claim about what the document is.
    """
    found: List[str] = []
    for seg in re.split(r"[.\[\]]+", path or ""):
        if not seg:
            continue
        m = _SEGMENT_METH.match(seg)
        if m:
            token = m.group(1).lower()
            if not (token in own or any(token.startswith(o) or o.startswith(token) for o in own)):
                found.append(token)
            continue
        low = seg.lower().replace("_", "").replace("-", "")
        for meth, concepts in FOREIGN_CONCEPTS.items():
            if meth in own:
                continue
            for c in concepts:
                if c in low:
                    found.append(f"{meth}:{c}")
    return found


def rule_h014(bundle: Bundle) -> List[LintFinding]:
    """Path literals in transformations that name another methodology or its concepts."""
    own = _own_methodologies(bundle)
    if not own:
        return []
    out: List[LintFinding] = []
    for tag, code in _transformations(bundle):
        lines = code.split("\n")
        hits: Dict[str, List[int]] = defaultdict(list)
        examples: Dict[str, str] = {}
        in_block = False
        for no, line in enumerate(lines, 1):
            stripped = line.strip()
            if in_block:
                if "*/" in stripped:
                    in_block = False
                continue
            if stripped.startswith("/*"):
                in_block = "*/" not in stripped
                continue
            if stripped.startswith("//"):
                continue
            for a, b in _PATH_LITERAL.findall(line):
                path = a or b
                for token in foreign_segments(path, own):
                    hits[token].append(no)
                    examples.setdefault(token, path)
        if hits:
            n = sum(len(v) for v in hits.values())
            first = min(min(v) for v in hits.values())
            out.append(LintFinding(
                rule="H014", severity="high", target=bundle.name, location=f"{tag}:{first}",
                message=f"{n} path literal(s) name another methodology or its concepts "
                        f"({', '.join(sorted(hits))})",
                evidence="; ".join(f"{t}: {examples[t]}" for t in sorted(hits)[:3]),
                data={"block": tag, "own": sorted(own),
                      "tokens": {t: v for t, v in sorted(hits.items())}},
            ))
    return out



def _arrays_within(bundle: Bundle, iri: str, defs: Dict[str, Any], seen: Tuple[str, ...] = ()) -> List[str]:
    """Paths of array fields reachable from a schema without passing through another array."""
    if iri in seen:
        return []
    doc = defs.get(iri) or bundle.schemas.get(iri)
    if not isinstance(doc, dict):
        return []
    local = dict(defs)
    local.update(doc.get("$defs") or {})
    hits: List[str] = []
    for key, spec in (doc.get("properties") or {}).items():
        if not isinstance(spec, dict) or key in ("@context", "type") or _comment(spec).get("hidden"):
            continue
        if spec.get("type") == "array":
            hits.append(key)
            continue
        ref = spec.get("$ref")
        if ref:
            hits += [key + "." + h for h in _arrays_within(bundle, ref, local, seen + (iri,))]
    return hits


def rule_h015(bundle: Bundle) -> List[LintFinding]:
    """Arrays whose item schema holds arrays at any depth (via object sub-schemas)."""
    out: List[LintFinding] = []
    reported: Set[Tuple[str, str]] = set()
    for iri, doc in bundle.schemas.items():
        local = dict(doc.get("$defs") or {})
        for key, spec in (doc.get("properties") or {}).items():
            if not isinstance(spec, dict) or spec.get("type") != "array":
                continue
            if _comment(spec).get("hidden"):
                continue  # a hidden field never renders, so it cannot freeze the form
            item_ref = (spec.get("items") or {}).get("$ref")
            if not item_ref:
                continue
            inner = _arrays_within(bundle, item_ref, local)
            if not inner:
                continue
            item_doc = local.get(item_ref) or {}
            item_name = (bundle.schema_meta.get(item_ref, {}).get("name")
                         or item_doc.get("title") or item_doc.get("description") or item_ref)
            if (key, item_name) in reported:
                continue
            reported.add((key, item_name))
            parent = bundle.schema_meta.get(iri, {}).get("name", iri)
            out.append(LintFinding(
                rule="H015", severity="high", target=bundle.name, location=f"{parent}.{key}",
                message=f"array '{key}' has rows of <{item_name}>, which hold {len(inner)} array(s) of "
                        f"their own; Guardian 3.7's form freezes on this shape",
                evidence=", ".join(inner[:4]) + (" ..." if len(inner) > 4 else ""),
                data={"parent": parent, "key": key, "item": item_name, "inner": inner},
            ))
    return out


# -- H016-H023: what Guardian renders and refuses ---------------------------- #

_SYSTEM_KEYS = {"@context", "type", "id", "policyId", "ref", "guardianVersion"}


def _label(spec: Dict[str, Any]) -> str:
    label = spec.get("description") or spec.get("title") or ""
    return label if isinstance(label, str) else ""


def rule_h016(bundle: Bundle) -> List[LintFinding]:
    """Fields a user should see that carry readOnly: true."""
    out: List[LintFinding] = []
    seen: Set[Tuple[str, str]] = set()
    for name, node in _visible_schema_nodes(bundle):
        for key, spec in (node.get("properties") or {}).items():
            if key in _SYSTEM_KEYS or not isinstance(spec, dict) or spec.get("readOnly") is not True:
                continue
            label = _label(spec) or key
            if (key, label) in seen:
                continue
            seen.add((key, label))
            c = _comment(spec)
            how = ("it is computed (autocalculate), so drop readOnly" if c.get("autocalculate") else
                   "use $comment.hidden if the policy fills it, or drop readOnly if the user does")
            out.append(LintFinding(
                rule="H016", severity="high", target=bundle.name, location=f"{name}.{key}",
                message=f"'{label[:60]}' is readOnly, so Guardian renders it neither on the form nor "
                        f"on the document; {how}",
                evidence=f"{key}: readOnly true, type {spec.get('type') or ('$ref' if spec.get('$ref') else '?')}",
                data={"schema": name, "key": key, "label": label},
            ))
    return out


def _has_number(num: str, label: str) -> bool:
    """Does a label show section number `num` (at its start, or after a ' / ' or '|' join)?"""
    return re.search(r"(?:^|/|\|)\s*" + re.escape(num) + r"(?!\.?\d)", label or "") is not None


def rule_h017(bundle: Bundle) -> List[LintFinding]:
    """Numbered headings whose number no value field in the same schema carries."""
    out: List[LintFinding] = []
    seen: Set[Tuple[str, str]] = set()
    for name, node in _visible_schema_nodes(bundle):
        props = node.get("properties") or {}
        values = [_label(s) for k, s in props.items()
                  if k not in _SYSTEM_KEYS and isinstance(s, dict) and s.get("type") != "null"]
        for key, spec in props.items():
            if not isinstance(spec, dict) or spec.get("type") != "null":
                continue
            heading = _label(spec)
            m = _SECTION_NO.match(heading)
            if not m or any(_has_number(m.group(1), v) for v in values):
                continue
            if (m.group(1), heading) in seen:
                continue
            seen.add((m.group(1), heading))
            out.append(LintFinding(
                rule="H017", severity="medium", target=bundle.name, location=f"{name}.{key}",
                message=f"section {m.group(1)} is numbered only on a heading; the submitted document "
                        f"will not show it",
                evidence=heading[:90],
                data={"schema": name, "key": key, "number": m.group(1)},
            ))
    return out


_INSTRUCTION = re.compile(r"\b(Provide|Describe|Include|Indicate|Explain|Upload|Attach|Justify|Demonstrate|"
                          r"Specify|List|Identify|Note|See|Refer|Where|If (?:yes|no|applicable))\b")


def merged_help(label: str) -> Optional[str]:
    """The instruction text folded into a label, or None.

    Two shapes: a short label line followed by instructions on
    the next line (or after ' | '), and a question followed by instructions after its '?'.
    The rest must read as instructions, so a long question alone does not count."""
    label = (label or "").strip()
    parts = re.split(r"\s*(?:\n| \| )\s*", label, maxsplit=1)
    if len(parts) == 2 and len(parts[0]) <= 120 and len(parts[1]) >= 80 and _INSTRUCTION.search(parts[1]):
        return parts[1]
    m = re.search(r"\?\s+(?=[A-Z(])", label)
    if m and m.start() <= 200 and len(label) - m.end() >= 80 and _INSTRUCTION.search(label[m.end():]):
        return label[m.end():]
    return None


def rule_h018(bundle: Bundle) -> List[LintFinding]:
    """Labels that carry their help text, reported once per schema."""
    by_schema: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    seen: Set[str] = set()
    for name, node in _visible_schema_nodes(bundle):
        props = node.get("properties") or {}
        for key, spec in props.items():
            if key in _SYSTEM_KEYS or not isinstance(spec, dict) or spec.get("type") == "null":
                continue
            if key + "_help" in props:
                continue
            label = _label(spec)
            if label in seen or not merged_help(label):
                continue
            seen.add(label)
            by_schema[name].append((key, label))
    out: List[LintFinding] = []
    for name, rows in sorted(by_schema.items()):
        key, label = rows[0]
        out.append(LintFinding(
            rule="H018", severity="low", target=bundle.name, location=f"{name}.{key}",
            message=f"{len(rows)} label(s) carry their help text; move it to a Help Text field above the field",
            evidence=label[:120].replace("\n", " | "),
            data={"schema": name, "keys": [k for k, _ in rows]},
        ))
    return out


def resolve_field(bundle: Bundle, iri: str, dotted: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """A document path's definition, and whether every step of it is always present.

    A step is not always present when it is outside its parent's `required`, or when it
    belongs to a condition branch (allOf then/else), which Guardian omits when the
    condition does not hold. Array indexes are skipped."""
    path = re.sub(r"^document\.credentialSubject\.(?:\d+\.)?", "", dotted or "")
    segs = [s for s in path.split(".") if s and not s.isdigit()]
    node = bundle.schemas.get(iri)
    if not node:
        return None, False
    defs: Dict[str, Any] = dict(node.get("$defs") or {})
    spec: Optional[Dict[str, Any]] = None
    always = True
    for seg in segs:
        if not isinstance(node, dict):
            return None, False
        branch = {}
        for cond in node.get("allOf") or []:
            for part in ("then", "else"):
                branch.update(((cond.get(part) or {}).get("properties") or {}))
        props = node.get("properties") or {}
        spec = props.get(seg) or branch.get(seg)
        if not isinstance(spec, dict):
            return None, False
        if seg in branch or seg not in (node.get("required") or []):
            always = False
        target = spec.get("items") if spec.get("type") == "array" else spec
        ref = (target or {}).get("$ref") or spec.get("$ref")
        if ref:
            node = defs.get(ref) or bundle.schemas.get(ref)
            if isinstance(node, dict):
                defs.update(node.get("$defs") or {})
        else:
            node = target if isinstance(target, dict) and target.get("properties") else None
    return spec, always


def _free_text(spec: Optional[Dict[str, Any]]) -> bool:
    """A string field whose value can reach 100 characters (no enum, format or short maxLength)."""
    if not isinstance(spec, dict) or spec.get("type") != "string":
        return False
    if spec.get("enum") or spec.get("format") or spec.get("pattern"):
        return False
    limit = spec.get("maxLength")
    return not (isinstance(limit, int) and limit < 100)


def rule_h019(bundle: Bundle) -> List[LintFinding]:
    """sourceValidations that refuse valid documents: long-text filters, `in` on optional fields."""
    out: List[LintFinding] = []
    for blk in bundle.blocks:
        if blk.get("blockType") != "documentValidatorBlock":
            continue
        tag = blk.get("tag") or blk.get("id") or "documentValidatorBlock"
        own = blk.get("schema") or ""
        for sv in blk.get("sourceValidations") or []:
            src = sv.get("schema") or ""
            for flt in sv.get("filters") or []:
                spec, _ = resolve_field(bundle, src, flt.get("field") or "")
                if _free_text(spec):
                    out.append(LintFinding(
                        rule="H019", severity="high", target=bundle.name, location=f"{tag}:filter",
                        message=f"filters source documents on free text '{flt.get('field')}'; Guardian's "
                                f"field cache drops text of 100+ characters, so a long value matches "
                                f"nothing and every document is refused",
                        evidence=f"{flt.get('field')} {flt.get('type')} {flt.get('value')}",
                        data={"block": tag, "field": flt.get("field"), "kind": "filter-free-text"},
                    ))
            for cond in sv.get("conditions") or []:
                if cond.get("type") not in ("in", "not_in"):
                    continue
                sides = [(own if cond.get("fieldSource", "document") == "document" else src, cond.get("field"))]
                if cond.get("valueSource") in ("document", "source"):
                    sides.append((own if cond["valueSource"] == "document" else src, cond.get("value")))
                optional = [f for iri, f in sides if isinstance(f, str) and not resolve_field(bundle, iri, f)[1]]
                if optional:
                    out.append(LintFinding(
                        rule="H019", severity="high", target=bundle.name, location=f"{tag}:{cond.get('field')}",
                        message=f"`{cond.get('type')}` on a field that can be absent ({', '.join(optional)}); on "
                                f"Guardian 3.7.1-rc both sides absent fails ('Value null is not in [null]'). "
                                f"Use `equal`, which passes when both are absent",
                        evidence=json.dumps({k: cond.get(k) for k in ("field", "type", "value", "valueSource")})[:200],
                        data={"block": tag, "field": cond.get("field"), "kind": "in-optional"},
                    ))
    return out


_MR_NAME = re.compile(r"monitoring", re.I)
_PD_NAME = re.compile(r"project description|\bPDD?\b|project design", re.I)


def rule_h020(bundle: Bundle) -> List[LintFinding]:
    """A monitoring-report request with no source validation against a project description."""
    requested = {blk.get("schema") for blk in bundle.blocks
                 if blk.get("blockType") == "requestVcDocumentBlock" and blk.get("schema")}

    def name(iri: str) -> str:
        return bundle.schema_meta.get(iri, {}).get("name", "")

    mrs = sorted(i for i in requested if _MR_NAME.search(name(i)))
    pds = {i for i in requested if _PD_NAME.search(name(i)) and not _MR_NAME.search(name(i))}
    if not mrs or not pds:
        return []
    checked = {(blk.get("schema"), sv.get("schema")) for blk in bundle.blocks
               if blk.get("blockType") == "documentValidatorBlock"
               for sv in blk.get("sourceValidations") or []}
    out: List[LintFinding] = []
    for mr in mrs:
        if any((mr, pd) in checked for pd in pds):
            continue
        tags = [blk.get("tag") for blk in bundle.blocks
                if blk.get("blockType") == "requestVcDocumentBlock" and blk.get("schema") == mr]
        out.append(LintFinding(
            rule="H020", severity="medium", target=bundle.name, location=", ".join(t for t in tags if t),
            message=f"'{name(mr)}' is accepted without comparing it to its project description "
                    f"('{', '.join(sorted(name(p) for p in pds))}')",
            evidence="no documentValidatorBlock with sourceValidations from this schema to a description",
            data={"schema": mr, "descriptions": sorted(pds)},
        ))
    return out


_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")


def rule_h021(bundle: Bundle, documents: Optional[List[Dict[str, Any]]] = None) -> List[LintFinding]:
    """Strings shaped like ISO dates that name a day that does not exist."""
    out: List[LintFinding] = []

    def walk(node: Any, path: str, label: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else k, label)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]", label)
        elif isinstance(node, str):
            m = _ISO_DATE.match(node)
            if not m:
                return
            try:
                date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                out.append(LintFinding(
                    rule="H021", severity="high", target=bundle.name, location=f"{label}:{path}",
                    message=f"'{node}' is not a date; Guardian's format check refuses the document",
                    evidence=f"{path} = {node}",
                    data={"document": label, "path": path, "value": node},
                ))

    for rec in documents or []:
        walk({k: v for k, v in rec.items() if k != "_label"}, "", rec.get("_label") or "document")
    return out


def rule_h023(bundle: Bundle) -> List[LintFinding]:
    """A block whose children make two or more signed registry requests in one press."""
    out: List[LintFinding] = []

    def signed(blk: Dict[str, Any]) -> bool:
        return (blk.get("blockType") == "httpRequestUIAddon" and blk.get("authentication") == "bearerToken"
                and bool(blk.get("authenticationURL")) and bool(blk.get("authenticationClientId")))

    for blk in bundle.blocks:
        reqs = [c for c in blk.get("children") or [] if isinstance(c, dict) and signed(c)]
        if len(reqs) < 2:
            continue
        out.append(LintFinding(
            rule="H023", severity="medium", target=bundle.name, location=blk.get("tag") or blk.get("id") or "",
            message=f"{len(reqs)} signed requests in one Submit; Guardian opens a sign-in popup for each, and the "
                    f"browser blocks every popup after the first, so the chain stops at "
                    f"'{reqs[0].get('tag')}' unless popups are allowed",
            evidence=" -> ".join(f"{(r.get('method') or '').upper()} {r.get('tag')}" for r in reqs),
            data={"block": blk.get("tag"), "requests": [r.get("tag") for r in reqs]},
        ))
    return out

# -- shared helpers for the H rules ----------------------------------------- #

def _document_roots(bundle: Bundle) -> List[str]:
    roots = []
    for iri, doc in bundle.schemas.items():
        props = set((doc.get("properties") or {}).keys())
        marks = [p for p in props if p.endswith(("_project_description", "_monitoring_report"))]
        if len(marks) > 1 or {"otherJsonContents", "calculationInputs"} <= props:
            roots.append(iri)
    return roots


def _normalise_index(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path or "")


def _walk_schema(bundle: Bundle, iri: str):
    """Yield (path, definition) over a schema tree, arrays collapsed to `[]`."""
    skip = {"@context", "type", "id", "policyId", "ref"}

    def walk(doc, prefix, defs, seen, depth):
        if depth > 14:
            return
        local = dict(defs)
        local.update(doc.get("$defs", {}) or {})
        for key, spec in (doc.get("properties") or {}).items():
            if key in skip or not isinstance(spec, dict):
                continue
            is_array = spec.get("type") == "array"
            node = (spec.get("items") or {}) if is_array else spec
            ref = node.get("$ref") or spec.get("$ref")
            path = (prefix + "." if prefix else "") + key + ("[]" if is_array else "")
            yield path, spec, node
            if ref and ref not in seen:
                sub = local.get(ref) or bundle.schemas.get(ref)
                if sub:
                    yield from walk(sub, path, local, seen | {ref}, depth + 1)

    yield from walk(bundle.schemas.get(iri) or {}, "", {}, {iri}, 0)


def _schema_paths(bundle: Bundle, iri: str) -> Set[str]:
    return {p for p, _, _ in _walk_schema(bundle, iri)}


def _schema_labels(bundle: Bundle, iri: str) -> Dict[str, str]:
    out = {}
    for path, spec, node in _walk_schema(bundle, iri):
        out[path] = spec.get("description") or node.get("description") or ""
    return out


def lint_bundle(bundle: Bundle, documents: Optional[List[Dict[str, Any]]] = None,
                required_max: Optional[float] = None) -> List[LintFinding]:
    findings: List[LintFinding] = []
    findings += rule_u001(bundle)
    findings += rule_c001(bundle)
    findings += rule_f001_f002_f003_l001(bundle)
    findings += rule_f004(bundle)
    findings += rule_e001(bundle)
    findings += rule_s001(bundle)
    findings += rule_a001(bundle)
    findings += rule_r001(bundle, documents)
    findings += rule_p001(bundle)
    findings += rule_x001(bundle, documents)
    findings += rule_k001(bundle)
    findings += rule_z001(bundle)
    findings += rule_b001(bundle)
    findings += rule_m001(bundle)
    findings += rule_v001(bundle)
    findings += rule_d001(bundle)
    findings += rule_n001(bundle)
    findings += rule_bp001(bundle)
    findings += rule_bp002(bundle)
    findings += rule_bp003(bundle)
    findings += rule_bp004(bundle)
    findings += rule_bp005(bundle)
    findings += rule_bp006(bundle)
    findings += rule_bp007(bundle)
    findings += rule_h001(bundle)
    findings += rule_h002(bundle)
    findings += rule_h003(bundle)
    findings += rule_h004(bundle)
    findings += rule_h005(bundle)
    findings += rule_h006(bundle)
    findings += rule_h007(bundle)
    findings += rule_h010(bundle)
    findings += rule_h011(bundle, required_max)
    findings += rule_h012(bundle)
    findings += rule_h013(bundle)
    findings += rule_h014(bundle)
    findings += rule_h015(bundle)
    findings += rule_h016(bundle)
    findings += rule_h017(bundle)
    findings += rule_h018(bundle)
    findings += rule_h019(bundle)
    findings += rule_h020(bundle)
    findings += rule_h021(bundle, documents)
    findings += rule_h023(bundle)
    return findings


def run(paths: List[str], out_path: Optional[str] = None, documents_map: Optional[Dict[str, Any]] = None,
        required_max: Optional[float] = None) -> LintReport:
    started = time.time()
    report = LintReport(generated_at=now_iso())
    rules = {r.id: LintRule(**{**r.__dict__, "count": 0}) for r in RULES}

    for p in paths:
        bundle = Bundle(p)
        # A bundle that loaded nothing is not a clean bundle. Saying "0 findings"
        # for a path that does not exist, or holds no policy, reports an empty
        # answer as a pass.
        if not bundle.blocks and not bundle.schemas:
            why = ("path does not exist" if not os.path.exists(bundle.source)
                   else "no policy.json and no schemas/")
            raise SystemExit(f"dgz lint: {p}: {why} (resolved to {bundle.source})")
        docs = (documents_map or {}).get(bundle.name)
        findings = lint_bundle(bundle, docs, required_max)
        for f in findings:
            rules[f.rule].count += 1
        report.findings.extend(findings)
        report.targets.append(
            {
                "name": bundle.name,
                "title": bundle.title(),
                "path": os.path.relpath(bundle.source),
                "blocks": len(bundle.blocks),
                "schemas": len(bundle.schemas),
                "findings": len(findings),
                "critical": sum(1 for f in findings if f.severity == "critical"),
            }
        )

    report.rules = list(rules.values())
    by_sev: Dict[str, int] = defaultdict(int)
    for f in report.findings:
        by_sev[f.severity] += 1
    report.summary = {
        "targets": len(report.targets),
        "findings": len(report.findings),
        "by_severity": dict(by_sev),
        "rules_fired": sum(1 for r in report.rules if r.count),
        "rules_total": len(report.rules),
        "duration_ms": int((time.time() - started) * 1000),
    }
    if out_path:
        write_json(out_path, report)
    return report
