"""Offline schema trees, and the difference between two bundles.

A reviewer reads a Guardian policy as a form. Nothing else in the toolchain shows
the form: lint reads rules, hub reads a payload. Dumping a document's schema tree
from two builds and diffing them answers a question review feedback often turns
on: did this section change between the build that was reviewed and this one?

    dgz tree <bundle> "VCS Project Description" [--depth 6] [--leaves]
    dgz tree --diff <bundleA> <bundleB> --root "VCS Project Description"

The tree is printed in the order Guardian's form renders it (see
lint.rendered_order), not in declaration order, because that is what a reviewer
sees and what H010 checks.
"""

from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List

from .lint import Bundle, _comment, rendered_order

_CELL = re.compile(r"^\s*[A-Z]{1,2}\d{1,4}\s*$")
_SKIP = {"@context", "type", "id", "policyId", "ref", "guardianVersion"}


def find_root(bundle: Bundle, root: str) -> List[str]:
    """IRIs whose schema name (or IRI) is `root`."""
    hits = [iri for iri, meta in bundle.schema_meta.items() if meta.get("name") == root]
    if not hits and root in bundle.schemas:
        hits = [root]
    return hits


def _label(spec: Dict[str, Any]) -> str:
    title = spec.get("title") or ""
    desc = spec.get("description") or ""
    if not title or _CELL.match(str(title)):
        text = desc or title
    else:
        text = title if not desc or desc == title else desc
    return re.sub(r"\s+", " ", str(text)).strip()


def entries(bundle: Bundle, iri: str, max_depth: int = 6, leaves: bool = True) -> List[Dict[str, Any]]:
    """One entry per field, depth-first in rendered order."""
    out: List[Dict[str, Any]] = []

    def walk(doc: Dict[str, Any], defs: Dict[str, Any], seen: frozenset, depth: int, prefix: str) -> None:
        local = dict(defs)
        local.update(doc.get("$defs") or {})
        props = doc.get("properties") or {}
        req = set(doc.get("required") or [])
        for key in rendered_order(doc):
            spec = props.get(key)
            if key in _SKIP or not isinstance(spec, dict):
                continue
            is_array = spec.get("type") == "array"
            node = (spec.get("items") or {}) if is_array else spec
            ref = node.get("$ref") or spec.get("$ref")
            path = (prefix + "." if prefix else "") + key + ("[]" if is_array else "")
            c = _comment(spec)
            entry = {
                "path": path, "key": key, "depth": depth, "label": _label(spec),
                "kind": "section" if ref else "field", "array": is_array,
                "type": (node.get("type") or "") if not ref else "",
                "format": node.get("format") or "", "customType": c.get("customType") or "",
                "required": key in req, "hidden": bool(c.get("hidden")),
                "readOnly": bool(spec.get("readOnly")), "autocalculate": bool(c.get("autocalculate")),
                "orderPosition": c.get("orderPosition"),
                "schema": bundle.schema_meta.get(ref, {}).get("name", "") if ref else "",
            }
            if ref or leaves:
                out.append(entry)
            if ref and ref not in seen and depth + 1 < max_depth:
                sub = local.get(ref) or bundle.schemas.get(ref)
                if sub:
                    walk(sub, local, seen | {ref}, depth + 1, path)

    walk(bundle.schemas.get(iri) or {}, {}, frozenset({iri}), 0, "")
    return out


def render(rows: List[Dict[str, Any]]) -> List[str]:
    lines = []
    for e in rows:
        flags = "".join([" *" if e["required"] else "", " (hidden)" if e["hidden"] else "",
                         " (read-only)" if e["readOnly"] else "", " (auto)" if e["autocalculate"] else ""])
        if e["kind"] == "section":
            mark = "[]" if e["array"] else "▸ "
            lines.append(f"{'  ' * e['depth']}{mark}{e['label']}   ({e['key']}){flags}")
        else:
            t = ("array<" + e["type"] + ">") if e["array"] else e["type"]
            extra = " ".join(x for x in (e["format"], e["customType"]) if x)
            lines.append(f"{'  ' * e['depth']}- {e['label'][:110]}   [{e['key']}: {t}{(' ' + extra) if extra else ''}]{flags}")
    return lines


def diff(a: Bundle, b: Bundle, root: str, max_depth: int = 8) -> Dict[str, Any]:
    """Path-level difference of one root schema between two bundles."""
    ra, rb = find_root(a, root), find_root(b, root)
    if not ra or not rb:
        missing = [n for n, r in ((a.name, ra), (b.name, rb)) if not r]
        raise LookupError(f"no schema named {root!r} in {', '.join(missing)}")
    ea = {e["path"]: e for e in entries(a, ra[0], max_depth)}
    eb = {e["path"]: e for e in entries(b, rb[0], max_depth)}
    watched = ("label", "type", "format", "customType", "required", "hidden", "readOnly",
               "autocalculate", "orderPosition", "array")
    changed = []
    for p in sorted(set(ea) & set(eb)):
        d = {k: (ea[p][k], eb[p][k]) for k in watched if ea[p][k] != eb[p][k]}
        if d:
            changed.append({"path": p, "changes": d})
    # where the trees differ, and where they do not, by top-level section
    by_section: Dict[str, Dict[str, int]] = {}
    for p in set(ea) | set(eb):
        top = p.split(".")[0]
        row = by_section.setdefault(top, {"added": 0, "removed": 0, "changed": 0, "same": 0})
        if p not in ea:
            row["added"] += 1
        elif p not in eb:
            row["removed"] += 1
    for c in changed:
        by_section[c["path"].split(".")[0]]["changed"] += 1
    for top, row in by_section.items():
        row["same"] = sum(1 for p in set(ea) & set(eb) if p.split(".")[0] == top) - row["changed"]
    return {
        "root": root, "a": a.name, "b": b.name,
        "added": sorted(set(eb) - set(ea)), "removed": sorted(set(ea) - set(eb)), "changed": changed,
        "by_section": by_section,
        "unified": list(difflib.unified_diff(render(list(ea.values())), render(list(eb.values())),
                                             fromfile=a.name, tofile=b.name, lineterm="", n=1)),
    }
