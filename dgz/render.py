"""Render a methodology page as an image, so an equation can be *looked at*.

Why this exists
---------------
Every text extractor flattens mathematics. `pdftotext`, marker, PyMuPDF — all of
them turn a two-dimensional fraction into a line, and the thing they lose first is
scope: how far the fraction bar extends, whether a divisor sits under the whole
summation or only under one term, which subscript belongs to which symbol.

That loss is silent and it looks like ambiguity in the methodology. In the
extracted text of MECD v2.0 it is unclear whether Eq. 1's division by η sits
inside or outside the sum. The PDF draws one fraction bar across the whole
summation and answers it plainly.

**So: when an equation is confusing, render the page and read it. Do not reason
about the extracted text, and never raise an ambiguity with a standards body
before looking at how it is drawn.** A parser's mistake is the digitiser's to
find.

    dgz render mecd-v2.0 --equation 1
    dgz render mecd-v2.0 --section 7.3.7.2
    dgz render mecd-v2.0 --page 29 --dpi 200

Needs `pdftoppm`, from poppler, installed separately (docs/getting-started.md).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from .contracts import Package


class RenderError(Exception):
    pass


def _index(pkg: Package) -> dict:
    path = pkg.path("parsed", "index.json")
    if not os.path.exists(path):
        raise RenderError("no parsed/index.json; run `dgz ingest` first")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _source_pdf(pkg: Package, index: dict, doc_id: Optional[str]) -> Tuple[str, str]:
    """Resolve a document id to its PDF on disk, defaulting to the methodology."""
    docs = index.get("documents") or []
    if not docs:
        raise RenderError("parsed/index.json lists no documents")
    if doc_id:
        match = [d for d in docs if d.get("id") == doc_id]
        if not match:
            raise RenderError(
                "no document %r; have: %s" % (doc_id, ", ".join(d.get("id", "?") for d in docs))
            )
        doc = match[0]
    else:
        doc = next((d for d in docs if d.get("role") == "methodology"), docs[0])
    path = pkg.path("source", doc.get("file") or "")
    if not os.path.exists(path):
        raise RenderError("source file missing: %s" % path)
    return doc.get("id", "?"), path


_ANCHOR = re.compile(r"<[^>]+>")


def _page_base(index: dict) -> int:
    """0 if the index numbers pages from zero, 1 if from one.

    Detected rather than assumed — the ingest stage's markdown converter counts
    from zero, and an off-by-one here renders the wrong page silently, which is
    the failure this whole module exists to avoid.
    """
    pages = [int(s["page"]) for s in (index.get("sections") or []) if s.get("page") is not None]
    return 0 if pages and min(pages) == 0 else 1


def _clause_pages(index: dict) -> Dict[str, int]:
    """Clause number -> first page, with anchors and separators stripped."""
    out: Dict[str, int] = {}
    for s in index.get("sections") or []:
        title = _ANCHOR.sub("", str(s.get("title") or "")).strip()
        num = re.match(r"(\d+(?:\.\d+)*)\s*[|.\s]", title)
        if not num or s.get("page") is None:
            continue
        clause, page = num.group(1), int(s["page"])
        if clause not in out or page < out[clause]:
            out[clause] = page
    return out


def _page_of_section(index: dict, section: str) -> Optional[int]:
    """Page for a clause, falling back to its nearest containing heading.

    Not every clause is a heading in the parsed outline — `7.3.7.2` may live under
    the `7.3.7` heading — so walk up the numbering until something is found. The
    caller renders with a page either side, because the clause can start below the
    heading's page break.
    """
    clauses = _clause_pages(index)
    parts = section.strip().rstrip(".").split(".")
    while parts:
        hit = clauses.get(".".join(parts))
        if hit is not None:
            return hit
        parts.pop()
    return None


def _equation_location(pkg: Package, number: str) -> Tuple[Optional[int], Optional[str], str]:
    """(page, section, name) for an equation number, from the extract registry."""
    path = pkg.path("registry", "equations.yaml")
    if not os.path.exists(path):
        return None, None, ""
    try:
        import yaml
    except ImportError:
        return None, None, ""
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or []
    items = data.get("equations", data) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    for eq in items:
        if str(eq.get("number") or "").strip().lstrip("Eq.").strip() != str(number):
            continue
        prov = eq.get("provenance") or {}
        return prov.get("page"), eq.get("normative_ref"), eq.get("name") or ""
    return None, None, ""


def _registry_doc(pkg: Package) -> Optional[str]:
    """The document id the equation registry was extracted from, if it records one."""
    path = pkg.path("registry", "equations.yaml")
    if not os.path.exists(path):
        return None
    try:
        import yaml
    except ImportError:
        return None
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or []
    items = data.get("equations", data) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    for eq in items:
        doc = ((eq.get("provenance") or {}).get("doc"))
        if doc:
            return str(doc)
    return None


def render_pages(pdf: str, pages: List[int], out_dir: str, dpi: int = 160) -> List[str]:
    if not shutil.which("pdftoppm"):
        raise RenderError("pdftoppm not found; install poppler")
    os.makedirs(out_dir, exist_ok=True)
    written: List[str] = []
    for page in pages:
        prefix = os.path.join(out_dir, "page")
        subprocess.run(
            ["pdftoppm", "-f", str(page), "-l", str(page), "-r", str(dpi), "-png", pdf, prefix],
            check=True,
            capture_output=True,
        )
        # pdftoppm zero-pads the suffix to the width of the page count.
        hits = [
            os.path.join(out_dir, f)
            for f in os.listdir(out_dir)
            if re.fullmatch(r"page-0*%d\.png" % page, f)
        ]
        if not hits:
            raise RenderError("pdftoppm wrote nothing for page %d" % page)
        written.extend(sorted(hits))
    return written


def run(
    pkg: Package,
    page: Optional[int] = None,
    section: Optional[str] = None,
    equation: Optional[str] = None,
    doc_id: Optional[str] = None,
    dpi: int = 160,
    context: int = 0,
) -> Dict[str, object]:
    index = _index(pkg)
    doc, pdf = _source_pdf(pkg, index, doc_id)

    # A registry built from a different document resolves clause numbers against a
    # text that is no longer there, and answers with a confidently wrong page. The
    # provenance says which document it was built from, so ask it rather than
    # comparing timestamps — replacing a PDF in place leaves mtimes uninformative.
    stale = equation is not None and _registry_doc(pkg) not in (None, doc)

    why = ""
    base = _page_base(index)
    if page is None and equation is not None:
        found, ref, name = _equation_location(pkg, equation)
        why = "Eq. %s%s" % (equation, (": %s" % name) if name else "")
        # Prefer the clause reference over the stored page. The page is frozen at
        # extract time and goes stale the moment the source PDF is replaced —
        # silently pointing at the wrong page, which is the failure this module
        # exists to prevent. The clause is re-resolved against the current index.
        if ref:
            section = ref
        elif found is not None:
            page = found + (1 - base)
        elif not os.path.exists(pkg.path("registry", "equations.yaml")):
            raise RenderError(
                "registry/equations.yaml does not exist yet; run `dgz extract` first, "
                "or give --section or --page instead"
            )
        else:
            raise RenderError(
                "equation %r is not in registry/equations.yaml; "
                "give --section or --page instead" % equation
            )
        context = max(context, 1)
    if page is None and section is not None:
        found = _page_of_section(index, section)
        why = why or "§%s" % section
        if found is None:
            raise RenderError("no section %r in parsed/index.json" % section)
        page = found + (1 - base)
        context = max(context, 1)
    if page is None:
        raise RenderError("give one of --page, --section or --equation")

    pages = [p for p in range(page - context, page + context + 1) if p >= 1]
    out_dir = pkg.path("rendered")
    files = render_pages(pdf, pages, out_dir, dpi)
    return {"doc": doc, "pdf": pdf, "pages": pages, "files": files, "why": why,
            "stale_registry": stale}
