"""S1 Extract.

Reads the parsed methodology and writes the four registry files. Runs as a
fan-out over document sections, then a merge, then a self-check pass that
looks for equations the first pass referenced but never defined.

Every record carries provenance. A record the model cannot anchor to a page is
downgraded to a gap rather than written to the registry, because an unanchored
number is a number nobody can check.
"""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from .config import setting
from .contracts import (
    ApplicabilityCondition,
    Equation,
    Gap,
    Package,
    Parameter,
    Provenance,
    Stage,
    Switch,
    now_iso,
    read_yaml,
    write_json,
    write_yaml,
)
from .harvest import harvest_equations, harvest_parameters
from .ingest import load_markdown, page_at
from .llm import Client, LLMError, client as default_client

CHUNK_TARGET = 22000
CHUNK_MAX = 30000
MAX_WORKERS = 6

SYSTEM = """You extract the machine-readable skeleton of a carbon crediting methodology.

You are given one slice of a methodology document. Return JSON only.

Rules that matter more than completeness:
- Never invent a value, unit, symbol or equation number that is not in the text.
- Quote `snippet` verbatim from the slice, 10 to 200 characters, so a reader can
  find it. If you cannot quote it, do not emit the record.
- Units are as the document writes them (tCO2e/yr, TJ/tonne, kWh, MJ/kg, %, dimensionless).
  If the document gives no unit for a numeric quantity, set unit to "" and say so in notes.
- Equation `statement` is the equation as written, in plain text or LaTeX. Keep subscripts.
- `id` values are lowercase kebab or snake, stable, derived from the symbol or number.

Return this exact shape:
{
  "equations": [{
    "id": "eq-1", "number": "1", "name": "", "statement": "", "latex": "",
    "inputs": ["symbol_or_param_id"], "output": "symbol_or_param_id",
    "applies_when": [], "normative_ref": "", "snippet": "", "notes": ""
  }],
  "parameters": [{
    "id": "", "name": "", "symbol": "", "unit": "",
    "kind": "monitored|default|fixed|calculated|input",
    "index": [], "normative_ref": "", "value": null, "snippet": "", "notes": ""
  }],
  "applicability": [{
    "id": "", "statement": "", "kind": "eligibility|scope|exclusion",
    "snippet": "", "notes": ""
  }],
  "switches": [{
    "id": "", "name": "", "options": [], "affects_equations": [],
    "snippet": "", "notes": ""
  }]
}

Definitions for `kind` on parameters:
- monitored: measured during the crediting period and reported per period
- default: a value the standard supplies, overridable with justification
- fixed: a constant the methodology fixes (GWP, 44/12, a cap)
- calculated: produced by one of the equations
- input: chosen or declared once at project design

Emit an empty list rather than a guess. Precision beats recall here; a later
pass looks for what is missing."""

REPAIR_SYSTEM = """You audit an extracted methodology registry for holes.

You are given: the list of equation ids and outputs already extracted, the list
of parameter ids already extracted, and the symbols that equations consume but
that no parameter or equation defines.

For each undefined symbol, decide from the supplied source excerpts whether it
is (a) a parameter the extractor missed, (b) an alias of an existing id, or
(c) genuinely undefined in the document. Return JSON only:

{
  "recovered_parameters": [{"id":"","name":"","symbol":"","unit":"","kind":"","normative_ref":"","snippet":"","notes":""}],
  "aliases": [{"symbol":"","maps_to":""}],
  "undefined": [{"symbol":"","note":""}]
}

Never invent a unit. If the excerpt does not give one, leave unit empty and note it."""


def chunk_markdown(markdown: str) -> List[Tuple[int, str]]:
    """Split on headings, packing to roughly CHUNK_TARGET characters.

    Returns (absolute_offset, text) so provenance survives the split.
    """
    heads = [m.start() for m in re.finditer(r"^#{1,6}\s+", markdown, re.M)]
    bounds = sorted(set([0] + heads + [len(markdown)]))
    blocks = [(bounds[i], markdown[bounds[i] : bounds[i + 1]]) for i in range(len(bounds) - 1)]

    chunks: List[Tuple[int, str]] = []
    cur_start: Optional[int] = None
    cur: List[str] = []
    size = 0
    for start, body in blocks:
        if size and size + len(body) > CHUNK_TARGET:
            chunks.append((cur_start or 0, "".join(cur)))
            cur, size, cur_start = [], 0, None
        if cur_start is None:
            cur_start = start
        # A single oversized block gets hard-split.
        while len(body) > CHUNK_MAX:
            head, body = body[:CHUNK_MAX], body[CHUNK_MAX:]
            chunks.append((cur_start, "".join(cur) + head))
            cur, size, cur_start = [], 0, start
        cur.append(body)
        size += len(body)
    if cur:
        chunks.append((cur_start or 0, "".join(cur)))
    return [c for c in chunks if c[1].strip()]


@lru_cache(maxsize=8)
def _collapsed(text: str) -> Tuple[str, Tuple[int, ...]]:
    """Whitespace-collapsed text, plus a map from collapsed index to raw index.

    The map is the point. Collapsing alone would let a snippet be *found* but
    not *placed*, and a provenance record whose page number is a guess is worse
    than no record at all.
    """
    out: List[str] = []
    index: List[int] = []
    prev_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            out.append(" ")
            prev_space = True
        else:
            out.append(ch)
            prev_space = False
        index.append(i)
    return "".join(out), tuple(index)


def _anchor(
    snippet: str, markdown: str, chunk_offset: int, chunk_text: str, doc: str, offsets, section: str = ""
) -> Optional[Provenance]:
    """Locate a quoted snippet and turn it into a page anchor.

    Two passes, and the second is not a loosening of the first. An exact
    substring match is tried first. Failing that, the snippet and the document
    are both collapsed to single spaces and matched again: same characters, same
    order, only the run-lengths of whitespace differ. A model that reflows a
    quote out of a markdown table has still quoted it.

    What is deliberately *not* done is fuzzy or semantic matching. The anchor is
    the whole provenance guarantee — it is what lets a registry entry be checked
    against the page it claims to come from — so a snippet that is a paraphrase
    must fail, and the record must be dropped rather than anchored to whatever
    it most resembles.
    """
    if not snippet:
        return None
    probe = snippet.strip()

    def at(pos: int) -> Provenance:
        return Provenance(doc=doc, page=page_at(offsets, pos), section=section, snippet=probe[:240])

    for cand in (probe, probe[:80]):
        if not cand:
            continue
        local = chunk_text.find(cand)
        if local >= 0:
            return at(chunk_offset + local)
        glob = markdown.find(cand)
        if glob >= 0:
            return at(glob)

    # Whitespace-insensitive. Previously the needle was collapsed and the
    # haystack was not, so this pass could only match text that already happened
    # to be single-spaced — which is to say it almost never fired.
    needle = re.sub(r"\s+", " ", probe).strip()
    if not needle:
        return None
    for hay, base in ((chunk_text, chunk_offset), (markdown, 0)):
        flat, index = _collapsed(hay)
        for width in (len(needle), 80, 50):
            cand = needle[:width]
            # Below this a match stops being evidence and starts being a
            # coincidence: 50 characters of methodology prose is distinctive,
            # 15 is not.
            if len(cand) < 30:
                break
            j = flat.find(cand)
            if j >= 0:
                return at(base + index[j])
    return None


# The ceiling on one slice's answer. It was 14000, set when the model behind
# this did not think: a dense slice of MECD v2.0 produced 8243 tokens of JSON
# and 5743 of reasoning, which together cleared it and truncated the answer.
# Reasoning is drawn from the same budget, so this has to cover both — and
# clearing it is an error rather than a short answer, so an ungenerous number
# costs a whole run.
def slice_tokens() -> int:
    """DGZ_SLICE_TOKENS, read at call time so a .dgz.env in the working directory counts."""
    raw = setting("DGZ_SLICE_TOKENS")
    try:
        return int(raw) if raw else 32000
    except ValueError:
        raise SystemExit(f"dgz extract: DGZ_SLICE_TOKENS={raw!r} is not an integer")


def _first_reason(errors: List[str], width: int = 160) -> str:
    """The first slice error, trimmed to fit on the summary line."""
    if not errors:
        return "no reason recorded"
    reason = " ".join(str(errors[0]).split())
    return reason if len(reason) <= width else reason[: width - 1] + "…"


def _section_for(offset: int, sections: List[Dict[str, Any]]) -> str:
    title = ""
    for s in sections:
        if s.get("offset", 0) <= offset:
            title = s.get("title", "")
        else:
            break
    return title


def _norm_id(raw: str, fallback: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", (raw or "").strip()).strip("_").lower()
    return s or fallback


def _extract_chunk(cli: Client, idx: int, offset: int, text: str) -> Dict[str, Any]:
    user = (
        f"Slice {idx + 1}. Extract from the text below.\n\n"
        f"-----\n{text}\n-----"
    )
    try:
        data = cli.json(SYSTEM, user, max_tokens=slice_tokens())
    except LLMError as exc:
        return {"_error": str(exc), "_offset": offset, "_idx": idx}
    data["_offset"] = offset
    data["_idx"] = idx
    data["_text"] = text
    return data


EXPLAIN_SYSTEM = """You name the parts of equations that were pulled verbatim from a methodology.

You are given equations already located in the document, each with its printed
number and, where the parser recovered it, its LaTeX body. You are also given
the parameter ids already in the registry.

For each equation return its human name, the parameter ids or symbols it
consumes, the single quantity it produces, and any switch options that gate it.
Use ids from the supplied parameter list wherever the symbol matches one.
Do not restate the LaTeX and do not invent equations that are not listed.

Return JSON only:
{"equations":[{"number":"","name":"","inputs":[],"output":"","applies_when":[],"notes":""}]}"""


def _seed_from_harvest(
    cli: Client,
    equations: Dict[str, Equation],
    parameters: Dict[str, Parameter],
    markdown: str,
    doc_id: str,
    offsets,
    sections: List[Dict[str, Any]],
    gaps: List[Gap],
) -> Dict[str, int]:
    """Overlay the document's own equation labels and parameter tables."""
    src_eq = harvest_equations(markdown, doc_id, offsets)
    src_pa = harvest_parameters(markdown, doc_id, offsets)

    by_number = {str(e.number).strip().lower(): e for e in equations.values() if e.number}
    added_eq = 0
    for rec in src_eq:
        num = rec["number"]
        prov = Provenance(
            doc=doc_id,
            page=rec["page"],
            section=_section_for(rec["offset"], sections),
            snippet=(rec["snippet"] or rec["latex"])[:240],
        )
        target = by_number.get(num.lower())
        if target is None:
            eid = f"eq_{re.sub(r'[^0-9a-z]', '', num.lower())}"
            while eid in equations:
                eid += "_x"
            target = Equation(id=eid, number=num, provenance=prov)
            equations[eid] = target
            by_number[num.lower()] = target
            added_eq += 1
        # The printed page and body are authoritative.
        target.provenance = prov
        if rec["latex"]:
            target.latex = rec["latex"]
            if not target.statement:
                target.statement = rec["latex"]
        elif not target.statement:
            gaps.append(
                Gap(
                    id=f"GAP-{len(gaps) + 1:03d}",
                    kind="ambiguous-clause",
                    title=f"Eq. {num} has a label but no recoverable body",
                    detail="The parser found the equation number but no display math at that "
                    "position, so the equation body needs a human read against the PDF.",
                    severity="high",
                    provenance=prov,
                )
            )

    added_pa = 0
    existing_refs = {
        re.sub(r"[^a-z0-9]+", "", str(p.normative_ref or "").lower()) for p in parameters.values()
    }
    for rec in src_pa:
        code_key = re.sub(r"[^a-z0-9]+", "", rec["code"].lower())
        if code_key and code_key in existing_refs:
            continue
        pid = _norm_id(rec["code"], f"param_{len(parameters) + 1}")
        while pid in parameters:
            pid += "_x"
        kind = "monitored" if rec["monitored"] else ("default" if rec["monitored"] is False else "input")
        parameters[pid] = Parameter(
            id=pid,
            name=rec["name"][:200],
            symbol="",
            unit=rec["unit"],
            kind=kind,
            normative_ref=rec["code"],
            provenance=Provenance(
                doc=doc_id,
                page=rec["page"],
                section=_section_for(rec["offset"], sections),
                snippet=rec["snippet"][:240],
            ),
            notes=rec["description"][:240],
        )
        added_pa += 1

    # One targeted pass to name the equations located but not yet described.
    unnamed = [e for e in equations.values() if e.number and (not e.name or not e.output)]
    if unnamed:
        payload = {
            "equations": [
                {"number": e.number, "latex": e.latex[:400], "context": e.provenance.snippet[:200]}
                for e in unnamed[:60]
            ],
            "parameter_ids": sorted(parameters)[:400],
        }
        try:
            data = cli.json(EXPLAIN_SYSTEM, json.dumps(payload, indent=1), max_tokens=14000)
            by_num = {str(e.number).strip().lower(): e for e in equations.values() if e.number}
            for rec in data.get("equations") or []:
                target = by_num.get(str(rec.get("number") or "").strip().lower())
                if not target:
                    continue
                target.name = target.name or (rec.get("name") or "").strip()
                target.output = target.output or str(rec.get("output") or "")
                if not target.inputs:
                    target.inputs = [str(x) for x in (rec.get("inputs") or []) if x]
                if not target.applies_when:
                    target.applies_when = [str(x) for x in (rec.get("applies_when") or []) if x]
                if rec.get("notes") and not target.notes:
                    target.notes = str(rec["notes"])[:300]
        except LLMError:
            pass

    return {"equations_added": added_eq, "parameters_added": added_pa}


def cached_stage(pkg: Package) -> Optional[Stage]:
    """Rebuild the stage record from a previous extraction, if one is current.

    Extraction is the one stage that costs real money and real minutes, so a
    run that changes nothing upstream should not pay for it twice. The cache is
    invalid as soon as the parsed source is newer than the registry.
    """
    log_path = pkg.path("registry", "extraction-log.json")
    equations_path = pkg.equations_file()
    if not (os.path.exists(log_path) and os.path.exists(equations_path)):
        return None

    # Invalidate on the parsed source, not on parsed/index.json: ingest rewrites
    # the index on every run even when the markdown is untouched, so keying off
    # it would mean the cache never hit.
    registry_mtime = os.path.getmtime(equations_path)
    for root, _dirs, files in os.walk(pkg.parsed):
        for name in files:
            if name.endswith(".md") and os.path.getmtime(os.path.join(root, name)) > registry_mtime:
                return None

    try:
        log = json.load(open(log_path, encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    counts = {
        "equations": len(read_yaml(pkg.equations_file())),
        "parameters": len(read_yaml(pkg.parameters_file())),
        "applicability": len(read_yaml(pkg.applicability_file())),
        "switches": len(read_yaml(pkg.switches_file())),
    }
    if not counts["equations"]:
        return None

    return Stage(
        id="S1",
        name="Extract",
        mode="agent",
        status="pass",
        headline=(
            f"{counts['equations']} equations, {counts['parameters']} parameters, "
            f"{counts['applicability']} conditions, {counts['switches']} switches"
        ),
        metrics={
            **counts,
            "slices": log.get("slices", 0),
            "slice_errors": len(log.get("slice_errors") or []),
            "unanchored_dropped": log.get("unanchored_records_dropped", 0),
            "recovered_by_self_check": (log.get("self_check") or {}).get("recovered_parameters", 0),
            "llm_calls": (log.get("model") or {}).get("calls", 0),
            "reused": True,
        },
        artefacts=[
            "registry/parameters.yaml",
            "registry/equations.yaml",
            "registry/applicability.yaml",
            "registry/switches.yaml",
            "registry/extraction-log.json",
        ],
        duration_ms=0,
        gate="G1-PROVENANCE",
    )


def _registry_exists(pkg: Package) -> bool:
    """True when a previous run left a registry worth protecting."""
    return any(
        os.path.exists(f)
        for f in (
            pkg.equations_file(),
            pkg.parameters_file(),
            pkg.applicability_file(),
            pkg.switches_file(),
        )
    )


def run(pkg: Package, cli: Optional[Client] = None, limit: int = 0, force: bool = False,
        refresh: bool = False, model: Optional[str] = None,
        allow_partial: bool = False, provider: Optional[str] = None) -> Stage:
    started = time.time()
    if not force:
        cached = cached_stage(pkg)
        if cached is not None:
            return cached
    cli = cli or default_client(refresh=refresh, deployment=model, provider=provider)
    doc_id, markdown, offsets = load_markdown(pkg, role="methodology")
    index = json.load(open(pkg.path("parsed", "index.json"), encoding="utf-8"))
    sections = [s for s in index.get("sections", []) if s.get("doc") == doc_id]

    chunks = chunk_markdown(markdown)
    if limit:
        chunks = chunks[:limit]

    results: List[Dict[str, Any]] = []
    errors: List[str] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {
            pool.submit(_extract_chunk, cli, i, off, txt): i for i, (off, txt) in enumerate(chunks)
        }
        for fut in as_completed(futs):
            out = fut.result()
            if out.get("_error"):
                errors.append(f"slice {out['_idx'] + 1}: {out['_error']}")
            else:
                results.append(out)
    results.sort(key=lambda r: r["_idx"])

    equations: Dict[str, Equation] = {}
    parameters: Dict[str, Parameter] = {}
    applicability: Dict[str, ApplicabilityCondition] = {}
    switches: Dict[str, Switch] = {}
    gaps: List[Gap] = []
    unanchored = 0

    def anchor_of(rec: Dict[str, Any], chunk: Dict[str, Any]) -> Optional[Provenance]:
        sect = _section_for(chunk["_offset"], sections)
        return _anchor(
            rec.get("snippet", ""), markdown, chunk["_offset"], chunk["_text"], doc_id, offsets, sect
        )

    for chunk in results:
        for rec in chunk.get("equations") or []:
            prov = anchor_of(rec, chunk)
            num = str(rec.get("number") or "").strip()
            eid = _norm_id(rec.get("id") or (f"eq_{num}" if num else ""), f"eq_{len(equations) + 1}")
            if not prov:
                unanchored += 1
                gaps.append(
                    Gap(
                        id=f"GAP-{len(gaps) + 1:03d}",
                        kind="missing-provenance",
                        title=f"Equation {num or eid} could not be anchored to a page",
                        detail="The extractor returned this equation without a quotable source snippet, so it was not written to the registry.",
                        severity="high",
                    )
                )
                continue
            if eid in equations:
                continue
            equations[eid] = Equation(
                id=eid,
                number=num,
                name=(rec.get("name") or "").strip(),
                statement=(rec.get("statement") or "").strip(),
                latex=(rec.get("latex") or "").strip(),
                inputs=[str(x) for x in (rec.get("inputs") or []) if x],
                output=str(rec.get("output") or ""),
                calc_fn="",
                applies_when=[str(x) for x in (rec.get("applies_when") or []) if x],
                normative_ref=(rec.get("normative_ref") or "").strip(),
                provenance=prov,
                notes=(rec.get("notes") or "").strip(),
            )

        for rec in chunk.get("parameters") or []:
            prov = anchor_of(rec, chunk)
            pid = _norm_id(rec.get("id") or rec.get("symbol") or "", f"param_{len(parameters) + 1}")
            if not prov:
                unanchored += 1
                continue
            if pid in parameters:
                existing = parameters[pid]
                if not existing.unit and rec.get("unit"):
                    existing.unit = str(rec["unit"]).strip()
                continue
            kind = (rec.get("kind") or "input").strip().lower()
            parameters[pid] = Parameter(
                id=pid,
                name=(rec.get("name") or "").strip(),
                symbol=(rec.get("symbol") or "").strip(),
                unit=(rec.get("unit") or "").strip(),
                kind=kind if kind in ("monitored", "default", "fixed", "calculated", "input") else "input",
                index=[str(x) for x in (rec.get("index") or []) if x],
                normative_ref=(rec.get("normative_ref") or "").strip(),
                provenance=prov,
                value=rec.get("value") if isinstance(rec.get("value"), (int, float)) else None,
                notes=(rec.get("notes") or "").strip(),
            )

        for rec in chunk.get("applicability") or []:
            prov = anchor_of(rec, chunk)
            aid = _norm_id(rec.get("id") or "", f"ap_{len(applicability) + 1}")
            if not prov or aid in applicability:
                continue
            kind = (rec.get("kind") or "eligibility").strip().lower()
            applicability[aid] = ApplicabilityCondition(
                id=aid,
                statement=(rec.get("statement") or "").strip(),
                kind=kind if kind in ("eligibility", "scope", "exclusion") else "eligibility",
                enforced_by="unenforced",
                provenance=prov,
                notes=(rec.get("notes") or "").strip(),
            )

        for rec in chunk.get("switches") or []:
            prov = anchor_of(rec, chunk)
            sid = _norm_id(rec.get("id") or rec.get("name") or "", f"switch_{len(switches) + 1}")
            if not prov:
                continue
            if sid in switches:
                for o in rec.get("options") or []:
                    if o not in switches[sid].options:
                        switches[sid].options.append(str(o))
                continue
            switches[sid] = Switch(
                id=sid,
                name=(rec.get("name") or "").strip(),
                options=[str(o) for o in (rec.get("options") or []) if o],
                affects_equations=[str(e) for e in (rec.get("affects_equations") or []) if e],
                provenance=prov,
                notes=(rec.get("notes") or "").strip(),
            )

    # ---- seed from the deterministic harvest ------------------------------
    # The document prints its own equation numbers and parameter blocks. Those
    # are facts, not inferences, so they overrule anything the model returned
    # and they fill in whatever it missed.
    seeded = _seed_from_harvest(
        cli, equations, parameters, markdown, doc_id, offsets, sections, gaps
    )

    # ---- self-check: symbols consumed but never defined -------------------
    defined = set(parameters) | {e.output for e in equations.values() if e.output}
    defined |= {p.symbol.lower() for p in parameters.values() if p.symbol}
    consumed: Dict[str, List[str]] = {}
    for eq in equations.values():
        for sym in eq.inputs:
            key = _norm_id(sym, sym)
            if key in defined or sym.lower() in defined:
                continue
            consumed.setdefault(sym, []).append(eq.id)

    recovered = 0
    aliases: Dict[str, str] = {}
    if consumed:
        excerpts = []
        for sym in list(consumed)[:80]:
            m = re.search(re.escape(sym[:40]), markdown, re.I)
            if m:
                excerpts.append(f"[{sym}] ...{markdown[max(0, m.start() - 260): m.start() + 320]}...")
        payload = {
            "equation_outputs": sorted({e.output for e in equations.values() if e.output})[:200],
            "parameter_ids": sorted(parameters)[:400],
            "undefined_symbols": sorted(consumed)[:80],
        }
        try:
            fix = cli.json(
                REPAIR_SYSTEM,
                json.dumps(payload, indent=1) + "\n\nSOURCE EXCERPTS:\n" + "\n\n".join(excerpts[:60]),
                max_tokens=12000,
            )
        except LLMError as exc:
            errors.append(f"repair pass: {exc}")
            fix = {}

        for rec in fix.get("recovered_parameters") or []:
            prov = _anchor(rec.get("snippet", ""), markdown, 0, markdown, doc_id, offsets)
            pid = _norm_id(rec.get("id") or rec.get("symbol") or "", "")
            if not pid or pid in parameters or not prov:
                continue
            kind = (rec.get("kind") or "input").strip().lower()
            parameters[pid] = Parameter(
                id=pid,
                name=(rec.get("name") or "").strip(),
                symbol=(rec.get("symbol") or "").strip(),
                unit=(rec.get("unit") or "").strip(),
                kind=kind if kind in ("monitored", "default", "fixed", "calculated", "input") else "input",
                normative_ref=(rec.get("normative_ref") or "").strip(),
                provenance=prov,
                notes=(rec.get("notes") or "recovered by self-check pass").strip(),
            )
            recovered += 1

        for rec in fix.get("aliases") or []:
            if rec.get("symbol") and rec.get("maps_to"):
                aliases[str(rec["symbol"])] = str(rec["maps_to"])

        for rec in fix.get("undefined") or []:
            sym = str(rec.get("symbol") or "")
            if not sym:
                continue
            gaps.append(
                Gap(
                    id=f"GAP-{len(gaps) + 1:03d}",
                    kind="missing-parameter",
                    title=f"Symbol {sym} is consumed by an equation but never defined",
                    detail=(rec.get("note") or "").strip()
                    + f" Used by: {', '.join(consumed.get(sym, [])[:6])}",
                    severity="high",
                )
            )

    # Parameters with no unit are a gap in a domain measured in tonnes.
    for p in parameters.values():
        if p.kind in ("monitored", "default", "fixed", "calculated") and not p.unit:
            gaps.append(
                Gap(
                    id=f"GAP-{len(gaps) + 1:03d}",
                    kind="unit-missing",
                    title=f"Parameter {p.symbol or p.id} carries no unit",
                    detail=f"{p.name}. Declared kind {p.kind}. The source text gives no unit at the cited location.",
                    severity="medium",
                    provenance=p.provenance,
                )
            )

    # A failed slice is a hole in the registry, not a smaller registry. Writing a
    # partial result over a complete one is how one rejected request turned a
    # 30/179/145 registry into 29/21/0 while still reporting `warn`. The previous
    # registry is left exactly as it was, so nothing downstream is handed a
    # quietly worse input than it already had.
    # `--limit` truncates the slice list, so a limited run succeeds cleanly and
    # still describes only part of the document. Same degradation as a failed
    # slice, without the error to notice it by.
    partial = bool(errors) or bool(limit)
    if partial and not allow_partial and _registry_exists(pkg):
        return Stage(
            id="S1",
            name="Extract",
            mode="agent",
            status="fail",
            # The reason belongs on the line a person actually reads. Without it
            # the run says only that something failed, and a token ceiling looks
            # exactly like a network blip — one you fix by changing a setting,
            # the other by re-running.
            headline=(
                f"{len(errors)} of {len(chunks)} slices failed; registry left unchanged"
                f": {_first_reason(errors)}"
                if errors
                else f"limited to {len(chunks)} slice(s); registry left unchanged"
            ),
            metrics={
                "slices": len(chunks),
                "slice_errors": len(errors),
                "errors": errors[:4],
                "would_have_written": {
                    "equations": len(equations),
                    "parameters": len(parameters),
                    "applicability": len(applicability),
                    "switches": len(switches),
                },
                "hint": "fix the cause and re-run, or pass --allow-partial to overwrite",
            },
            artefacts=[],
            duration_ms=int((time.time() - started) * 1000),
            gate="G1-PROVENANCE",
        )

    header = (
        f"Generated by dgz extract from {doc_id}. Do not hand-edit ids.\n"
        f"Every record carries the page it came from."
    )
    write_yaml(pkg.parameters_file(), list(parameters.values()), header)
    write_yaml(pkg.equations_file(), list(equations.values()), header)
    write_yaml(pkg.applicability_file(), list(applicability.values()), header)
    write_yaml(pkg.switches_file(), list(switches.values()), header)
    # The gaps raised here (unanchored records, equation labels with no body,
    # symbols nothing defines, quantities with no unit) belong in the same
    # register the coverage gate writes, where a human resolves them.
    from .coverage import _merge_gaps

    _merge_gaps(pkg, gaps)
    write_json(
        pkg.path("registry", "extraction-log.json"),
        {
            "generated_at": now_iso(),
            "document": doc_id,
            "gaps_raised": len(gaps),
            "slices": len(chunks),
            "slice_errors": errors,
            "unanchored_records_dropped": unanchored,
            "harvest_seed": seeded,
            "self_check": {
                "undefined_symbols": len(consumed),
                "recovered_parameters": recovered,
                "aliases": aliases,
            },
            "model": {"deployment": cli.deployment, **cli.usage()},
        },
    )

    status = "fail" if not equations else ("warn" if errors else "pass")
    return Stage(
        id="S1",
        name="Extract",
        mode="agent",
        status=status,
        headline=(
            f"{len(equations)} equations, {len(parameters)} parameters, "
            f"{len(applicability)} conditions, {len(switches)} switches"
        ),
        metrics={
            "equations": len(equations),
            "parameters": len(parameters),
            "applicability": len(applicability),
            "switches": len(switches),
            "slices": len(chunks),
            "slice_errors": len(errors),
            "unanchored_dropped": unanchored,
            "recovered_by_self_check": recovered,
            "gaps_raised": len(gaps),
            "llm_calls": cli.usage()["calls"],
            "cache_hits": cli.usage()["cache_hits"],
        },
        artefacts=[
            "registry/parameters.yaml",
            "registry/equations.yaml",
            "registry/applicability.yaml",
            "registry/switches.yaml",
            "registry/extraction-log.json",
        ],
        duration_ms=int((time.time() - started) * 1000),
        gate="G1-PROVENANCE",
    )
