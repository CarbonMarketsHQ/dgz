"""Registry template parity.

A Guardian policy that feeds a registry is only half a document schema. The
other half lives on the registry, and for Verra's Project Hub it is published,
unauthenticated, as JSON Schema:

    GET {base}/api/dmrv/template/{type}/{standard}/{methodology}

That endpoint is the ground truth for "what fields does this document have".
Nothing else is: `POST project-descriptions` takes `otherJsonContents` as an
opaque JToken and validates none of it, and `calculate-err` reads only
`calculationInputs`. A policy can therefore post a document that is 70% empty,
be accepted with a 200, return a correct ER, and still be unusable, with most
of the registry's project description fields never populated.

This module closes that loop. It fetches the template, runs the policy's own
transformation over a document in which *every* schema field is answered, and
compares the payload the registry would actually receive against the fields the
registry actually has:

    filled    the registry has this field and the policy sends a value
    empty     the registry has this field and the policy sends '' or null
    missing   the registry has this field and the policy never writes the key
    extra     the policy sends this key and the registry has no such field

Because the document is maximal, `empty` and `missing` are structural: no
amount of diligence by a project developer can fill them. That is the number
worth reporting.

Coverage is compared against a baseline policy rather than against 100%. A
registry template spans every methodology that shares its standard, so no
single methodology fills all of it -- VM0047, live on Project Hub, fills 37%.
The signal is not the absolute figure; it is the split between the shared
standard skeleton, where a cloned policy inherits its parent's coverage, and
the methodology-specific fields, which a clone leaves empty.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Set, Tuple

DEFAULT_BASE = "https://projecthub-uat.verra.org/dpm-api"

# Host name parts that mark a registry test environment. The default base is
# Verra's Project Hub UAT, which publishes templates without an account;
# production templates need a registry account.
_TEST_HOST_PARTS = {"uat", "test", "testing", "staging", "sandbox", "preprod", "qa"}


def registry_environment(base: str) -> Dict[str, Optional[str]]:
    """Classify a registry API base as a test or production environment.

    Returns `environment` ("test" or "production"), `host`, and `note`: one
    line for a person or an agent when the environment is a test one, else None.
    """
    host = (urllib.parse.urlparse(base).hostname or "").lower()
    parts = set(re.split(r"[.\-_]", host))
    if base.rstrip("/") != DEFAULT_BASE and not parts & _TEST_HOST_PARTS:
        return {"environment": "production", "host": host, "note": None}
    where = ("Verra's test Project Hub" if host == urllib.parse.urlparse(DEFAULT_BASE).hostname
             else "a registry test environment")
    note = ("The templates come from %s (%s). Production templates need a registry account. "
            "Set the production base with --base or DGZ_HUB_BASE." % (where, host))
    return {"environment": "test", "host": host, "note": note}

# Keys a synthesised document must borrow from a real fixture. These carry the
# calculation tables and period dates a transformation validates before it
# reaches any narrative field; synthesised values trip those guards and the run
# aborts before it measures anything.
GRAFT_KEYS = (
    "calculationInputs", "creditPeriod", "locations", "vmd0055ToolIO", "calculationType",
    "accountId", "projectTitle", "projectName", "projectNumber", "estimatedProjectStartDate",
    "integratedModules", "integratedTools", "integratedMethodologies", "projectType",
    "standardTemplate", "standardTemplateName", "methodologyTemplate", "methodologyTemplateTitle",
)

# Guardian runs a transformationUIAddon as
#   new Function('document','history','params', code + 'return {document,history,params}')
# and the block reads document.document.credentialSubject[0]. Reproduce that
# exactly, so a block that throws here throws in the browser too, and a crash a
# user reports can be reproduced offline.
_RUNNER = r"""
const fs = require('fs');
const code = fs.readFileSync(process.argv[2], 'utf8');
const fixture = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const inner = fixture.document && fixture.document.credentialSubject
  ? fixture.document
  : { credentialSubject: [fixture.document || fixture] };
let document = { document: inner }, history = [], params = {};
try {
  const fn = new Function('document', 'history', 'params', code + '\nreturn {document,history,params};');
  process.stdout.write(JSON.stringify(fn(document, history, params).document));
} catch (e) {
  console.error(JSON.stringify({ error: e.constructor.name + ': ' + e.message,
                                 stack: (e.stack || '').split('\n').slice(0, 4) }));
  process.exit(3);
}
"""


# --------------------------------------------------------------------------- #
# the registry side
# --------------------------------------------------------------------------- #

def fetch_template(
    kind: str,
    standard: str,
    methodology: str,
    modules: Optional[List[str]] = None,
    base: str = DEFAULT_BASE,
    cache_dir: Optional[str] = None,
    timeout: int = 60,
) -> Dict[str, Any]:
    """GET the registry's own JSON Schema for one template.

    `kind` is the registry's record type, spelled the way it spells it:
    project-description, monitoring-report, validation-report,
    verification-report. Anything else comes back 400 Invalid Record Type.
    """
    path = "/api/dmrv/template/{}/{}/{}".format(
        urllib.parse.quote(kind, safe=""),
        urllib.parse.quote(standard, safe=""),
        urllib.parse.quote(methodology, safe=""),
    )
    url = base.rstrip("/") + path
    if modules:
        url += "?" + urllib.parse.urlencode([("modules", m) for m in modules])

    stamp = re.sub(r"[^A-Za-z0-9._-]", "_", f"{kind}~{standard}~{methodology}~{'+'.join(modules or [])}")
    cached = os.path.join(cache_dir, stamp + ".json") if cache_dir else None
    if cached and os.path.exists(cached):
        with open(cached) as fh:
            return json.load(fh)

    with urllib.request.urlopen(url, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if cached:
        os.makedirs(cache_dir, exist_ok=True)
        with open(cached, "w") as fh:
            json.dump(body, fh)
    return body


def load_template(path: str) -> Dict[str, Any]:
    """A template read from disk instead of from a registry API.

    Verra publishes its templates as JSON Schema. Other standards bodies, Gold
    Standard among them, issue Word and Excel templates, so the field list has to
    be lifted from those by hand or by a converter. Either way the comparison this module performs is
    the same, so it takes a file as readily as a URL: produce

        {"jsonSchema": {"type": "object", "title": "...",
                        "properties": {"input": {"properties": {...}}}}}

    with one property per field of the issued template, and everything below --
    coverage, the shared/specific split, the four-way diff -- works unchanged.
    Writing that file is the act of deciding what the standard's document
    actually contains, which is worth doing explicitly rather than discovering
    from a reviewer.
    """
    with open(path, encoding="utf-8") as fh:
        body = json.load(fh)
    return body if "jsonSchema" in body else {"jsonSchema": body}


def list_templates(kind: str, base: str = DEFAULT_BASE, timeout: int = 30) -> List[Dict[str, Any]]:
    """The registry's catalogue of templates for one record type."""
    url = base.rstrip("/") + "/api/dmrv/get-available-templates/" + urllib.parse.quote(kind, safe="")
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def template_fields(template: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Leaf and container paths of a registry template, arrays collapsed to `[]`.

    The response nests the real schema under jsonSchema.properties.input; the
    sibling `json` key is an empty data skeleton with the same shape, and the
    payload key the registry actually reads is `otherJsonContents`.
    """
    schema = template.get("jsonSchema", template)
    root = schema.get("properties", {}).get("input", schema)
    out: Dict[str, Dict[str, Any]] = {}

    def walk(node: Any, path: str, depth: int) -> None:
        if not isinstance(node, dict):
            return
        props = node.get("properties")
        kind = node.get("type")
        if kind == "array" or ("items" in node and not props):
            out[path + "[]"] = _node(node, "array", depth, leaf=False)
            walk(node.get("items") or {}, path + "[]", depth + 1)
            return
        if props:
            if path:
                out[path] = _node(node, "object", depth, leaf=False)
            for key, value in props.items():
                walk(value, (path + "." if path else "") + key, depth + 1)
            return
        out[path] = _node(node, kind or "?", depth, leaf=True)

    walk(root, "", 0)
    return out


def _node(node: Dict[str, Any], kind: str, depth: int, leaf: bool) -> Dict[str, Any]:
    return {
        "type": kind,
        "title": node.get("title", ""),
        "description": node.get("description", ""),
        "controlId": node.get("controlId"),
        "options": [o.get("Id") for o in (node.get("selectionOptions") or [])],
        "dataType": (node.get("validationConfig") or {}).get("dataType"),
        "depth": depth,
        "leaf": leaf,
    }


# --------------------------------------------------------------------------- #
# the policy side
# --------------------------------------------------------------------------- #

_SKIP = {"@context", "type", "id", "policyId", "ref"}


def maximal_document(bundle, root_iri: str, array_len: int = 2, graft: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A document in which every answerable field of `root_iri` carries a value.

    Coverage measured against a hand-written fixture confounds two things: what
    the policy cannot send, and what the fixture's author forgot. Filling every
    leaf removes the second, so a field still empty downstream is a defect in
    the policy rather than in the test data.

    `graft` overwrites machine-facing keys -- calculationInputs, creditPeriod --
    with values from a real fixture, because a transformation's own guards
    reject synthesised calculation tables before it reaches the narrative
    fields this measures.
    """
    doc = _build(bundle, bundle.schemas[root_iri], {}, {root_iri}, 0, array_len)
    for key, value in (graft or {}).items():
        doc[key] = value
    return doc


def _build(bundle, doc: Dict[str, Any], defs: Dict[str, Any], seen: Set[str], depth: int, array_len: int) -> Dict[str, Any]:
    if depth > 14:
        return {}
    local = dict(defs)
    local.update(doc.get("$defs", {}) or {})
    out: Dict[str, Any] = {}
    for key, spec in (doc.get("properties", {}) or {}).items():
        if key in _SKIP or not isinstance(spec, dict):
            continue
        is_array = spec.get("type") == "array"
        node = (spec.get("items") or {}) if is_array else spec
        ref = node.get("$ref") or spec.get("$ref")
        if ref:
            sub = local.get(ref) or bundle.schemas.get(ref)
            if sub is None or ref in seen:
                value: Any = [] if is_array else {}
            else:
                child = _build(bundle, sub, local, seen | {ref}, depth + 1, array_len)
                value = [dict(child) for _ in range(array_len)] if is_array else child
        else:
            leaf = _sample(node, key)
            value = [leaf for _ in range(array_len)] if is_array else leaf
        out[key] = value
    return out


def _sample(node: Dict[str, Any], key: str) -> Any:
    if node.get("enum"):
        return node["enum"][0]
    for choice in node.get("oneOf") or []:
        if isinstance(choice, dict) and choice.get("enum"):
            return choice["enum"][0]
    kind, fmt = node.get("type"), node.get("format")
    if kind == "boolean":
        return True
    if kind in ("number", "integer"):
        return 1
    if kind == "null":
        return None
    if fmt == "date":
        return "2024-03-01"
    if fmt == "date-time":
        return "2024-03-01T00:00:00.000Z"
    if fmt == "email":
        return "test@example.org"
    if fmt in ("url", "uri"):
        return "https://example.org"
    if fmt == "ipfs-url" or key.lower().endswith("file"):
        return "ipfs://bafyTEST/" + key
    return "FILL:" + key


def run_transformation(code: str, fixture: Dict[str, Any], timeout: int = 180) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Execute a transformationUIAddon the way the browser does.

    Returns (payload, None) or (None, error). The error is the real one: a
    transformation that throws here shows the user a red toast and loses the
    form, so a throw is a finding, not a harness problem.
    """
    with tempfile.TemporaryDirectory() as tmp:
        runner = os.path.join(tmp, "run.js")
        block = os.path.join(tmp, "block.js")
        doc = os.path.join(tmp, "doc.json")
        with open(runner, "w") as fh:
            fh.write(_RUNNER)
        with open(block, "w") as fh:
            fh.write(code)
        with open(doc, "w") as fh:
            json.dump({"document": fixture}, fh)
        env = dict(os.environ)
        env["NODE_OPTIONS"] = ""
        try:
            proc = subprocess.run(["node", runner, block, doc], capture_output=True, text=True,
                                  timeout=timeout, env=env)
        except FileNotFoundError:
            raise SystemExit("dgz hub: Node.js (`node`) is not on PATH; the transformation runs under it. "
                             "Install Node.js 18 or later.")
    if proc.returncode != 0:
        try:
            return None, json.loads(proc.stderr.strip().splitlines()[-1])
        except Exception:
            return None, {"error": (proc.stderr or "").strip()[:400]}
    return json.loads(proc.stdout), None


def payload_fields(payload: Any, section: str = "otherJsonContents") -> Dict[str, Dict[str, Any]]:
    """Leaf paths of a produced payload, arrays collapsed to `[]`."""
    node = payload.get(section, {}) if section else payload
    out: Dict[str, Dict[str, Any]] = {}

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            if path:
                out[path] = {"kind": "object"}
            for key, value in obj.items():
                walk(value, (path + "." if path else "") + key)
        elif isinstance(obj, list):
            out[path + "[]"] = {"kind": "array", "n": len(obj)}
            if obj:
                walk(obj[0], path + "[]")
        else:
            out[path] = {
                "kind": "leaf",
                "value": obj,
                "empty": obj is None or (isinstance(obj, str) and not obj.strip()),
            }

    walk(node, "")
    return out


def compare(payload: Any, template: Dict[str, Any], section: str = "otherJsonContents",
            fields: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The four-way split between what the registry has and what the policy sends.

    `fields` replaces the template's field list -- `spec_fields` builds one from a
    Project Hub UI spec, in which calculation-unit keys are normalised to `*`, so
    the payload's are normalised the same way here.
    """
    produced = payload_fields(payload, section)
    spec_mode = fields is not None
    if fields is not None:
        produced = {normalise_unit_keys(p): v for p, v in produced.items()}
    fields = fields if fields is not None else template_fields(template)
    registry_leaves = {p for p, v in fields.items() if v["leaf"]}
    registry_all = set(fields)
    sent_leaves = {p for p, v in produced.items() if v["kind"] == "leaf"}

    filled = sorted(p for p in sent_leaves if p in registry_all and not produced[p]["empty"])
    empty = sorted(p for p in sent_leaves if p in registry_all and produced[p]["empty"])
    missing = sorted(p for p in registry_leaves if p not in produced)
    extra = sorted(p for p in sent_leaves if p not in registry_all)
    if spec_mode:
        # A composite control (methodology title rows, GHG tables, proponents) is one
        # leaf in the registry's UI spec and a subtree in the payload. It is filled when
        # anything under it carries a value, and its subtree is not "extra".
        sub: Dict[str, List[str]] = {}
        for p in sent_leaves:
            for leaf in missing:
                if p.startswith(leaf + ".") or p.startswith(leaf + "[]"):
                    sub.setdefault(leaf, []).append(p)
        for leaf, under in sub.items():
            missing.remove(leaf)
            (filled if any(not produced[q]["empty"] for q in under) else empty).append(leaf)
        covered = {q for under in sub.values() for q in under}
        extra = [p for p in extra if p not in covered]
        filled.sort()
        empty.sort()
    return {
        "registry_leaves": len(registry_leaves),
        "sent_leaves": len(sent_leaves),
        "filled": filled,
        "empty": empty,
        "missing": missing,
        "extra": extra,
        "coverage": (100.0 * len(filled) / len(registry_leaves)) if registry_leaves else 0.0,
        "by_tab": by_group(fields, filled, empty, missing, key=lambda p, v: p.split(".", 1)[0]),
        "by_section": by_group(fields, filled, empty, missing, key=lambda p, v: v.get("section") or "")
        if any(v.get("section") for v in fields.values()) else {},
    }


def by_group(fields: Dict[str, Dict[str, Any]], filled: List[str], empty: List[str], missing: List[str],
             key) -> Dict[str, Dict[str, int]]:
    """Registry leaves per tab (or per section), split filled / empty / missing.

    One number for a whole document hides where the gap is: a document can sit at
    a third overall with Monitoring well covered and Quantification near empty.
    """
    f, e, m = set(filled), set(empty), set(missing)
    out: Dict[str, Dict[str, int]] = {}
    for path, v in fields.items():
        if not v.get("leaf"):
            continue
        g = key(path, v) or "(none)"
        row = out.setdefault(g, {"fields": 0, "filled": 0, "empty": 0, "missing": 0})
        row["fields"] += 1
        row["filled"] += path in f
        row["empty"] += path in e
        row["missing"] += path in m
    return dict(sorted(out.items(), key=lambda kv: _group_order(kv[0])))


def _group_order(name: str):
    parts = name.split(".")
    if all(x.isdigit() for x in parts):
        return (0, tuple(int(x) for x in parts), "")
    return (1, (), name)


# --------------------------------------------------------------------------- #
# a Project Hub UI spec as the field list
# --------------------------------------------------------------------------- #

UNIT_KEYED = ("dataAndParameterForValidation", "dataAndParameterForMonitoring")


def normalise_unit_keys(path: str) -> str:
    """Replace the calculation-unit segment under unit-keyed parents with `*`.

    Project Hub keys the parameter sections by the record's calculation unit
    ('AUD-PA-unit-1'); a policy's fixture may name its unit differently. The
    unit name is data, not structure, so neither side's spelling should count.
    """
    parts = path.split(".")
    for i, seg in enumerate(parts[:-1]):
        if seg in UNIT_KEYED:
            parts[i + 1] = "*"
    return ".".join(parts)


def load_spec(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        spec = json.load(fh)
    if "tabs" not in spec:
        raise ValueError(f"{path}: not a Project Hub UI spec (no 'tabs'); capture one with "
                         f"templates/get-templates-contents-by-entity-details")
    return spec


def spec_fields(spec: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Leaf paths the registry form actually renders, with their section numbers.

    The published template (`template_fields`) is the union over every
    methodology on the standard (a forestry methodology's template can carry
    e-bike and hydro-power fields) and leaves parameter cards as empty objects. A record's UI spec
    holds what that methodology's form renders: one Control per field, the
    section number of each group, and each parameter card's own fields. Paths
    are relative to otherJsonContents, arrays collapsed to `[]`.
    """
    out: Dict[str, Dict[str, Any]] = {}

    def node_at(schema: Dict[str, Any], dotted: str) -> Optional[Dict[str, Any]]:
        node = schema
        for seg in dotted.split("."):
            props = (node or {}).get("properties") or {}
            if seg not in props:
                return None
            node = props[seg]
        return node

    def leaves(node: Dict[str, Any], path: str, section: str, label: str, control: str) -> None:
        meta = {"section": section, "label": label, "controlId": control}
        if not isinstance(node, dict):
            out[path] = {"type": "?", "leaf": True, **meta}
            return
        if node.get("type") == "array" or "items" in node:
            out[path + "[]"] = {"type": "array", "leaf": False, **meta}
            items = node.get("items") or {}
            if items.get("properties"):
                for k, v in items["properties"].items():
                    leaves(v, path + "[]." + k, section, label, control)
            else:
                out[path + "[]"]["leaf"] = True
            return
        if node.get("properties"):
            out[path] = {"type": "object", "leaf": False, **meta}
            for k, v in node["properties"].items():
                leaves(v, path + "." + k, section, label, control)
            return
        if isinstance(node.get("default"), dict) and node["default"]:
            # a parameter card: its fields live in the default skeleton
            out[path] = {"type": "object", "leaf": False, **meta}
            for k in node["default"]:
                out[path + "." + k] = {"type": "string", "leaf": True, **meta}
            return
        out[path] = {"type": node.get("type") or "?", "leaf": True, **meta}

    for tab in spec["tabs"]:
        prop = tab.get("sectionPropertyName") or ""
        schema = tab.get("schema") or {}

        def walk(el: Any, section: str) -> None:
            if isinstance(el, list):
                for x in el:
                    walk(x, section)
                return
            if not isinstance(el, dict) or not el.get("type"):
                return
            opts = el.get("options") or {}
            sec = opts.get("sectionNumber") or section
            scope = el.get("scope") or ""
            if el.get("type") == "Control" and scope.startswith("#/properties/"):
                dotted = scope[len("#/properties/"):].replace("/properties/", ".")
                node = node_at(schema, dotted)
                leaves(node if node is not None else {}, normalise_unit_keys(prop + "." + dotted),
                       sec, re.sub(r"<[^>]+>", "", str(el.get("label") or ""))[:120], opts.get("controlId") or "")
            walk(el.get("elements") or [], sec)

        walk(tab.get("uiSchema") or {}, "")
    return out


# Controls whose stored value must be one of the control's option keys, and where the
# value sits under the control's scope. Project Hub's radio-with-text control has no
# option list in the spec; its answer is "Yes"/"No", and a lowercase answer shows as
# unanswered.
OPTION_CONTROLS = {"radio-button": "", "dropdown": "", "project-crediting-period": ".checkBoxOption"}
FIXED_OPTIONS = {"radio-button-textarea": (".radioButtonConditionValue", ["Yes", "No"])}


def spec_options(spec: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Payload paths (relative to otherJsonContents) whose value must be an option key.

    Keys are what the registry stores and matches on; labels are what it shows. Project
    Hub's keys differ by control: 'yes'/'no' on a plain radio button (and its show/hide
    rules expect 'yes'), 'Yes'/'No' on radio-with-text."""
    out: Dict[str, Dict[str, Any]] = {}
    for tab in spec.get("tabs") or []:
        prop = tab.get("sectionPropertyName") or ""

        def walk(el: Any) -> None:
            if isinstance(el, list):
                for x in el:
                    walk(x)
                return
            if not isinstance(el, dict):
                return
            opts = el.get("options") if isinstance(el.get("options"), dict) else {}
            if el.get("type") == "Control":
                scope = el.get("scope") or ""
                path = opts.get("fullJsonScope") or (
                    prop + "." + scope[len("#/properties/"):].replace("/properties/", ".")
                    if scope.startswith("#/properties/") else "")
                control = opts.get("controlType") or ""
                keys = [str(o["key"]) for o in opts.get("options") or [] if isinstance(o, dict) and "key" in o]
                label = re.sub(r"<[^>]+>", "", str(el.get("label") or ""))[:100]
                if path and control in OPTION_CONTROLS and keys:
                    out[normalise_unit_keys(path + OPTION_CONTROLS[control])] = {
                        "keys": keys, "control": control, "label": label}
                elif path and control in FIXED_OPTIONS:
                    sub, fixed = FIXED_OPTIONS[control]
                    out[normalise_unit_keys(path + sub)] = {"keys": fixed, "control": control, "label": label}
            walk(el.get("elements") or [])

        walk(tab.get("uiSchema") or {})
    return out


def check_options(payload: Any, options: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Answers in the payload that are not one of their control's option keys (rule H022)."""
    flat = {normalise_unit_keys(p): v for p, v in payload_fields(payload).items()}
    out = []
    for path, want in sorted(options.items()):
        got = flat.get(path)
        if not got or got.get("kind") != "leaf" or got.get("empty"):
            continue
        value = str(got["value"])
        if value in want["keys"]:
            continue
        near = [k for k in want["keys"] if k.lower() == value.lower()]
        out.append({"path": path, "value": got["value"], "keys": want["keys"], "control": want["control"],
                    "label": want["label"], "case_only": bool(near)})
    return out


def key_parity(payload: Any, min_arrays: int = 2, include_agreeing: bool = False) -> List[Dict[str, Any]]:
    """Sibling arrays that share a row key but disagree on which rows exist.

    A registry that models one real table as several parallel arrays -- one per
    file slot, one per parameter -- joins them back together on a shared scalar
    key. Nothing in JSON Schema expresses that join, so an array short of a key
    value is well-formed, passes validation, and is only wrong once the engine
    merges: the missing row resolves to NaN and zeroes whatever it feeds.

    A VMD0055 payload shows the shape (rule H008): file-slot arrays such as
    `dataAllocatedPA` carry baseline validity periods 1 and 2 while
    `sampleStratificationMapProjectArea` carries only period 1. The calculation
    endpoint can answer 200 with `isSuccess: true` and no exceptions, every
    intermediate computed, and the aggregates 0.

    The check is structural and needs no methodology knowledge: at every object,
    find the child arrays-of-objects, work out which field identifies a row in
    each (present everywhere, scalar, distinct), and report the key names where
    the sibling arrays do not agree on the value set. The array holding the
    smallest set is the one to look at first.
    """
    out: List[Dict[str, Any]] = []

    def row_keys(rows: List[Any]) -> Dict[str, List[Any]]:
        if not rows or not all(isinstance(r, dict) for r in rows):
            return {}
        common = set(rows[0])
        for r in rows[1:]:
            common &= set(r)
        keys = {}
        for name in common:
            vals = [r[name] for r in rows]
            if not all(isinstance(v, (str, int, float, bool)) and not isinstance(v, bool) or isinstance(v, str) for v in vals):
                continue
            if any(isinstance(v, (dict, list)) or v is None for v in vals):
                continue
            if len(set(vals)) != len(vals):
                continue
            keys[name] = vals
        return keys

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            arrays = {
                k: v for k, v in node.items()
                if isinstance(v, list) and v and all(isinstance(e, dict) for e in v)
            }
            by_key: Dict[str, Dict[str, List[Any]]] = {}
            for name, rows in arrays.items():
                for key, vals in row_keys(rows).items():
                    by_key.setdefault(key, {})[name] = vals
            for key, holders in by_key.items():
                if len(holders) < min_arrays:
                    continue
                sets = {n: set(v) for n, v in holders.items()}
                union = set().union(*sets.values())
                short = {n: sorted(union - s) for n, s in sets.items() if s != union}
                if not short and not include_agreeing:
                    continue
                out.append({
                    "path": path or ".",
                    "key": key,
                    "union": sorted(union, key=lambda x: (str(type(x)), x)),
                    "arrays": {n: sorted(s, key=lambda x: (str(type(x)), x)) for n, s in sets.items()},
                    "short": short,
                    "agree": sorted(n for n, s in sets.items() if s == union),
                })
            for k, v in node.items():
                walk(v, (path + "." if path else "") + k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, "%s[%d]" % (path, i))

    walk(payload, "")
    return out


def key_shape(payload: Any) -> Dict[Tuple[str, str], str]:
    """Classify every keyed sibling array as covering its node's full key set, or short.

    Nodes where every sibling agrees count too: a reference whose arrays all line
    up is the case that marks them full, and leaving it out hid every regression
    against a clean reference.
    """
    out: Dict[Tuple[str, str], str] = {}
    for finding in key_parity(payload, include_agreeing=True):
        for name in finding["agree"]:
            out[(name, finding["key"])] = "full"
        for name in finding["short"]:
            out[(name, finding["key"])] = "short"
    return out


def key_parity_diff(payload: Any, reference: Any) -> List[Dict[str, Any]]:
    """Keyed arrays that are short in this payload but complete in the reference.

    `key_parity` alone is noisy: a registry model legitimately has arrays that do
    not span every key, such as a baseline validity table that carries one
    period. What is never legitimate is being short where the reference is full.

    So the oracle is the registry's own artefact, applied to shape rather than to
    field names. Given a reference payload known to calculate, this returns only
    the arrays whose key coverage regressed against it.
    """
    ours = key_shape(payload)
    theirs = key_shape(reference)
    detail = {(f["key"], n): f for f in key_parity(payload) for n in f["short"]}
    out = []
    for (name, key), state in sorted(ours.items()):
        if state != "short" or theirs.get((name, key)) != "full":
            continue
        found = detail.get((key, name), {})
        out.append({
            "array": name,
            "key": key,
            "path": found.get("path", ""),
            "missing": found.get("short", {}).get(name, []),
            "has": found.get("arrays", {}).get(name, []),
            "reference_covers": sorted(
                set().union(*[set(v) for v in
                              [f["arrays"][n] for f in key_parity(reference, include_agreeing=True)
                               for n in f["arrays"] if n == name and f["key"] == key]] or [set()])
            ),
        })
    return out


def split_by_methodology(target: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, Set[str]]:
    """Partition two registry templates into shared skeleton and own fields.

    A registry template is mostly the standard's, not the methodology's. Compare
    a policy to a baseline on the shared part and you learn whether the chassis
    was assembled correctly; compare on the methodology-specific part and you
    learn whether anyone built the methodology.
    """
    a = {p for p, v in template_fields(target).items() if v["leaf"]}
    b = {p for p, v in template_fields(baseline).items() if v["leaf"]}
    return {"shared": a & b, "target_only": a - b, "baseline_only": b - a}


def document_roots(bundle) -> Dict[str, List[str]]:
    """Schemas that look like a registry document root.

    A root is the schema a transformation reads as credentialSubject[0]: it
    carries the registry envelope (otherJsonContents, calculationInputs) or a
    per-standard sub-document such as vcs_project_description.
    """
    roots: Dict[str, List[str]] = {}
    for iri, doc in bundle.schemas.items():
        props = set((doc.get("properties") or {}).keys())
        marks = [p for p in props if p.endswith(("_project_description", "_monitoring_report"))]
        if marks or {"otherJsonContents", "calculationInputs"} <= props:
            roots[iri] = sorted(marks)
    return roots


def cert_type_branches(code: str) -> List[str]:
    """The cert_type values a transformation branches on.

    A transformation that tests `document.cert_type == "VCS v4.4"` and falls through
    to another branch otherwise will happily transform a document whose cert_type is
    "VCS" through the wrong branch, and measures the wrong mapping.
    """
    vals = re.findall(r"cert_type\s*[!=]==?\s*['\"]([^'\"]+)['\"]", code)
    vals += re.findall(r"['\"]([^'\"]+)['\"]\s*[!=]==?\s*[\w.]*cert_type", code)
    return sorted(set(vals))


def transformation_blocks(bundle) -> List[Dict[str, Any]]:
    """Every transformationUIAddon in the policy, with its tag and source."""
    out = []
    for block in bundle.blocks:
        if block.get("blockType") == "transformationUIAddon" and block.get("expression"):
            out.append({"tag": block.get("tag", ""), "code": block["expression"]})
    return out
