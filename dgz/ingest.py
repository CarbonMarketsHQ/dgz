"""S0 Ingest.

The only things a user supplies are a methodology PDF, the tool PDFs it cites,
and (if the standard published one) a calculation workbook. This stage turns
those into text with page anchors, and reads the methodology closely enough to
list the tools it depends on so the operator knows what else to fetch.

Outputs
    parsed/<doc>/<doc>.md          marker markdown
    parsed/<doc>/<doc>_meta.json   marker page + polygon metadata
    parsed/index.json              section index, page anchors, doc inventory
    parsed/tools.json              referenced tools discovered in the text
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from .contracts import Package, Stage, now_iso, write_json
from .config import setting
from .llm import gemini_key

PDF_EXT = (".pdf",)
SHEET_EXT = (".xlsx", ".xlsm", ".xls")
DOC_EXT = (".docx",)

# Patterns for the tool and module references methodologies use. Kept broad on
# purpose: a missed tool is a silent hole in the calculation graph.
TOOL_PATTERNS = (
    r"\b(?:CDM\s+)?(?:Methodological\s+)?Tool\s+(\d{1,2})\b",
    r"\bAR[-\s]?(?:AM[-\s]?)?TOOL[-\s]?(\d{1,2})\b",
    r"\bTOOL[-\s]?(\d{1,2})\b",
    r"\bVMD\s?0*(\d{3,4})\b",
    r"\bVT\s?0*(\d{3,4})\b",
    r"\bAMS[-\s]?[IVX]+\.[A-Z]\b",
    r"\bACM\s?0*(\d{3,4})\b",
    r"\bGS4GG\b[^\n]{0,80}",
    r"\b(?:Annex|Appendix)\s+\d+[^\n]{0,60}(?:Tool|Methodology|Guideline)",
)

# Named guidance documents Gold Standard and Verra methodologies lean on.
NAMED_TOOL_HINTS = (
    "Water Boiling Test",
    "Kitchen Performance Test",
    "Controlled Cooking Test",
    "Fraction of Non-Renewable Biomass",
    "fNRB",
    "Downward Adjustment Factor",
    "Baseline and Monitoring Methodology",
    "Standardized Baseline",
    "Non-Permanence Risk Tool",
    "Additionality Tool",
    "Emission Factor Tool",
)


def _slug(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name))[0]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-")


def _marker_available() -> bool:
    from shutil import which

    return which("marker_single") is not None


PARSERS = ("auto", "marker", "pypdfium2")


def _parser_choice() -> str:
    """Which PDF parser to use: DGZ_PARSER, defaulting to `auto`.

    `auto` uses marker when `marker_single` is on PATH and the pypdfium2 text
    fallback otherwise. `pypdfium2` forces the fallback, which is fast and needs
    no model weights. `marker` refuses to fall back, so a run that was meant to
    get marker's equation handling cannot quietly get plain text instead.
    """
    choice = (setting("DGZ_PARSER", "auto") or "auto").strip().lower()
    if choice not in PARSERS:
        raise SystemExit(f"dgz ingest: DGZ_PARSER={choice!r}; want one of {', '.join(PARSERS)}")
    return choice


def _marker_llm_settings() -> Dict[str, Any]:
    """Whether this parse gets marker's LLM pass, and with what.

    Worth the money and the wall clock. Every text extractor flattens
    mathematics, and a flattened equation is the one parser error this project
    cannot absorb: a methodology's baseline formula read wrong becomes a
    published emission factor read wrong. marker's `--use_llm` re-reads the
    blocks its layout model is unsure about, and `--redo_inline_math` re-reads
    the equations specifically, which is the class of mistake that turns into a
    question for a standards body that its own document already answers.

    Off automatically when there is no key, and the parser record beside the
    parse says so. `DGZ_MARKER_LLM=0` turns it off deliberately.
    """
    key = gemini_key()
    if not key or (setting("DGZ_MARKER_LLM", "") or "").strip().lower() in ("0", "false", "no"):
        return {"use_llm": False, "key": None, "model": None}
    return {
        "use_llm": True,
        "key": key,
        # marker's own default is gemini-2.0-flash. It makes one call per
        # uncertain block, so this is deliberately not the pro model the
        # extraction stages use — hundreds of thinking-model calls to re-read
        # page furniture is not where the accuracy is.
        "model": setting("DGZ_MARKER_MODEL") or "gemini-3.1-flash-lite",
    }


def parse_pdf(
    pdf_path: str, out_dir: str, force: bool = False
) -> Tuple[str, Optional[str], Dict[str, Any]]:
    """Run marker on one PDF. Returns (markdown_path, meta_path, parser_used)."""
    slug = _slug(pdf_path)
    target_dir = os.path.join(out_dir, slug)
    md_path = os.path.join(target_dir, f"{slug}.md")
    meta_path = os.path.join(target_dir, f"{slug}_meta.json")
    record_path = os.path.join(target_dir, f"{slug}_parser.json")

    if os.path.exists(md_path) and not force:
        # How an existing parse was produced is a property of that parse, not of
        # this run's settings. Report what made the file on disk.
        try:
            with open(record_path, encoding="utf-8") as fh:
                used = json.load(fh)
        except (OSError, ValueError):
            used = {"parser": "unknown", "note": "parsed before the parser was recorded"}
        return md_path, meta_path if os.path.exists(meta_path) else None, used

    choice = _parser_choice()
    if choice == "marker" and not _marker_available():
        raise SystemExit(
            "dgz ingest: DGZ_PARSER=marker but marker_single is not on PATH; install marker "
            "(see docs/getting-started.md) or unset DGZ_PARSER to use the text fallback"
        )
    if choice == "pypdfium2" or not _marker_available():
        md, meta = _parse_pdf_fallback(pdf_path, target_dir, slug)
        used = {"parser": "pypdfium2", "use_llm": False}
        _write_parser_record(record_path, used)
        return md, meta, used

    llm = _marker_llm_settings()
    env = dict(os.environ)
    env.setdefault("TORCH_DEVICE", "cpu")
    env.setdefault("OMP_NUM_THREADS", "4")
    cmd = [
        "marker_single",
        pdf_path,
        "--output_dir",
        out_dir,
        "--output_format",
        "markdown",
        "--disable_image_extraction",
        "--disable_multiprocessing",
        # Page separators are the anchor every provenance claim hangs off.
        "--paginate_output",
    ]
    if llm["use_llm"]:
        # The key travels in the environment, not on the command line, where it
        # would be visible to anything that can read the process table.
        env["GOOGLE_API_KEY"] = llm["key"]
        cmd += [
            "--use_llm",
            "--format_lines",
            "--redo_inline_math",
            "--gemini_model_name",
            llm["model"],
        ]
    used = {
        "parser": "marker",
        "use_llm": bool(llm["use_llm"]),
        "model": llm["model"],
        "flags": [c for c in cmd[3:] if c.startswith("--")],
    }
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=7200)
    if not os.path.exists(md_path):
        # marker names the folder after the input stem; look for anything new.
        for cand in sorted(os.listdir(out_dir)) if os.path.isdir(out_dir) else []:
            cand_md = os.path.join(out_dir, cand, f"{cand}.md")
            if os.path.exists(cand_md) and _slug(cand) == slug:
                md_path = cand_md
                meta_path = os.path.join(out_dir, cand, f"{cand}_meta.json")
                break
    if not os.path.exists(md_path):
        raise RuntimeError(f"marker produced no markdown for {pdf_path}: {proc.stderr[-600:]}")
    _write_parser_record(os.path.join(os.path.dirname(md_path), f"{slug}_parser.json"), used)
    return md_path, meta_path if os.path.exists(meta_path) else None, used


def _write_parser_record(path: str, used: Dict[str, Any]) -> None:
    """Pin how a parse was made, beside the parse.

    A registry built from a non-LLM parse and one built from an LLM parse are
    different artefacts that look identical on disk. This is what tells them
    apart six weeks later.
    """
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({**used, "parsed_at": now_iso()}, fh, indent=1)
    except OSError:
        pass  # a record that cannot be written is not a reason to lose the parse


def _parse_pdf_fallback(pdf_path: str, target_dir: str, slug: str) -> Tuple[str, Optional[str]]:
    """Text-only extraction when marker is unavailable. Page anchors survive."""
    import pypdfium2 as pdfium

    os.makedirs(target_dir, exist_ok=True)
    md_path = os.path.join(target_dir, f"{slug}.md")
    doc = pdfium.PdfDocument(pdf_path)
    chunks = []
    for i in range(len(doc)):
        page = doc[i]
        textpage = page.get_textpage()
        # get_text_bounded() is the whole page; get_text_range() with no arguments
        # redirects to it in pypdfium2 4.x and warns.
        reader = getattr(textpage, "get_text_bounded", None) or textpage.get_text_range
        text = reader()
        chunks.append(f"\n\n{{{i}}}" + "------------------------------------------------\n\n" + text)
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("".join(chunks))
    return md_path, None


PAGE_MARK = re.compile(r"\{(\d+)\}-{10,}")


def page_map(markdown: str) -> List[Tuple[int, int]]:
    """Character offset -> page id, from marker's paginated output.

    Returns a list of (char_offset, page_id) sorted ascending. Empty when the
    markdown was not paginated.
    """
    out: List[Tuple[int, int]] = []
    for m in PAGE_MARK.finditer(markdown):
        out.append((m.start(), int(m.group(1))))
    return out


def page_at(offsets: List[Tuple[int, int]], pos: int) -> Optional[int]:
    page = None
    for off, pid in offsets:
        if off <= pos:
            page = pid
        else:
            break
    return page


HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)


def section_index(markdown: str, doc: str, offsets: List[Tuple[int, int]]) -> List[Dict[str, Any]]:
    sections = []
    for m in HEADING.finditer(markdown):
        title = re.sub(r"[*_`#]", "", m.group(2)).strip()
        if not title:
            continue
        sections.append(
            {
                "doc": doc,
                "level": len(m.group(1)),
                "title": title,
                "offset": m.start(),
                "page": page_at(offsets, m.start()),
            }
        )
    return sections


def discover_tools(markdown: str, doc: str, offsets: List[Tuple[int, int]]) -> List[Dict[str, Any]]:
    """Find every tool, module or guideline the methodology leans on."""
    hits: Dict[str, Dict[str, Any]] = {}

    def add(label: str, kind: str, pos: int, snippet: str) -> None:
        key = label.strip().lower()
        rec = hits.setdefault(
            key,
            {
                "label": label.strip(),
                "kind": kind,
                "mentions": 0,
                "first_page": page_at(offsets, pos),
                "doc": doc,
                "snippet": snippet.strip()[:240],
                "status": "not-supplied",
                "local_path": "",
            },
        )
        rec["mentions"] += 1

    for pat in TOOL_PATTERNS:
        for m in re.finditer(pat, markdown, re.I):
            ctx = markdown[max(0, m.start() - 90) : m.end() + 120].replace("\n", " ")
            add(m.group(0), "referenced-tool", m.start(), ctx)

    for hint in NAMED_TOOL_HINTS:
        for m in re.finditer(re.escape(hint), markdown, re.I):
            ctx = markdown[max(0, m.start() - 90) : m.end() + 120].replace("\n", " ")
            add(hint, "named-guidance", m.start(), ctx)
            break  # one record per named hint is enough

    return sorted(hits.values(), key=lambda r: (-r["mentions"], r["label"].lower()))


def run(pkg: Package, force: bool = False, methodology: Optional[str] = None) -> Stage:
    started = time.time()
    pkg.ensure()

    problem = check_source(pkg, methodology)
    if problem:
        raise SystemExit(f"dgz ingest: {problem}")

    docs: List[Dict[str, Any]] = []
    sections: List[Dict[str, Any]] = []
    tools: Dict[str, Dict[str, Any]] = {}
    artefacts: List[str] = []

    entries = sorted(os.listdir(pkg.source)) if os.path.isdir(pkg.source) else []
    pdfs = [e for e in entries if e.lower().endswith(PDF_EXT)]
    sheets = [e for e in entries if e.lower().endswith(SHEET_EXT)]
    word = [e for e in entries if e.lower().endswith(DOC_EXT)]

    # An explicitly named methodology sorts first, so the position-based fallback
    # in _role_for assigns it rather than whatever happens to lead alphabetically.
    if methodology and methodology in pdfs:
        pdfs = [methodology] + [n for n in pdfs if n != methodology]

    for name in pdfs:
        pdf_path = os.path.join(pkg.source, name)
        md_path, meta_path, parser_used = parse_pdf(pdf_path, pkg.parsed, force=force)
        with open(md_path, encoding="utf-8") as fh:
            markdown = fh.read()
        offsets = page_map(markdown)
        slug = _slug(name)
        toc: List[Dict[str, Any]] = []
        if meta_path and os.path.exists(meta_path):
            try:
                meta = json.load(open(meta_path, encoding="utf-8"))
                toc = meta.get("table_of_contents") or []
            except (json.JSONDecodeError, OSError):
                toc = []

        docs.append(
            {
                "id": slug,
                "file": name,
                "role": _role_for(name, len(docs)),
                "markdown": os.path.relpath(md_path, pkg.root),
                "meta": os.path.relpath(meta_path, pkg.root) if meta_path else "",
                "parser": parser_used,
                "chars": len(markdown),
                "pages": (max((p for _, p in offsets), default=-1) + 1) if offsets else len(toc and [0] or []),
                "headings": len(toc),
            }
        )
        artefacts.append(os.path.relpath(md_path, pkg.root))

        sections.extend(section_index(markdown, slug, offsets))
        for t in discover_tools(markdown, slug, offsets):
            key = t["label"].lower()
            if key in tools:
                tools[key]["mentions"] += t["mentions"]
            else:
                tools[key] = t

    # A tool PDF that is already in source/ counts as supplied.
    supplied = {_slug(n).lower() for n in pdfs}
    for t in tools.values():
        norm = re.sub(r"[^a-z0-9]+", "", t["label"].lower())
        for s in supplied:
            if norm and norm in re.sub(r"[^a-z0-9]+", "", s):
                t["status"] = "supplied"
                t["local_path"] = s
                break

    index = {
        "package": pkg.id,
        "generated_at": now_iso(),
        "documents": docs,
        "workbooks": [{"file": s, "role": "test-artifact"} for s in sheets],
        "word_documents": [{"file": w} for w in word],
        "sections": sections,
    }
    write_json(pkg.path("parsed", "index.json"), index)
    write_json(
        pkg.path("parsed", "tools.json"),
        {
            "package": pkg.id,
            "generated_at": now_iso(),
            "tools": list(tools.values()),
            "summary": {
                "referenced": len(tools),
                "supplied": sum(1 for t in tools.values() if t["status"] == "supplied"),
                "outstanding": sum(1 for t in tools.values() if t["status"] != "supplied"),
            },
        },
    )
    artefacts += ["parsed/index.json", "parsed/tools.json"]

    total_chars = sum(d["chars"] for d in docs)
    total_pages = sum(int(d.get("pages") or 0) for d in docs)
    outstanding = sum(1 for t in tools.values() if t["status"] != "supplied")
    status = "pass" if docs else "fail"

    return Stage(
        id="S0",
        name="Ingest",
        mode="deterministic",
        status=status,
        headline=(
            f"{len(docs)} documents, {total_pages} pages, {len(sections)} sections, "
            f"{len(tools)} tool references indexed"
        ),
        metrics={
            "documents": len(docs),
            "pages": total_pages,
            "characters": total_chars,
            "sections": len(sections),
            "workbooks": len(sheets),
            "tools_referenced": len(tools),
            "tools_outstanding": outstanding,
        },
        artefacts=artefacts,
        duration_ms=int((time.time() - started) * 1000),
        gate="G0-PARSE",
    )


def _role_for(name: str, position: int) -> str:
    low = name.lower()
    if any(k in low for k in ("v&v", "vandv", "verification", "validation-requirement")):
        return "verification-requirements"
    if any(k in low for k in ("tool", "annex", "module", "vmd", "guideline")):
        return "tool"
    return "methodology" if position == 0 else "supporting"


def _methodology_candidates(pdfs: List[str]) -> List[str]:
    """PDFs the keyword rules do not already classify as something else."""
    return [n for n in pdfs if _role_for(n, 0) == "methodology"]


def check_source(pkg: Package, methodology: Optional[str] = None) -> Optional[str]:
    """Refuse to guess which document is the methodology.

    The fallback rule is "first in sort order", so dropping a superseded draft
    beside the published PDF silently promoted the draft: every later stage then
    extracted from a document nobody meant to ship, and the published text was
    demoted to `supporting`. Sort order is not a decision.

    Returns an error message, or None when `source/` is unambiguous. Archives
    belong in `source-archive/`, which no stage reads.
    """
    entries = sorted(os.listdir(pkg.source)) if os.path.isdir(pkg.source) else []
    pdfs = [e for e in entries if e.lower().endswith(PDF_EXT)]
    if methodology:
        if methodology not in pdfs:
            return (
                f"--methodology-file {methodology!r} is not in source/; "
                f"have: {', '.join(pdfs) or 'nothing'}"
            )
        return None
    candidates = _methodology_candidates(pdfs)
    if len(candidates) > 1:
        return (
            "more than one document in source/ could be the methodology:\n    "
            + "\n    ".join(candidates)
            + "\n  Name one with --methodology-file <file>, or move the rest to "
            "source-archive/ (which no stage reads)."
        )
    return None


def load_markdown(pkg: Package, role: str = "methodology") -> Tuple[str, str, List[Tuple[int, int]]]:
    """Return (doc_id, markdown, page offsets) for the first doc with `role`."""
    index = json.load(open(pkg.path("parsed", "index.json"), encoding="utf-8"))
    docs = index.get("documents") or []
    chosen = next((d for d in docs if d.get("role") == role), None) or (docs[0] if docs else None)
    if not chosen:
        raise RuntimeError("No parsed documents. Run ingest first.")
    with open(pkg.path(chosen["markdown"]), encoding="utf-8") as fh:
        markdown = fh.read()
    return chosen["id"], markdown, page_map(markdown)
