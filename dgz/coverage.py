"""S2 Coverage gate.

The gate that makes everything downstream checkable. `harvest` says what the
document contains; this module asks whether each of those things reached the
registry, and turns every miss into a typed gap.

Matching is token overlap, not substring, because the registry paraphrases.
The score for every decision is written into the report so a reader can
recompute it.

Counts here are checkable against the PDF by hand, which is the point.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Tuple

from .contracts import (
    CoverageItem,
    CoverageReport,
    Gap,
    Package,
    Provenance,
    Stage,
    now_iso,
    read_yaml,
    write_json,
)
from .harvest import (
    _truncate,
    harvest_conditions,
    harvest_equations,
    harvest_parameters,
    numbering_holes,
    similarity,
)
from .ingest import load_markdown

MATCH_THRESHOLD = 0.45


def _prov(rec: Dict[str, Any], doc: str) -> Provenance:
    return Provenance(
        doc=rec.get("doc") or doc,
        page=rec.get("page"),
        section=rec.get("section", ""),
        snippet=(rec.get("snippet") or rec.get("text") or "")[:240],
    )


def _best(text: str, candidates: List[Tuple[str, str]]) -> Tuple[float, str]:
    """Return (score, id) of the best-matching registry record."""
    best_score, best_id = 0.0, ""
    for cid, blob in candidates:
        s = similarity(text, blob)
        if s > best_score:
            best_score, best_id = s, cid
    return best_score, best_id


_CLAUSE_FIELD = re.compile(r'"(?:cond|grp)_(\d+(?:_\d+)+)"')
_CLAUSE_LEAD = re.compile(r"^\s*(\d+(?:\.\d+){1,3})\b")


def policy_clause_bindings(*roots: str) -> set:
    """Clause numbers a policy binds by field name, e.g. `cond_3_2_7_1` -> "3.2.7.1".

    A policy that names its applicability fields after the clause they enforce is
    stating the binding far more precisely than prose similarity can measure. Read
    it directly rather than scoring word overlap against the clause text, which
    scores near zero against a field called `cond_3_2_7_1` and reports a bound
    condition as unenforced.
    """
    found: set = set()
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for fn in files:
                if not fn.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(dirpath, fn), encoding="utf-8") as fh:
                        blob = fh.read()
                except OSError:
                    continue
                for hit in _CLAUSE_FIELD.findall(blob):
                    found.add(hit.replace("_", "."))
    return found


def _clause_number(text: str) -> str:
    m = _CLAUSE_LEAD.match(text or "")
    return m.group(1) if m else ""


def run(
    pkg: Package,
    min_equation_coverage: float = 0.9,
    min_parameter_coverage: float = 0.9,
    min_condition_coverage: float = 0.8,
) -> Stage:
    started = time.time()
    doc_id, markdown, offsets = load_markdown(pkg, role="methodology")
    index = json.load(open(pkg.path("parsed", "index.json"), encoding="utf-8"))
    sections = [s for s in index.get("sections", []) if s.get("doc") == doc_id]

    equations = read_yaml(pkg.equations_file())
    parameters = read_yaml(pkg.parameters_file())
    applicability = read_yaml(pkg.applicability_file())
    switches = read_yaml(pkg.switches_file())

    src_equations = harvest_equations(markdown, doc_id, offsets)
    src_parameters = harvest_parameters(markdown, doc_id, offsets)
    src_conditions = harvest_conditions(markdown, doc_id, offsets, sections)

    items: List[CoverageItem] = []
    gaps: List[Gap] = []

    def add_gap(kind: str, title: str, detail: str, severity: str, prov: Provenance) -> None:
        gaps.append(
            Gap(
                id=f"GAP-{len(gaps) + 1:03d}",
                kind=kind,
                title=title,
                detail=detail,
                severity=severity,
                provenance=prov,
            )
        )

    # ---- equations: exact on the printed number ---------------------------
    reg_by_number: Dict[str, Dict[str, Any]] = {}
    for e in equations:
        num = str(e.get("number") or "").strip().lower()
        if num:
            reg_by_number.setdefault(num, e)

    for rec in src_equations:
        num = rec["number"]
        hit = reg_by_number.get(num.lower())
        prov = _prov(rec, doc_id)
        label = _truncate(rec["latex"] or rec["snippet"], 150)
        if hit:
            items.append(
                CoverageItem(
                    kind="equation",
                    ref=f"Eq. {num}",
                    label=label,
                    status="mapped",
                    target=f"registry/equations.yaml#{hit.get('id')}",
                    provenance=prov,
                    note="matched on printed equation number",
                )
            )
        else:
            items.append(
                CoverageItem(
                    kind="equation",
                    ref=f"Eq. {num}",
                    label=label,
                    status="gap",
                    provenance=prov,
                    note=f"Printed {rec['mentions']} time(s); "
                    + ("display math present" if rec["has_math"] else "no display math survived parsing"),
                )
            )
            add_gap(
                "unmapped-equation",
                f"Eq. {num} is printed in the methodology and absent from the registry",
                (
                    f"Cited {rec['mentions']} time(s), first on page {rec['page']}. "
                    + (f"Source LaTeX: {rec['latex'][:200]}" if rec["latex"] else
                       "The parser did not recover display math at this label, so the equation body needs a human read.")
                ),
                "critical",
                prov,
            )

    # ---- equations the parse lost: holes in the printed numbering -----------
    # Without an LLM pass marker drops some labels with their formulas. The
    # numbering says they exist; the neighbouring labels say where, so the agent
    # can render those pages and read the equation off the image.
    for hole in numbering_holes(src_equations):
        num = hole["number"]
        hit = reg_by_number.get(num)
        pages = sorted({p for p in (hole["after_page"], hole["before_page"]) if p is not None})
        where = f"between Eq. {hole['after']} and Eq. {hole['before']}" + (
            f" (page {pages[0]})" if len(pages) == 1 else f" (pages {pages[0]}-{pages[-1]})" if pages else "")
        prov = _prov({"doc": hole["doc"], "page": hole["after_page"], "snippet": f"Eq. {num} {where}"}, doc_id)
        if hit:
            items.append(CoverageItem(kind="equation", ref=f"Eq. {num}", label=f"label lost by the parser, {where}",
                                      status="mapped", target=f"registry/equations.yaml#{hit.get('id')}",
                                      provenance=prov, note="the parse lost its label; the registry entry was read from the page"))
            continue
        items.append(CoverageItem(kind="equation", ref=f"Eq. {num}", label=f"label lost by the parser, {where}",
                                  status="gap", provenance=prov, note="missing from the parse and from the registry"))
        render = f"dgz render {pkg.id} --page {pages[0]}" + (f" --context {pages[-1] - pages[0]}" if len(pages) > 1 else "") if pages else ""
        add_gap(
            "unparsed-equation",
            f"Eq. {num} is in the printed numbering but the parse lost it",
            f"Its label is missing {where}. "
            + (f"Render those pages (`{render}`) and read the equation off the image into the registry." if render
               else "Read it from the PDF into the registry."),
            "high",
            prov,
        )

    # ---- parameters: code, then symbol, then name -------------------------
    reg_param_blobs = [
        (
            p.get("id", ""),
            " ".join(
                str(p.get(f) or "")
                for f in ("id", "symbol", "name", "normative_ref", "notes")
            ),
        )
        for p in parameters
    ]
    reg_codes = {
        re.sub(r"[^a-z0-9]+", "", str(p.get("normative_ref") or "").lower()) for p in parameters
    }
    reg_codes |= {re.sub(r"[^a-z0-9]+", "", str(p.get("id") or "").lower()) for p in parameters}

    for rec in src_parameters:
        prov = _prov(rec, doc_id)
        code_key = re.sub(r"[^a-z0-9]+", "", rec["code"].lower())
        blob = f"{rec['code']} {rec['name']} {rec['description']}"
        score, target = _best(blob, reg_param_blobs)
        code_hit = any(code_key and code_key in rc for rc in reg_codes if rc)
        matched = code_hit or score >= MATCH_THRESHOLD
        if matched:
            items.append(
                CoverageItem(
                    kind="parameter",
                    ref=f"{rec['code']}: {_truncate(rec['name'], 70)}",
                    label=rec["unit"] or "",
                    status="mapped",
                    target=f"registry/parameters.yaml#{target}" if target else "registry/parameters.yaml",
                    provenance=prov,
                    note="code match" if code_hit else f"token overlap {score:.2f}",
                )
            )
        else:
            items.append(
                CoverageItem(
                    kind="parameter",
                    ref=f"{rec['code']}: {_truncate(rec['name'], 70)}",
                    label=rec["unit"] or "",
                    status="gap",
                    provenance=prov,
                    note=f"best registry overlap {score:.2f}, below {MATCH_THRESHOLD}",
                )
            )
            add_gap(
                "missing-parameter",
                f"{rec['code']} ({_truncate(rec['name'], 70)}) has no registry entry",
                f"Declared in a Data/parameter block on page {rec['page']}. "
                f"Unit as printed: {rec['unit'] or 'none given'}. "
                f"Closest registry entry scored {score:.2f}.",
                "high",
                prov,
            )

    # ---- applicability ----------------------------------------------------
    reg_cond_blobs = [
        (c.get("id", ""), f"{c.get('statement','')} {c.get('notes','')}") for c in applicability
    ]
    bound_clauses = policy_clause_bindings(pkg.path("policy"), pkg.path("bundle"))
    for rec in src_conditions:
        prov = _prov(rec, doc_id)
        score, target = _best(rec["text"], reg_cond_blobs)
        clause = _clause_number(rec["text"]) or _clause_number(rec.get("section", ""))
        if clause and clause in bound_clauses:
            # The policy names a field after this clause. That is a stated binding,
            # and it outranks any word-overlap score.
            items.append(
                CoverageItem(
                    kind="applicability",
                    ref=_truncate(rec["text"], 110),
                    label=rec.get("section", "")[:60],
                    status="mapped",
                    target=f"policy#cond_{clause.replace('.', '_')}",
                    provenance=prov,
                    note=f"clause {clause} bound by field name",
                )
            )
        elif score >= MATCH_THRESHOLD:
            items.append(
                CoverageItem(
                    kind="applicability",
                    ref=_truncate(rec["text"], 110),
                    label=rec.get("section", "")[:60],
                    status="mapped",
                    target=f"registry/applicability.yaml#{target}",
                    provenance=prov,
                    note=f"token overlap {score:.2f}",
                )
            )
        else:
            items.append(
                CoverageItem(
                    kind="applicability",
                    ref=_truncate(rec["text"], 110),
                    label=rec.get("section", "")[:60],
                    status="gap",
                    provenance=prov,
                    note=f"best registry overlap {score:.2f}, below {MATCH_THRESHOLD}",
                )
            )
            add_gap(
                "unenforced-condition",
                f"Applicability clause not captured: {_truncate(rec['text'], 90)}",
                f"Under '{rec.get('section','')}', page {rec['page']}. "
                f"Closest registry entry scored {score:.2f}.",
                "high",
                prov,
            )

    # ---- enforcement: capture is not the same as enforcement --------------
    unenforced = [c for c in applicability if (c.get("enforced_by") or "unenforced") == "unenforced"]
    if unenforced:
        add_gap(
            "unenforced-condition",
            f"{len(unenforced)} captured conditions have no enforcement target",
            "Each is in registry/applicability.yaml with enforced_by 'unenforced'. "
            "A schema field, a switch or a calculation guard has to claim it before publish.",
            "medium",
            Provenance(doc=doc_id),
        )

    # ---- switches ---------------------------------------------------------
    for s in switches:
        if not s.get("options"):
            add_gap(
                "ambiguous-clause",
                f"Switch {s.get('id')} carries no options",
                "A switch with no options cannot select an equation path.",
                "medium",
                Provenance(doc=doc_id),
            )

    # ---- units on what the document itself printed ------------------------
    unit_missing = [r for r in src_parameters if not r["unit"]]
    for r in unit_missing:
        add_gap(
            "unit-missing",
            f"{r['code']} is printed without a data unit",
            f"{_truncate(r['name'], 120)}. The methodology's own parameter block leaves the unit row empty.",
            "medium",
            _prov(r, doc_id),
        )

    def bucket(kind: str) -> Dict[str, int]:
        rows = [i for i in items if i.kind == kind]
        return {
            "found": len(rows),
            "mapped": sum(1 for i in rows if i.status == "mapped"),
            "gapped": sum(1 for i in rows if i.status == "gap"),
        }

    totals = {
        "equations": bucket("equation"),
        "parameters": bucket("parameter"),
        "applicability": bucket("applicability"),
        "registry": {
            "equations": len(equations),
            "parameters": len(parameters),
            "applicability": len(applicability),
            "switches": len(switches),
        },
        "source": {
            "equations_with_math": sum(1 for r in src_equations if r["has_math"]),
            "parameters_with_unit": sum(1 for r in src_parameters if r["unit"]),
        },
    }

    def ratio(b: Dict[str, int]) -> float:
        return (b["mapped"] / b["found"]) if b["found"] else 1.0

    eq_ratio = ratio(totals["equations"])
    pa_ratio = ratio(totals["parameters"])
    co_ratio = ratio(totals["applicability"])

    status = "pass"
    if eq_ratio < min_equation_coverage or pa_ratio < min_parameter_coverage:
        status = "fail"
    elif co_ratio < min_condition_coverage:
        status = "warn"

    report = CoverageReport(
        package=pkg.id,
        generated_at=now_iso(),
        totals=totals,
        items=items,
        thresholds={
            "match_threshold": MATCH_THRESHOLD,
            "min_equation_coverage": min_equation_coverage,
            "min_parameter_coverage": min_parameter_coverage,
            "min_condition_coverage": min_condition_coverage,
            "equation_coverage": round(eq_ratio, 4),
            "parameter_coverage": round(pa_ratio, 4),
            "condition_coverage": round(co_ratio, 4),
        },
        status=status,
    )
    write_json(pkg.report_file("coverage.json"), report)
    _merge_gaps(pkg, gaps)

    headline = (
        f"{totals['equations']['mapped']} of {totals['equations']['found']} equations, "
        f"{totals['parameters']['mapped']} of {totals['parameters']['found']} parameters, "
        f"{totals['applicability']['mapped']} of {totals['applicability']['found']} conditions mapped"
    )
    return Stage(
        id="S2",
        name="Coverage gate",
        mode="deterministic",
        status=status,
        headline=headline,
        metrics={
            "equation_coverage": round(eq_ratio, 4),
            "parameter_coverage": round(pa_ratio, 4),
            "condition_coverage": round(co_ratio, 4),
            "equations_found": totals["equations"]["found"],
            "equations_mapped": totals["equations"]["mapped"],
            "parameters_found": totals["parameters"]["found"],
            "parameters_mapped": totals["parameters"]["mapped"],
            "conditions_found": totals["applicability"]["found"],
            "conditions_mapped": totals["applicability"]["mapped"],
            "gaps_raised": len(gaps),
        },
        artefacts=["reports/coverage.json", "reports/gaps.json"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G2-COVERAGE",
    )


def _merge_gaps(pkg: Package, gaps: List[Gap]) -> None:
    """Fold new gaps into the register, keeping human resolutions intact."""
    path = pkg.report_file("gaps.json")
    prior: List[Dict[str, Any]] = []
    if os.path.exists(path):
        try:
            prior = (json.load(open(path, encoding="utf-8")) or {}).get("gaps", [])
        except (json.JSONDecodeError, OSError):
            prior = []

    def key(g: Dict[str, Any]) -> Tuple[str, str]:
        return (g.get("kind", ""), (g.get("title") or "")[:120])

    merged: List[Dict[str, Any]] = []
    seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for g in prior:
        seen[key(g)] = g
        merged.append(g)

    for g in gaps:
        plain = json.loads(json.dumps(g, default=lambda o: o.__dict__))
        k = key(plain)
        if k in seen:
            continue
        plain["id"] = f"GAP-{len(merged) + 1:03d}"
        merged.append(plain)
        seen[k] = plain

    for i, g in enumerate(merged, 1):
        g["id"] = f"GAP-{i:03d}"

    by_kind: Dict[str, int] = {}
    by_sev: Dict[str, int] = {}
    for g in merged:
        by_kind[g.get("kind", "?")] = by_kind.get(g.get("kind", "?"), 0) + 1
        by_sev[g.get("severity", "?")] = by_sev.get(g.get("severity", "?"), 0) + 1

    write_json(
        path,
        {
            "schema_version": "1.0",
            "package": pkg.id,
            "generated_at": now_iso(),
            "gaps": merged,
            "summary": {
                "total": len(merged),
                "open": sum(1 for g in merged if g.get("status", "open") == "open"),
                "resolved": sum(1 for g in merged if g.get("status") == "resolved"),
                "by_kind": by_kind,
                "by_severity": by_sev,
            },
        },
    )
