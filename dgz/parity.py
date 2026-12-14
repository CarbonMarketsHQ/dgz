"""S4 and S8 parity gates.

One gate applied twice. Every fixture is run through every implementation the
package has and the results are compared field by field:

    expected   the standard's own answer, where the test artifact supplies one
    python     calc/engine.py, the authoritative implementation
    guardian   the customLogicBlock JavaScript, executed under node

Python is authoritative because any engineer can read it. Guardian's block is
checked against it rather than trusted, which is the only thing standing
between a wrong number and a minted credit: customLogicBlock swallows
exceptions and will sign a NaN without complaint.

A fixture with no expected block is reported as a two-way comparison and says
so, rather than being quietly counted as a pass.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from .contracts import FixtureResult, Package, ParityReport, Stage, now_iso, write_json
from .latex import JS_PRELUDE, compile_formulas, load_block_formulas

# The node shim that gives a policy block the globals Guardian gives it.
#
# Guardian has two calling conventions and they are not interchangeable:
#
#   customLogicBlock  documents/sources/done(...)          — result via done()
#   mathBlock         user/document/relationships/result/  — result via `return`
#                     variables/formulas/scope/getField
#                     (policy-service/.../math-model/code.ts)
#
# The block source is run under both. A customLogicBlock never touches `formulas`
# and a mathBlock never calls `done`, so whichever convention the block was
# written for is the one that produces a result. Running only the first is how a
# mathBlock used to come back as `ReferenceError: document is not defined`, which
# reads like a broken block rather than a harness that was not told about it.
NODE_HARNESS = r"""
const fs = require('fs');
const [, , blockPath, fixturePath, formulaPath] = process.argv;
const blockSrc = fs.readFileSync(blockPath, 'utf8');
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

const credentialSubject = fixture.credentialSubject || fixture;
const documents = [{ document: { credentialSubject: [credentialSubject] } }];
const sources = fixture._sources || [];
const logs = [];
let captured = null;
const done = (result) => { captured = result; };
const debug = (...args) => { logs.push(args.map(String).join(' ')); };

// Guardian exposes these; the block may or may not reach for them.
const mathjs = null;
const formulajs = null;
const artifacts = fixture._artifacts || [];
const user = { did: 'did:test', username: 'virtual', role: 'Project Proponent' };

// mathBlock globals. `formulas` holds the block's own Formulas tab, translated
// from LaTeX by dgz.latex — an EQ() call lands here.
let formulas = {};
let formulaErrors = {};
if (formulaPath) {
  const spec = JSON.parse(fs.readFileSync(formulaPath, 'utf8'));
  formulaErrors = spec.failures || {};
  // Bind each formula as a named local before returning the map: a formula body
  // may call a sibling by bare name (EFbUsefulEq1 calls SumProdTwo), which only
  // resolves if the siblings are bindings in the same scope, not object keys.
  const names = Object.keys(spec.compiled);
  const build = new Function(
    spec.prelude + '\n'
    + names.map((n) => 'var ' + n + ' = ' + spec.compiled[n] + ';').join('\n') + '\n'
    + 'return {' + names.map((n) => JSON.stringify(n) + ':' + n).join(',') + '};'
  );
  formulas = build();
}
const relationships = fixture._relationships || [];
const variables = fixture._variables || {};
const scope = {};
const getField = (path) => String(path || '').split('.').reduce(
  (acc, k) => (acc === null || acc === undefined ? undefined : acc[k]), credentialSubject);

let error = null;
let convention = null;
let clbError = null;

// customLogicBlock convention.
try {
  const fn = new Function(
    'documents', 'sources', 'done', 'debug', 'mathjs', 'formulajs', 'artifacts', 'user',
    blockSrc + '\n'
  );
  fn(documents, sources, done, debug, mathjs, formulajs, artifacts, user);
  if (captured !== null) { convention = 'customLogicBlock'; }
} catch (e) {
  clbError = (e && e.stack) ? e.stack.split('\n').slice(0, 4).join(' | ') : String(e);
  error = clbError;
}

// mathBlock convention, matching Code.run() exactly: the body is an IIFE whose
// return value is the result, falling back to `result` when it returns nothing.
if (captured === null) {
  const result = JSON.parse(JSON.stringify(credentialSubject));
  try {
    // Exactly the ten names Code.run() destructures — no debug(), which is why a
    // mathBlock has to define its own no-op if it wants one.
    const src = 'const [user, document, relationships, result, variables, formulas, scope,'
      + ' getField, mathjs, formulajs] = arguments;\n'
      + 'const __result = (() => { ' + blockSrc + ' })();\n'
      + 'if (__result) { return __result; } else { return result; }';
    const out = Function(src).apply(credentialSubject, [
      user, credentialSubject, relationships, result, variables, formulas, scope,
      getField, mathjs, formulajs,
    ]);
    if (out !== undefined && out !== null) { captured = out; convention = 'mathBlock'; error = null; }
  } catch (e) {
    const mbError = (e && e.stack) ? e.stack.split('\n').slice(0, 4).join(' | ') : String(e);
    // Report both attempts: the block was written for one convention, and the
    // other convention's failure alone ("documents is not defined") hides why.
    error = clbError ? ('as customLogicBlock: ' + clbError + ' || as mathBlock: ' + mbError) : mbError;
  }
}

process.stdout.write(JSON.stringify({
  ok: captured !== null && error === null,
  error,
  convention,
  formula_errors: formulaErrors,
  result: captured,
  logs: logs.slice(-40),
}));
"""

# Fields compared across implementations by default: the headline quantities of
# an emission reduction document, in the spellings the bundled example uses. A
# fixture adds its own with a `_compare` list, and every numeric leaf named in its
# `_expected` block is compared too, so a methodology with other names needs no
# change here.
COMPARE_KEYS: Tuple[str, ...] = (
    "be_y", "BE_y", "be_unadj_y", "be_adj_y", "be_unc_y",
    "ae_y", "AE_y", "le_y", "LE_y", "er_y", "ER_y",
    "bau_y", "daf_applied", "total_er", "total_VCU",
)


def _flatten(obj: Any, prefix: str = "", out: Optional[Dict[str, float]] = None) -> Dict[str, float]:
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.startswith("_") or k.startswith("@"):
                continue
            _flatten(v, f"{prefix}.{k}" if prefix else k, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:50]):
            _flatten(v, f"{prefix}[{i}]", out)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix] = float(obj)
    return out


def _leaf(path: str) -> str:
    return path.split(".")[-1].split("[")[0]


def compare_keys(fixture: Dict[str, Any]) -> Set[str]:
    """The field names compared for one fixture."""
    keys = set(COMPARE_KEYS)
    keys |= {str(k) for k in (fixture.get("_compare") or [])}
    keys |= {_leaf(p) for p in _flatten(fixture.get("_expected") or {})}
    return keys


def _headline_numbers(doc: Any, keys: Optional[Set[str]] = None) -> Dict[str, float]:
    """Pull the fields a reviewer actually reads off a result document."""
    wanted = set(COMPARE_KEYS) if keys is None else keys
    flat = _flatten(doc)
    picked: Dict[str, float] = {}
    for path, value in flat.items():
        leaf = _leaf(path)
        if leaf in wanted:
            picked.setdefault(leaf, value)
    return picked


def _formula_spec(block_path: str) -> Optional[str]:
    """Compile the block's Formulas tab, if it has one, to a temp JSON file.

    `<block>.math.json` sits beside `<block>.js` and is written by the bundle
    sync. Absent means the block is a customLogicBlock and has no formulas.
    """
    math_json = os.path.splitext(block_path)[0] + ".math.json"
    spec = load_block_formulas(math_json)
    if not spec:
        return None
    compiled, failures = compile_formulas(spec.get("formulas") or [])
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"compiled": compiled, "failures": failures, "prelude": JS_PRELUDE}, fh)
        return fh.name


def run_guardian_block(block_path: str, fixture_path: str, timeout: int = 120) -> Dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
        fh.write(NODE_HARNESS)
        harness = fh.name
    formula_path = _formula_spec(block_path)
    try:
        proc = subprocess.run(
            ["node", harness, block_path, fixture_path] + ([formula_path] if formula_path else []),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or "")[-400:], "result": None, "logs": []}
        return json.loads(proc.stdout or "{}")
    except FileNotFoundError:
        return {"ok": False, "error": "Node.js (`node`) is not on PATH; policy blocks run under it",
                "result": None, "logs": []}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {timeout}s", "result": None, "logs": []}
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"unparseable harness output: {exc}", "result": None, "logs": []}
    finally:
        os.unlink(harness)
        if formula_path:
            os.unlink(formula_path)


def load_python_engine(pkg: Package):
    path = pkg.path("calc", "engine.py")
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location(f"dgz_calc_{pkg.id.replace('-', '_')}", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Fields Guardian adds to every credentialSubject; no schema declares them.
SYSTEM_FIELDS = {"id", "type", "policyId", "ref", "guardianVersion"}


def _resolve(node: Any, defs: Dict[str, Any]) -> Dict[str, Any]:
    """A schema node, with a `$ref` to one of the document's sub-schemas followed."""
    if isinstance(node, dict) and isinstance(node.get("$ref"), str) and node["$ref"] in defs:
        return defs[node["$ref"]]
    return node if isinstance(node, dict) else {}


def _declared(node: Dict[str, Any]) -> Dict[str, Any]:
    """The properties an object node declares, its condition branches (allOf if/then/else) included."""
    props = dict(node.get("properties") or {})
    for part in node.get("allOf") or []:
        for key in ("then", "else"):
            props.update(((part or {}).get(key) or {}).get("properties") or {})
    return props


def undeclared_fields(given: Any, result: Any, schema: Dict[str, Any]) -> List[str]:
    """Paths of fields the block wrote where its output schema does not declare them.

    Guardian validates a block's output against the schema with additional
    properties refused, so such a document is rejected at run time; the numbers
    agreeing under node proves nothing about it. Each object is held to its own
    level of the schema, so a field declared only in a table's rows is still
    caught at the top. Only what the block added is judged: a field the fixture
    itself carries at that place is the fixture author's shape.
    """
    defs = dict(schema.get("$defs") or {})
    found: Set[str] = set()

    def walk(value: Dict[str, Any], node: Dict[str, Any], path: str, before: Any) -> None:
        props = _declared(node)
        for key, v in value.items():
            if key.startswith(("_", "@")) or key in SYSTEM_FIELDS:
                continue
            had = before.get(key) if isinstance(before, dict) else None
            if key not in props:
                if not (isinstance(before, dict) and key in before):
                    found.add(path + key)
                continue
            spec = _resolve(props[key], defs)
            if isinstance(v, list):
                item = _resolve(spec.get("items"), defs)
                for i, row in enumerate(v):
                    if isinstance(row, dict):
                        prior = had[i] if isinstance(had, list) and i < len(had) else None
                        walk(row, item, f"{path}{key}[].", prior)
            elif isinstance(v, dict):
                walk(v, spec, f"{path}{key}.", had)

    if isinstance(result, dict):
        walk(result, schema, "", given)
    return sorted(found)


def _output_schema(bundle_path: str, block: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """The output schema of the block tagged `block` in the bundle, as (iri, document)."""
    from .lint import Bundle

    b = Bundle(bundle_path)
    blk = next((x for x in b.blocks if x.get("tag") == block), None) or {}
    iri = blk.get("outputSchema") or blk.get("schema") or ""
    return iri, b.schemas.get(iri) if iri else None


def _close(a: float, b: float, tol: float) -> bool:
    if a is None or b is None:
        return False
    if not (math.isfinite(a) and math.isfinite(b)):
        return False
    if b == 0:
        return abs(a) <= tol
    return abs(a - b) / max(abs(b), 1e-12) <= tol


def run(
    pkg: Package,
    stage_id: str = "S4",
    block: str = "pp_er_calcs",
    tolerance: float = 1e-6,
    bundle: Optional[str] = None,
) -> Stage:
    started = time.time()
    engine = load_python_engine(pkg)
    block_path = pkg.path("policy", "blocks", f"{block}.js")
    has_block = os.path.exists(block_path)
    # With the release candidate given, the block's output is also held to the
    # schema Guardian will validate it against.
    schema_iri, output_schema = _output_schema(bundle, block) if bundle else ("", None)
    undeclared_by_fixture: Dict[str, List[str]] = {}

    fixture_files = sorted(
        f for f in os.listdir(pkg.fixtures) if f.endswith(".json")
    ) if os.path.isdir(pkg.fixtures) else []

    results: List[FixtureResult] = []
    for fname in fixture_files:
        path = pkg.path("fixtures", fname)
        with open(path, encoding="utf-8") as fh:
            fixture = json.load(fh)
        label = fixture.get("_label") or fixture.get("gsid") or fname.replace(".json", "")
        keys = compare_keys(fixture)
        expected = _headline_numbers(fixture.get("_expected") or {}, keys)

        py_vals: Dict[str, float] = {}
        py_error = ""
        if engine is not None and hasattr(engine, "calculate"):
            try:
                py_out = engine.calculate(json.loads(json.dumps(fixture)))
                py_vals = _headline_numbers(py_out, keys)
            except Exception as exc:  # noqa: BLE001
                py_error = f"{type(exc).__name__}: {exc}"

        gd_vals: Dict[str, float] = {}
        gd_error = ""
        undeclared: List[str] = []
        if has_block:
            out = run_guardian_block(block_path, path)
            if out.get("ok"):
                gd_vals = _headline_numbers(out.get("result") or {}, keys)
                if output_schema is not None:
                    given = fixture.get("credentialSubject") or fixture
                    undeclared = undeclared_fields(given, out.get("result") or {}, output_schema)
                    if undeclared:
                        undeclared_by_fixture[fname.replace(".json", "")] = undeclared
            else:
                gd_error = str(out.get("error") or "")[:300]

        keys = sorted(set(expected) | set(py_vals) | set(gd_vals))
        deltas: Dict[str, Any] = {}
        mismatches = 0
        compared = 0
        for k in keys:
            e, p, g = expected.get(k), py_vals.get(k), gd_vals.get(k)
            row: Dict[str, Any] = {"expected": e, "python": p, "guardian": g}
            pair_ok = None
            if p is not None and g is not None:
                pair_ok = _close(p, g, tolerance)
                compared += 1
            if e is not None and p is not None:
                pair_ok = bool(pair_ok is not False and _close(p, e, tolerance))
                compared += 1
            row["match"] = pair_ok
            if pair_ok is False:
                mismatches += 1
            deltas[k] = row

        if py_error or gd_error:
            status = "error"
            note = "; ".join(x for x in (f"python: {py_error}" if py_error else "", f"guardian: {gd_error}" if gd_error else "") if x)
        elif not compared:
            status = "no-comparison"
            note = (
                "No pair of implementations produced a comparable number for this fixture. "
                + ("The fixture carries no expected block. " if not expected else "")
                + ("No Python engine is present. " if engine is None else "")
            ).strip()
        elif mismatches:
            status = "fail"
            note = f"{mismatches} of {len(deltas)} fields disagree beyond {tolerance:g}"
        else:
            status = "pass"
            note = (
                f"{compared} comparison(s) agree"
                + ("" if expected else "; two-way only, the standard supplied no expected values")
            )
        if undeclared and status != "error":
            status = "fail"
            note = (
                f"the block writes {len(undeclared)} field(s) its output schema does not declare "
                f"({', '.join(undeclared[:8])}), so Guardian refuses the document; " + note
            )

        results.append(
            FixtureResult(
                id=fname.replace(".json", ""),
                label=str(label),
                expected=expected,
                python=py_vals,
                guardian=gd_vals,
                deltas=deltas,
                status=status,
                note=note,
            )
        )

    # The policy's own audit block declares equations in LaTeX. Where the engine
    # implements both that form and the executed form, the difference between
    # them is the gap between what a reviewer reads and what mints the credit.
    formula_audit: List[Dict[str, Any]] = []
    if engine is not None and hasattr(engine, "declared_vs_code"):
        for fname in fixture_files:
            with open(pkg.path("fixtures", fname), encoding="utf-8") as fh:
                fixture = json.load(fh)
            try:
                delta = engine.declared_vs_code(fixture)
            except Exception:  # noqa: BLE001
                delta = None
            if delta:
                formula_audit.append({"fixture": fname.replace(".json", ""), **delta})

    passed = sum(1 for r in results if r.status == "pass")
    failed = sum(1 for r in results if r.status == "fail")
    errored = sum(1 for r in results if r.status == "error")
    nocomp = sum(1 for r in results if r.status == "no-comparison")

    report = ParityReport(
        package=pkg.id,
        generated_at=now_iso(),
        tolerance=tolerance,
        fixtures=results,
        summary={
            "total": len(results),
            "pass": passed,
            "fail": failed,
            "error": errored,
            "no_comparison": nocomp,
            "python_engine": bool(engine is not None and hasattr(engine, "calculate")),
            "guardian_block": block if has_block else "",
            "three_way": sum(1 for r in results if r.expected and r.python and r.guardian),
            "output_schema": schema_iri if output_schema is not None else "",
            "undeclared_fields": undeclared_by_fixture,
            "formula_audit": formula_audit,
            "formula_audit_max_delta_pct": max(
                (abs(f.get("ef_delta_pct", 0.0)) for f in formula_audit), default=0.0
            ),
        },
        status="pass" if (results and failed == 0 and errored == 0 and nocomp == 0) else ("fail" if failed or errored else "warn"),
    )
    write_json(pkg.report_file("parity.json"), report)

    headline = (
        f"{passed} of {len(results)} fixtures in agreement"
        + (f", {failed} divergent" if failed else "")
        + (f", {errored} in error" if errored else "")
        + (f", {nocomp} not comparable" if nocomp else "")
    )
    return Stage(
        id=stage_id,
        name="Parity gate" if stage_id == "S4" else "Transfer parity gate",
        mode="deterministic",
        status=report.status,
        headline=headline,
        metrics=report.summary,
        artefacts=["reports/parity.json"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G4-PARITY" if stage_id == "S4" else "G8-PARITY",
    )
