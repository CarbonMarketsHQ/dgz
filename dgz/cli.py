"""dgz, the methodology digitisation engine.

    dgz init <package> --pdf <methodology.pdf> [--tool <tool.pdf>]... [--artifact <x.xlsx>]
    dgz fetch <package>        download a package's pinned public inputs
    dgz run <package>          every stage, in order, stopping at a failed gate
    dgz ingest|extract|coverage|calc|parity|schemas|guardian|handoff <package>
    dgz sync <package> --bundle <candidate.policy>
    dgz lint <bundle>...       policy linter, standalone
    dgz rules                  the lint rule catalogue
    dgz skills list|install    the agent skills that ship with dgz
    dgz setup                  install gdn, log in, install both skill sets, then check
    dgz doctor                 check gdn, the Guardian login, the model key and tools
    dgz report <package>       rebuild reports/run.json from stage outputs

The only inputs a user supplies are the methodology PDF, the tool PDFs it
cites, and the standard's calculation workbook when one exists. Everything
else is derived.

Stages run in order. A gate that fails stops the run, because a stage built on
an unverified one is worse than no stage at all. `--continue-on-fail` overrides
that for inspection.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional

from . import __version__
from .config import setting
from .contracts import Gate, Package, RunReport, Stage, now_iso, read_json, write_json

ENGINE_VERSION = __version__

STAGE_ORDER = ("ingest", "extract", "coverage", "calc", "parity", "schemas", "guardian", "lint", "handoff")

GATE_DEFS: Dict[str, Dict[str, str]] = {
    "G0-PARSE": {
        "stage": "S0",
        "name": "Parse completeness",
        "rule": "Each supplied document produced text with page references retained.",
    },
    "G1-PROVENANCE": {
        "stage": "S1",
        "name": "Provenance",
        "rule": "Each registry record cites the page it was taken from. Records that cannot be referenced to a page are excluded from the registry.",
    },
    "G2-COVERAGE": {
        "stage": "S2",
        "name": "Coverage",
        "rule": "Each numbered equation, parameter block and applicability clause in the source document is either mapped to a registry entry or recorded as an unresolved item.",
    },
    "G3-CALC": {
        "stage": "S3",
        "name": "Calculation runs",
        "rule": "The reference implementation executes each test fixture without raising an exception.",
    },
    "G4-PARITY": {
        "stage": "S4",
        "name": "Parity",
        "rule": "The reference implementation, the policy calculation block and the standard's published values agree within tolerance on each fixture.",
    },
    "G5-SCHEMA": {
        "stage": "S5",
        "name": "Schema contract",
        "rule": "Generated workbooks conform to the ten-column Guardian import contract and each applicability condition is bound to a schema field.",
    },
    "G6-GUARDIAN": {
        "stage": "S6",
        "name": "Guardian reachable",
        "rule": "Each step of the procedure has a corresponding REST endpoint available on the target instance.",
    },
    "G9-LINT": {
        "stage": "S9",
        "name": "Defect scan",
        "rule": "No defect class of critical severity is recorded against the candidate policy bundle.",
    },
}


def _load_stage(pkg: Package, name: str) -> Optional[Dict[str, Any]]:
    path = pkg.report_file("stages.json")
    if not os.path.exists(path):
        return None
    return (read_json(path) or {}).get(name)


def _save_stage(pkg: Package, name: str, stage: Stage) -> None:
    path = pkg.report_file("stages.json")
    data = read_json(path) if os.path.exists(path) else {}
    data[name] = json.loads(json.dumps(stage, default=lambda o: o.__dict__))
    write_json(path, data)


# --------------------------------------------------------------------------
# stages
# --------------------------------------------------------------------------


def stage_ingest(pkg: Package, args) -> Stage:
    from . import ingest

    return ingest.run(
        pkg,
        force=getattr(args, "force", False),
        methodology=getattr(args, "methodology_file", None),
    )


def stage_extract(pkg: Package, args) -> Stage:
    from . import extract

    return extract.run(
        pkg,
        limit=getattr(args, "limit", 0),
        # The parser defines --force; `reextract` was never a parsed attribute, so
        # --force silently returned the cached stage instead of re-running.
        force=getattr(args, "reextract", None) or getattr(args, "force", False),
        refresh=getattr(args, "refresh", False),
        model=getattr(args, "model", None),
        provider=getattr(args, "provider", None),
        allow_partial=getattr(args, "allow_partial", False),
    )


def stage_coverage(pkg: Package, args) -> Stage:
    from . import coverage

    return coverage.run(pkg)


def stage_calc(pkg: Package, args) -> Stage:
    """S3. The Python engine is authoritative; check it runs on every fixture."""
    from . import parity as parity_mod

    started = time.time()
    engine = parity_mod.load_python_engine(pkg)
    fixtures = sorted(f for f in os.listdir(pkg.fixtures) if f.endswith(".json")) if os.path.isdir(pkg.fixtures) else []
    ran, failed, errors = 0, 0, []
    for fname in fixtures:
        with open(pkg.path("fixtures", fname), encoding="utf-8") as fh:
            fixture = json.load(fh)
        if engine is None or not hasattr(engine, "calculate"):
            break
        try:
            engine.calculate(json.loads(json.dumps(fixture)))
            ran += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append(f"{fname}: {type(exc).__name__}: {exc}")

    present = engine is not None and hasattr(engine, "calculate")
    status = "pass" if (present and fixtures and not failed) else ("fail" if failed or not present else "warn")
    return Stage(
        id="S3",
        name="Calculation",
        mode="agent",
        status=status,
        headline=(
            f"{ran} of {len(fixtures)} fixtures executed"
            if present
            else "No reference implementation at calc/engine.py"
        ),
        metrics={"fixtures": len(fixtures), "ran": ran, "failed": failed, "errors": errors[:6]},
        artefacts=["calc/engine.py"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G3-CALC",
    )


def stage_parity(pkg: Package, args) -> Stage:
    from . import parity

    return parity.run(pkg, stage_id="S4", block=getattr(args, "block", "pp_er_calcs"),
                      bundle=getattr(args, "bundle", None))


def stage_schemas(pkg: Package, args) -> Stage:
    from . import schemagen

    return schemagen.run(pkg, methodology=getattr(args, "label", None))


def stage_guardian(pkg: Package, args) -> Stage:
    from . import guardian

    return guardian.run(
        pkg,
        base_url=getattr(args, "guardian_url", None),
        do_import=getattr(args, "import_schemas", False),
        policy=getattr(args, "policy", None),
        topic=getattr(args, "topic", None),
    )


def _is_bundle(path: str) -> bool:
    """An unzipped bundle directory, or a `.policy` archive."""
    from .lint import is_policy_archive

    if is_policy_archive(path):
        return True
    return os.path.exists(os.path.join(path, "policy.json")) and os.path.isdir(
        os.path.join(path, "schemas")
    )


def _bundle_name(path: str) -> str:
    """The name lint reports a bundle under: the file name, less `.policy` for an archive."""
    from .lint import is_policy_archive

    base = os.path.basename(os.path.abspath(path))
    return os.path.splitext(base)[0] if is_policy_archive(path) else base


def _reference_bundles(args) -> List[str]:
    """Bundles linted beside the candidate, for context: --reference, then every
    bundle in --corpus (or DGZ_CORPUS)."""
    refs: List[str] = [os.path.abspath(r) for r in (getattr(args, "reference", None) or [])]
    corpus = getattr(args, "corpus", None) or setting("DGZ_CORPUS")
    if corpus:
        corpus = os.path.abspath(os.path.expanduser(corpus))
        if not os.path.isdir(corpus):
            raise SystemExit(f"dgz: corpus {corpus} is not a directory")
        for d in sorted(os.listdir(corpus)):
            p = os.path.join(corpus, d)
            if _is_bundle(p):
                refs.append(p)
    for r in refs:
        if not _is_bundle(r):
            raise SystemExit(f"dgz: reference {r} is not a policy bundle (.policy file, or a "
                             f"directory with policy.json and schemas/)")
    return refs


def stage_lint(pkg: Package, args) -> Stage:
    from . import lint

    started = time.time()

    # The candidate is what the gate is about. Everything else is context, and a
    # gate that fails on a reference bundle's findings, or passes because it
    # scored a stale copy instead of the bundle being shipped, is measuring the
    # wrong artefact. `--bundle` names the release candidate. The package's own
    # policy/ is used when it is a bundle rather than a work copy.
    candidate = getattr(args, "bundle", None) or ""
    if candidate:
        candidate = os.path.abspath(candidate)
        if not _is_bundle(candidate):
            raise SystemExit(
                f"dgz: --bundle {candidate} is not a policy bundle "
                f"(a .policy file, or a directory with policy.json and schemas/)"
            )
    elif _is_bundle(pkg.policy):
        candidate = pkg.policy

    references = [r for r in _reference_bundles(args) if r != candidate]
    # A reference with the candidate's name is a snapshot of it, not an
    # independent reference. Never let it stand in for the candidate.
    cand_name = _bundle_name(candidate) if candidate else ""
    references = [r for r in references if _bundle_name(r) != cand_name]

    targets = ([candidate] if candidate else []) + references
    if not targets:
        raise SystemExit("dgz: nothing to lint; pass --bundle <candidate.policy>")

    report = lint.run(targets, out_path=pkg.report_file("lint.json"))

    own = [f for f in report.findings if not cand_name or f.target == cand_name]
    critical = sum(1 for f in own if f.severity == "critical")
    if not candidate:
        headline = (
            f"NO CANDIDATE BUNDLE: scored {len(report.findings)} findings across "
            f"{len(report.targets)} reference bundle(s) only; pass --bundle"
        )
        status = "warn"
    else:
        headline = (
            f"{len(own)} findings on {cand_name}, {critical} critical "
            f"({len(report.findings) - len(own)} more across "
            f"{len(references)} reference bundle(s))"
        )
        status = "fail" if critical else ("warn" if own else "pass")

    return Stage(
        id="S9",
        name="Defect scan",
        mode="deterministic",
        status=status,
        headline=headline,
        metrics={
            **report.summary,
            "candidate": cand_name,
            "candidate_findings": len(own) if candidate else 0,
            "candidate_critical": critical if candidate else 0,
            "references": len(references),
        },
        artefacts=["reports/lint.json"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G9-LINT",
    )


def stage_handoff(pkg: Package, args) -> Stage:
    """S10. What a project developer receives once the methodology is digital.

    The digitized package is the input to the developer workspace: schemas
    define what a developer uploads against, fixtures define what a correct
    submission looks like, and the gap register says what still needs a human.
    """
    started = time.time()
    manifest_path = pkg.path("schemas", "manifest.json")
    manifest = read_json(manifest_path) if os.path.exists(manifest_path) else {}
    coverage_path = pkg.report_file("coverage.json")
    cov = read_json(coverage_path) if os.path.exists(coverage_path) else {}

    workbooks = manifest.get("workbooks", [])
    handoff = {
        "generated_at": now_iso(),
        "package": pkg.id,
        "upload_targets": [
            {
                "schema": w.get("schema"),
                "workbook": w.get("file"),
                "fields": w.get("fields"),
                "accepts": "PDF, DOCX and XLSX project documents mapped to these fields",
            }
            for w in workbooks
        ],
        "worked_examples": sorted(f for f in os.listdir(pkg.fixtures) if f.endswith(".json"))
        if os.path.isdir(pkg.fixtures)
        else [],
        "open_questions_for_humans": (read_json(pkg.report_file("gaps.json")) or {}).get("summary", {}).get("open", 0)
        if os.path.exists(pkg.report_file("gaps.json"))
        else 0,
        "coverage": (cov.get("thresholds") or {}),
    }
    write_json(pkg.report_file("handoff.json"), handoff)
    return Stage(
        id="S10",
        name="Handoff",
        mode="deterministic",
        status="pass" if workbooks else "warn",
        headline=(
            f"{len(workbooks)} submission targets, "
            f"{len(handoff['worked_examples'])} worked examples"
        ),
        metrics={
            "upload_targets": len(workbooks),
            "worked_examples": len(handoff["worked_examples"]),
            "open_questions": handoff["open_questions_for_humans"],
        },
        artefacts=["reports/handoff.json"],
        duration_ms=int((time.time() - started) * 1000),
    )


STAGES = {
    "ingest": stage_ingest,
    "extract": stage_extract,
    "coverage": stage_coverage,
    "calc": stage_calc,
    "parity": stage_parity,
    "schemas": stage_schemas,
    "guardian": stage_guardian,
    "lint": stage_lint,
    "handoff": stage_handoff,
}


# --------------------------------------------------------------------------
# run manifest
# --------------------------------------------------------------------------


def build_run_report(pkg: Package) -> RunReport:
    stages_raw = read_json(pkg.report_file("stages.json")) if os.path.exists(pkg.report_file("stages.json")) else {}
    ordered = [stages_raw[k] for k in STAGE_ORDER if k in stages_raw]

    gates: List[Gate] = []
    for st in ordered:
        gid = st.get("gate")
        if not gid or gid not in GATE_DEFS:
            continue
        meta = GATE_DEFS[gid]
        gates.append(
            Gate(
                id=gid,
                stage=st.get("id", meta["stage"]),
                name=meta["name"],
                status=st.get("status", "skipped"),
                headline=st.get("headline", ""),
                detail={"rule": meta["rule"], **(st.get("metrics") or {})},
            )
        )

    index_path = pkg.path("parsed", "index.json")
    index = read_json(index_path) if os.path.exists(index_path) else {}
    docs = index.get("documents") or []
    tools_path = pkg.path("parsed", "tools.json")
    tools = read_json(tools_path) if os.path.exists(tools_path) else {}

    report = RunReport(
        package=pkg.id,
        methodology={
            "id": pkg.id,
            "title": _methodology_title(pkg, docs),
            "standard": _standard_for(pkg.id),
            "documents": [
                {"file": d.get("file"), "role": d.get("role"), "pages": d.get("pages"), "chars": d.get("chars")}
                for d in docs
            ],
            "referenced_tools": (tools.get("summary") or {}).get("referenced", 0),
        },
        generated_at=now_iso(),
        engine_version=ENGINE_VERSION,
        stages=[Stage(**{k: v for k, v in st.items() if k in Stage.__annotations__}) for st in ordered],
        gates=gates,
        totals=_totals(pkg, ordered),
    )
    write_json(pkg.report_file("run.json"), report)
    return report


def _methodology_title(pkg: Package, docs: List[Dict[str, Any]]) -> str:
    """The document's own first heading, kept as printed."""
    import re as _re

    for d in docs:
        if d.get("role") != "methodology":
            continue
        md = pkg.path(d.get("markdown") or "")
        if not os.path.exists(md):
            continue
        with open(md, encoding="utf-8") as fh:
            head = fh.read(6000)
        for line in head.splitlines():
            if not line.lstrip().startswith("#"):
                continue
            title = _re.sub(r"<[^>]+>", "", line)
            title = title.strip().strip("#").strip().strip("*").strip()
            if len(title) > 12:
                return title
    return pkg.id


def _standard_for(pkg_id: str) -> str:
    low = pkg_id.lower()
    if low.startswith("mecd") or low.startswith("gs"):
        return "Gold Standard"
    if low.startswith("vm") or low.startswith("vmd"):
        return "Verra"
    return "Unknown"


def _totals(pkg: Package, ordered: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_id = {st.get("id"): st for st in ordered}
    cov = (by_id.get("S2") or {}).get("metrics") or {}
    par = (by_id.get("S4") or {}).get("metrics") or {}
    sch = (by_id.get("S5") or {}).get("metrics") or {}
    lin = (by_id.get("S9") or {}).get("metrics") or {}
    ext = (by_id.get("S1") or {}).get("metrics") or {}
    gaps_path = pkg.report_file("gaps.json")
    gaps = (read_json(gaps_path) or {}).get("summary", {}) if os.path.exists(gaps_path) else {}

    return {
        "equations": ext.get("equations", 0),
        "parameters": ext.get("parameters", 0),
        "conditions": ext.get("applicability", 0),
        "switches": ext.get("switches", 0),
        "equation_coverage": cov.get("equation_coverage", 0),
        "parameter_coverage": cov.get("parameter_coverage", 0),
        "condition_coverage": cov.get("condition_coverage", 0),
        "schema_fields": sch.get("fields", 0),
        "fixtures": par.get("total", 0),
        "fixtures_agreeing": par.get("pass", 0),
        # the candidate's own findings: references are context, not the gate
        "lint_findings": lin.get("candidate_findings", lin.get("findings", 0)),
        "lint_critical": lin.get("candidate_critical", (lin.get("by_severity") or {}).get("critical", 0)),
        "open_gaps": gaps.get("open", 0),
        "duration_ms": sum(int(st.get("duration_ms") or 0) for st in ordered),
    }


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def cmd_init(args) -> int:
    pkg = Package(_resolve(args, must_exist=False)).ensure()
    copied = []
    for path in [args.pdf] + list(args.tool or []) + list(args.artifact or []):
        if not path:
            continue
        if not os.path.exists(path):
            print(f"  missing: {path}", file=sys.stderr)
            return 2
        dest = os.path.join(pkg.source, os.path.basename(path))
        shutil.copy2(path, dest)
        copied.append(os.path.basename(path))
    print(f"package {pkg.id} at {pkg.root}")
    for c in copied:
        print(f"  source/{c}")
    print("\nnext: dgz ingest " + os.path.relpath(pkg.root))
    return 0


def cmd_stage(args, name: str) -> int:
    pkg = Package(_resolve(args))
    stage = STAGES[name](pkg, args)
    _save_stage(pkg, name, stage)
    build_run_report(pkg)
    _print_stage(stage)
    return 0 if stage.status in ("pass", "warn") else 1


def cmd_run(args) -> int:
    pkg = Package(_resolve(args)).ensure()
    only = set(args.only.split(",")) if getattr(args, "only", None) else None
    failed = False
    for name in STAGE_ORDER:
        if only and name not in only:
            continue
        if getattr(args, "skip", None) and name in args.skip.split(","):
            continue
        stage = STAGES[name](pkg, args)
        _save_stage(pkg, name, stage)
        _print_stage(stage)
        if stage.status == "fail":
            failed = True
            if not args.continue_on_fail:
                print(f"\n  gate {stage.gate or stage.id} failed; stopping. "
                      f"Use --continue-on-fail to run the rest anyway.")
                break
    report = build_run_report(pkg)
    print("\n" + "-" * 74)
    t = report.totals
    print(f"  {report.methodology.get('title')}  ({report.methodology.get('standard')})")
    print(f"  equations {t['equations']}   parameters {t['parameters']}   conditions {t['conditions']}")
    print(f"  coverage  eq {t['equation_coverage']:.0%}  param {t['parameter_coverage']:.0%}  cond {t['condition_coverage']:.0%}")
    print(f"  fixtures  {t['fixtures_agreeing']}/{t['fixtures']} agree     schema fields {t['schema_fields']}")
    print(f"  gaps      {t['open_gaps']} open        lint {t['lint_findings']} findings ({t['lint_critical']} critical)")
    print(f"  reports   {os.path.relpath(pkg.reports)}")
    return 1 if failed else 0


def _template_spec(text: str, modules=None):
    """kind:standard:methodology -> tuple. Standards contain '+' (vcs+ccb.v4.4),
    so integrated modules are a separate --module flag rather than a suffix."""
    parts = text.split(":")
    if len(parts) != 3:
        raise SystemExit(f"bad --template {text!r}; want kind:standard:methodology")
    return parts[0], parts[1], parts[2], list(modules or [])


def cmd_hub(args) -> int:
    """Compare what a policy sends a registry against what the registry has.

    The registry publishes its own JSON Schema per template. Nothing in the
    submit path checks a policy against it -- otherJsonContents is an opaque
    blob and calculate-err reads only calculationInputs -- so a document can be
    two thirds empty and still be accepted with a 200 and a correct ER. This
    runs the policy's own transformation over a maximally answered document and
    reports the four-way split against the registry's field list.
    """
    import json as _json
    from . import hub, lint

    if not (args.template or args.template_file or args.spec):
        raise SystemExit("dgz hub: pass --template (registry API), --template-file (local) "
                         "or --spec (a Project Hub UI spec)")
    cache = args.cache or os.path.join(tempfile.gettempdir(), "dgz-hub-templates")
    base = args.base or setting("DGZ_HUB_BASE") or hub.DEFAULT_BASE
    # Say where fetched templates come from on every run that fetches one, on
    # stderr for a person and in the report for an agent. Informational only:
    # the exit code does not change.
    registry = {"environment": None, "host": None, "note": None}
    if (args.template and not (args.spec or args.template_file)) or args.baseline_template:
        registry = hub.registry_environment(base)
        if registry["note"]:
            print(f"dgz hub: note: {registry['note']}", file=sys.stderr)
    spec_fields = None
    spec_options = None
    if args.spec:
        try:
            spec_obj = hub.load_spec(args.spec)
            spec_fields = hub.spec_fields(spec_obj)
            spec_options = hub.spec_options(spec_obj)
        except (OSError, ValueError) as exc:
            print(f"dgz hub: {exc}", file=sys.stderr)
            return 2
        template = {}
        label = os.path.basename(args.spec)
        kind = args.kind or "project-description"
    elif args.template_file:
        template = hub.load_template(args.template_file)
        label = os.path.basename(args.template_file)
        kind = args.kind or "project-description"
    else:
        kind, standard, methodology, modules = _template_spec(args.template, args.module)
        template = hub.fetch_template(kind, standard, methodology, modules,
                                      base=base, cache_dir=cache)
        label = args.template

    graft = {}
    if args.graft:
        with open(args.graft, encoding="utf-8") as fh:
            raw = _json.load(fh)
        source = raw.get("document", raw)
        graft = {k: source[k] for k in hub.GRAFT_KEYS if k in source}

    results = []
    reference = hub.load_template(args.reference_payload) if getattr(args, "reference_payload", None) else None
    for target in args.targets:
        bundle = lint.Bundle(target)
        if getattr(args, "payload", None):
            # measure a payload the transformation already produced from a real document
            # (what the registry would receive), not the maximal document: the two can
            # differ by a third of the fields, and the real one is what the registry gets
            with open(args.payload, encoding="utf-8") as fh:
                payload = _json.load(fh)
            if isinstance(payload, dict) and isinstance(payload.get("payload"), dict):
                payload = payload["payload"]
            root, tag = None, "payload " + os.path.basename(args.payload)
            document = {"cert_type": payload.get("cert_type") if isinstance(payload, dict) else None}
        else:
            roots = hub.document_roots(bundle)
            root = args.root or _pick_root(bundle, roots, kind)
            if root not in bundle.schemas:
                print(f"  {bundle.name}: no document root found (pass --root <iri>)")
                continue
            blocks = hub.transformation_blocks(bundle)
            chosen = [b for b in blocks if b["tag"] == args.transformation] if args.transformation else \
                     [b for b in blocks if _looks_like(b["tag"], kind)]
            if not chosen:
                print(f"  {bundle.name}: no transformation matched (pass --transformation <tag>)")
                continue

            document = hub.maximal_document(bundle, root, graft=graft)
            branches = hub.cert_type_branches(chosen[0]["code"])
            cert = args.cert_type or graft.get("cert_type")
            if cert:
                document["cert_type"] = cert
            if branches and document.get("cert_type") not in branches:
                print(f"dgz hub: {bundle.name}: cert_type {document.get('cert_type')!r} matches no branch of "
                      f"{chosen[0]['tag']}; it would be measured through the fall-through branch",
                      file=sys.stderr)
                print(f"  -> pass --cert-type with one of: {', '.join(repr(b) for b in branches)}",
                      file=sys.stderr)
                return 2
            payload, error = hub.run_transformation(chosen[0]["code"], document)
            if error:
                print(f"  {bundle.name}: transformation THREW on a fully answered document")
                print(f"      {error.get('error')}")
                for line in error.get("stack", [])[:3]:
                    print(f"      {line.strip()}")
                results.append({"bundle": bundle.name, "error": error})
                continue

            tag = chosen[0]["tag"]

        report = hub.compare(payload, template, fields=spec_fields)
        own_meths = lint._own_methodologies(bundle)
        foreign = sorted({p for p in hub.payload_fields(payload, "")
                          if lint.foreign_segments(p, own_meths)})
        report["foreign_keys"] = foreign
        results.append({"bundle": bundle.name, "root": root, "transformation": tag,
                        "template": label, "cert_type": document.get("cert_type"),
                        **{k: v for k, v in report.items()}})
        print(f"  {bundle.name}  [{tag} -> {label}]")
        print(f"      registry fields        {report['registry_leaves']}")
        print(f"      filled                 {len(report['filled'])}   ({report['coverage']:.0f}%)")
        print(f"      empty   (blank value)  {len(report['empty'])}")
        print(f"      missing (key absent)   {len(report['missing'])}")
        print(f"      extra   (no such field){len(report['extra'])}")
        print(f"      foreign-methodology keys sent  {len(foreign)}"
              + (f"  e.g. {foreign[0]}" if foreign else ""))
        print("      by tab                         fields  filled  empty  missing")
        for tab, row in report["by_tab"].items():
            print(f"        {tab:<30} {row['fields']:>6}  {row['filled']:>6}  {row['empty']:>5}  {row['missing']:>7}")
        if report.get("by_section") and getattr(args, "sections", False):
            print("      by section")
            for sec, row in report["by_section"].items():
                print(f"        {sec:<10} {row['filled']:>3}/{row['fields']:<3} filled")

        # Field parity says every field exists. It does not say the rows line up.
        # A registry that models one table as several parallel arrays joins them on a
        # shared key, and an array short of a key value is well-formed, validates, and
        # silently empties the merge (rule H008). Diff the shape against a reference
        # payload known to calculate and only the real regressions survive.
        ragged = hub.key_parity(payload)
        if reference is not None:
            regressions = hub.key_parity_diff(payload, reference)
            print(f"      keyed arrays short vs reference  {len(regressions)}")
            for r in regressions:
                print(f"        {r['array']}  key {r['key']}  has {r['has']}, "
                      f"missing {r['missing']}  ({r['path']})")
            results[-1]["key_parity_regressions"] = regressions
        elif ragged:
            print(f"      keyed arrays not spanning their key  {len(ragged)}"
                  f"  (pass --reference-payload to cut this to real regressions)")
            results[-1]["key_parity"] = ragged

        if spec_options:
            # H022: an answer the registry form cannot show, because it is not an option key
            wrong = hub.check_options(payload, spec_options)
            print(f"      answers outside the form's options   {len(wrong)} of "
                  f"{sum(1 for p in spec_options)} option-bearing controls (H022)")
            for w in wrong[:12]:
                print(f"        {w['path']} = {w['value']!r}; {w['control']} keys {w['keys']}"
                      + ("  (case only)" if w["case_only"] else ""))
            results[-1]["options_outside"] = wrong

        if spec_fields is not None and (args.baseline_template or args.baseline_template_file):
            if args.baseline_template_file:
                base_t = hub.load_template(args.baseline_template_file)
                base_label = os.path.basename(args.baseline_template_file)
            else:
                bk, bs, bm, bmods = _template_spec(args.baseline_template, args.module)
                base_label = args.baseline_template
                base_t = hub.fetch_template(bk, bs, bm, bmods,
                                            base=base, cache_dir=cache)
            base_leaves = {hub.normalise_unit_keys(p) for p, v in hub.template_fields(base_t).items() if v["leaf"]}
            spec_leaves = {p for p, v in spec_fields.items() if v.get("leaf")}
            filled = set(report["filled"])
            shared, own = spec_leaves & base_leaves, spec_leaves - base_leaves
            print(f"      -- against {base_label}")
            print(f"      shared standard skeleton  {len(filled & shared)}/{len(shared)}   ({_pct(filled & shared, shared)})")
            print(f"      methodology-specific      {len(filled & own)}/{len(own)}   ({_pct(filled & own, own)})")
            results[-1].update(shared_filled=len(filled & shared), shared_total=len(shared),
                               own_filled=len(filled & own), own_total=len(own))
        elif args.baseline_template or args.baseline_template_file:
            if args.baseline_template_file:
                base_t = hub.load_template(args.baseline_template_file)
                base_label = os.path.basename(args.baseline_template_file)
            else:
                bk, bs, bm, bmods = _template_spec(args.baseline_template, args.module)
                base_label = args.baseline_template
                base_t = hub.fetch_template(bk, bs, bm, bmods,
                                            base=base, cache_dir=cache)
            split = hub.split_by_methodology(template, base_t)
            filled = set(report["filled"])
            shared, own = split["shared"], split["target_only"]
            print(f"      -- against {base_label}")
            print(f"      shared standard skeleton  {len(filled & shared)}/{len(shared)}"
                  f"   ({_pct(filled & shared, shared)})")
            print(f"      methodology-specific      {len(filled & own)}/{len(own)}"
                  f"   ({_pct(filled & own, own)})")
            results[-1]["shared_filled"] = len(filled & shared)
            results[-1]["shared_total"] = len(shared)
            results[-1]["own_filled"] = len(filled & own)
            results[-1]["own_total"] = len(own)
        print()

    if args.out:
        write_json(args.out, {"generated_at": now_iso(), "template": label,
                              "registry_base": base if registry["environment"] else None,
                              "registry_environment": registry["environment"],
                              "registry_note": registry["note"],
                              "results": results})
        print(f"  wrote {args.out}")
    worst = max((100 - r.get("coverage", 0) for r in results if "coverage" in r), default=0)
    return 1 if (args.fail_under and worst > (100 - args.fail_under)) else 0


def cmd_tree(args) -> int:
    """Dump a policy's form as a schema tree, or diff the same tree across two bundles."""
    import json as _json
    from . import lint, tree

    if args.diff:
        if len(args.targets) != 2 or not args.root:
            print("dgz tree: --diff takes two bundles and --root <schema name>", file=sys.stderr)
            print('  -> dgz tree --diff <bundleA> <bundleB> --root "VCS Project Description"', file=sys.stderr)
            return 2
        a, b = (lint.Bundle(t) for t in args.targets)
        try:
            d = tree.diff(a, b, args.root, args.depth)
        except LookupError as exc:
            print(f"dgz tree: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(_json.dumps({k: v for k, v in d.items() if k != "unified"}, indent=1))
            return 0
        print(f"  {d['root']}: {a.name} -> {b.name}")
        print(f"  {len(d['added'])} added, {len(d['removed'])} removed, {len(d['changed'])} changed")
        print("  section                          same  changed  added  removed")
        for top, row in sorted(d["by_section"].items()):
            print(f"    {top:<30} {row['same']:>5}  {row['changed']:>7}  {row['added']:>5}  {row['removed']:>7}")
        if args.unified:
            print()
            print("\n".join(d["unified"]))
        return 0

    if len(args.targets) != 2:
        print("dgz tree: pass a bundle and a root schema name", file=sys.stderr)
        print('  -> dgz tree <bundle> "VCS Project Description"', file=sys.stderr)
        return 2
    bundle = lint.Bundle(args.targets[0])
    if not bundle.schemas:
        print(f"dgz tree: {args.targets[0]}: no schemas/ (pass an unzipped .policy)", file=sys.stderr)
        return 2
    roots = tree.find_root(bundle, args.targets[1])
    if not roots:
        names = sorted({m.get("name") for m in bundle.schema_meta.values() if m.get("name")})
        import difflib
        close = ([n for n in names if args.targets[1].lower() in n.lower()]
                 or difflib.get_close_matches(args.targets[1], names, n=5, cutoff=0.5))[:5]
        print(f"dgz tree: no schema named {args.targets[1]!r}", file=sys.stderr)
        print(f"  -> try one of: {', '.join(close) if close else ', '.join(names[:5])}", file=sys.stderr)
        return 2
    for iri in roots:
        rows = tree.entries(bundle, iri, args.depth, leaves=args.leaves)
        if args.json:
            print(_json.dumps(rows, indent=1))
            continue
        print(f"# {args.targets[1]} {iri}")
        print("\n".join(tree.render(rows)))
    return 0


def _pct(a, b) -> str:
    return f"{100 * len(a) // max(1, len(b))}%"


def _looks_like(tag: str, kind: str) -> bool:
    want = "monitoring" if "monitoring" in kind else ("validation" if "validation" in kind else
           ("verification" if "verification" in kind else "pd"))
    tag = tag.lower()
    if want == "pd":
        return "pd_" in tag or tag.endswith("_pd") or "project_description" in tag
    return want in tag


def _pick_root(bundle, roots, kind: str):
    want = "monitoring_report" if "monitoring" in kind else "project_description"
    for iri, marks in roots.items():
        if any(m.endswith(want) for m in marks) and len(marks) > 1:
            return iri
    for iri, marks in roots.items():
        if any(m.endswith(want) for m in marks):
            return iri
    return next(iter(roots), None)


def cmd_practices(args) -> int:
    """Score bundles against Guardian's published best practices.

    The page states seven practices and no thresholds, so this compares a target
    against baselines the reader nominates with --baseline (methodologies already
    in production are the useful ones) and reports the distance. A practice
    nobody follows is reported as such rather than silently passed.
    """
    from . import lint

    bundles = [lint.Bundle(t) for t in args.targets]
    baselines = [lint.Bundle(t) for t in (args.baseline or [])]
    rows = [lint.practice_metrics(b) for b in bundles]
    base_rows = [lint.practice_metrics(b) for b in baselines]

    def best(metric: str) -> float:
        vals = [r.get(metric) or 0 for r in base_rows]
        return max(vals) if vals else 0

    width = max([len(r["name"]) for r in rows + base_rows] + [9])
    header = "  practice                          " + "".join(f"{r['name']:>{width + 2}}" for r in base_rows + rows)
    print(header)
    print("  " + "-" * (len(header) - 2))
    for number, title, metric, kind in lint.BEST_PRACTICES:
        cells = "".join(
            (f"{(r.get(metric) or 0):>{width + 2}.2f}" if kind == "ratio"
             else f"{(r.get(metric) or 0):>{width + 2},}")
            for r in base_rows + rows)
        suffix = " %" if kind == "ratio" else ""
        print(f"  {number}. {title + suffix:<30}{cells}")
    print()
    print(f"  {'fields':<34}" + "".join(f"{r['fields']:>{width + 2},}" for r in base_rows + rows))
    print(f"  {'  hidden by a condition (%)':<34}" + "".join(
        f"{r['conditionalVisibilityPct']:>{width + 2}}" for r in base_rows + rows))
    print(f"  {'  carrying a description (%)':<34}" + "".join(
        f"{r['documentedFieldsPct']:>{width + 2}}" for r in base_rows + rows))
    print(f"  {'math / customLogic blocks':<34}" + "".join(
        f"{str(r['mathBlocks']) + '/' + str(r['customLogicBlocks']):>{width + 2}}" for r in base_rows + rows))

    if base_rows:
        print("\n  Distance from the baseline:")
        for row in rows:
            gaps = []
            for number, title, metric, kind in lint.BEST_PRACTICES:
                if kind == "scale":
                    continue          # a smaller methodology is not a worse one
                target = best(metric)
                have = row.get(metric) or 0
                if target and have < target * 0.5:
                    fmt = (lambda v: f"{v:.2f}%") if kind == "ratio" else (lambda v: f"{v:,}")
                    gaps.append(f"{title} ({fmt(have)} vs {fmt(target)})")
            if gaps:
                for g in gaps:
                    print(f"    {row['name']}: {g}")
            else:
                print(f"    {row['name']}: at or near baseline on every measured practice")
        unmet = [t for _, t, m, _k in lint.BEST_PRACTICES
                 if not any((r.get(m) or 0) for r in base_rows + rows)]
        if unmet:
            print("\n  Followed by nobody measured here, baselines included:")
            for t in unmet:
                print(f"    - {t}")

    if args.out:
        write_json(args.out, {"baselines": base_rows, "targets": rows,
                              "practices": [
                                  {"number": n, "title": t, "metric": m, "kind": k}
                                  for n, t, m, k in lint.BEST_PRACTICES]})
        print(f"\n  written to {args.out}")
    return 0


def cmd_lint(args) -> int:
    from . import lint

    documents_map = None
    if getattr(args, "documents", None):
        docs = []
        for path in args.documents:
            with open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
            rec = rec.get("document", rec) if isinstance(rec, dict) else rec
            if isinstance(rec, dict):
                docs.append({**rec, "_label": os.path.basename(path)})
        documents_map = {_bundle_name(t): docs for t in args.targets}
    report = lint.run(args.targets, out_path=args.out, required_max=args.required_max,
                      documents_map=documents_map)
    for t in report.targets:
        print(f"  {t['name']:<14} {t['blocks']:>4} blocks  {t['schemas']:>4} schemas  "
              f"{t['findings']:>3} findings ({t['critical']} critical)")
    print()
    for f in sorted(report.findings, key=lambda x: ("critical", "high", "medium", "low").index(x.severity) if x.severity in ("critical", "high", "medium", "low") else 9):
        print(f"  [{f.severity:<8}] {f.rule}  {f.target:<12} {f.location[:38]:<40} {f.message}")
    print(f"\n  {report.summary['findings']} findings, {report.summary['rules_fired']}/{report.summary['rules_total']} rules fired")
    if args.out:
        print(f"  written to {args.out}")
    if args.fail_on:
        # A gate for build scripts: exit 1 when a finding at or above the given
        # severity fires on a rule not listed in --ignore (advisories the build
        # has already ruled on, e.g. D001 shared helpers).
        order = ("critical", "high", "medium", "low")
        floor = order.index(args.fail_on)
        ignore = {r.strip().upper() for r in (args.ignore or "").split(",") if r.strip()}
        gating = [f for f in report.findings
                  if f.severity in order and order.index(f.severity) <= floor and f.rule.upper() not in ignore]
        if gating:
            rules = sorted({f.rule for f in gating})
            print(f"  gate: {len(gating)} finding(s) at {args.fail_on} or above ({', '.join(rules)})")
            return 1
        print(f"  gate: nothing at {args.fail_on} or above"
              + (f" outside {', '.join(sorted(ignore))}" if ignore else ""))
    return 0


def cmd_sync(args) -> int:
    from . import sync

    pkg = Package(_resolve(args))
    try:
        out = sync.run(pkg, args.bundle, check=args.check)
    except sync.SyncError as exc:
        print(f"dgz sync: {exc}")
        return 1

    if out["in_step"]:
        print("  policy/blocks is in step with the candidate")
        return 0

    for kind in ("changed", "added", "removed"):
        for name in out[kind]:
            print(f"  {kind:8} {name}")
    if args.check:
        print(f"\n  {len(out['changed']) + len(out['added']) + len(out['removed'])} file(s) differ "
              f"from {out['bundle']}")
        print("  Gate results measured against these copies describe a different policy.")
        return 1
    print(f"\n  wrote {len(out['written'])} file(s) from {out['bundle']}")
    if out["backup"]:
        print(f"  previous copies: {out['backup']}")
    return 0


def cmd_render(args) -> int:
    from . import render

    try:
        out = render.run(
            Package(_resolve(args)),
            page=args.page,
            section=args.section,
            equation=args.equation,
            doc_id=args.doc,
            dpi=args.dpi,
            context=args.context,
        )
    except render.RenderError as exc:
        print(f"dgz render: {exc}")
        return 1
    if out.get("stale_registry"):
        print("  registry/equations.yaml was extracted from a different document than the\n"
              "  one in source/: this equation number resolves to a clause in the\n"
              "  superseded text. Re-run `dgz extract`, or pass --section / --page.\n")
    what = f" ({out['why']})" if out["why"] else ""
    print(f"  {out['doc']} page {', '.join(str(p) for p in out['pages'])}{what}")
    for f in out["files"]:
        print(f"    {f}")
    print("\n  Open the image. Extracted text loses the scope of a fraction bar;")
    print("  the page does not.")
    return 0


def cmd_report(args) -> int:
    pkg = Package(_resolve(args))
    report = build_run_report(pkg)
    print(json.dumps(report.totals, indent=2))
    return 0


# A package is named by path, or by name under a packages root. The root used to
# default to a relative path resolved against whatever directory the caller stood
# in, and a command given a name that did not exist there created an empty
# package, read nothing out of it and reported every block as "added". So: a
# path that exists is used as given, a name is looked up under one root, and a
# package that is not there is an error naming where dgz looked. Nothing is
# created except by `dgz init`.


def _packages_root(args) -> str:
    """--packages, then DGZ_PACKAGES, then ./packages."""
    explicit = getattr(args, "packages", None) or setting("DGZ_PACKAGES")
    return os.path.abspath(os.path.expanduser(explicit)) if explicit else os.path.abspath("packages")


def _resolve(args, must_exist: bool = True) -> str:
    """Locate a package directory, or fail saying where it looked.

    `must_exist=False` is for `dgz init`, which is creating the package.
    """
    name = args.package
    if os.path.isdir(name):
        return os.path.abspath(name)
    looks_like_path = os.sep in name or (os.altsep and os.altsep in name) or name.startswith(".")
    if looks_like_path:
        candidate = os.path.abspath(name)
    else:
        candidate = os.path.join(_packages_root(args), name)
    if os.path.isdir(candidate) or not must_exist:
        return candidate
    raise SystemExit(
        f"dgz: no package {name!r}\n"
        f"  looked in: {candidate}\n"
        f"  pass a package directory, or --packages <root> (or DGZ_PACKAGES) to name one by id"
    )


SYMBOL = {"pass": "ok", "warn": "warn", "fail": "FAIL", "skipped": "--", "pending": "..", "error": "ERR"}

# A run prints one line per stage and the only thing a reader is scanning for
# is which of them did not pass. Colour carries that at a glance; without it
# the FAIL sits in a wall of identical grey and has to be hunted for.
COLOUR = {
    "pass": "\033[38;5;149m",
    "warn": "\033[38;5;179m",
    "fail": "\033[38;5;210m",
    "error": "\033[38;5;210m",
    "skipped": "\033[38;5;244m",
    "pending": "\033[38;5;244m",
}
DIM, RESET = "\033[38;5;244m", "\033[0m"


def _tty() -> bool:
    """Colour when a person is watching. Honours NO_COLOR, and stays off when
    output is piped, so redirecting a run to a file gives clean text."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty()


def _print_stage(stage: Stage) -> None:
    mark = SYMBOL.get(stage.status, stage.status)
    if not _tty():
        print(f"  {stage.id:<4} {stage.name:<22} {mark:<5} {stage.headline}")
        return
    col = COLOUR.get(stage.status, "")
    print(f"  {DIM}{stage.id:<4}{RESET} {stage.name:<22} "
          f"{col}{mark:<5}{RESET} {DIM}{stage.headline}{RESET}")


def _add_stage_options(sp: argparse.ArgumentParser) -> None:
    """Options the pipeline stages read. `dgz run` and every per-stage command take
    the same set, so an option that works on `dgz extract` also works on a run."""
    g = sp.add_argument_group("ingest")
    g.add_argument("--force", action="store_true",
                   help="ingest: re-parse PDFs already parsed. extract: re-run instead of "
                        "returning the cached stage")
    g.add_argument(
        "--methodology-file",
        help="which PDF in source/ is the methodology. Required when more than one "
             "candidate is present: sort order is not a decision.",
    )
    g = sp.add_argument_group("extract")
    g.add_argument("--limit", type=int, default=0, help="cap extraction slices, for a quick pass")
    g.add_argument("--model", help="model to use instead of the configured one (also DGZ_MODEL)")
    g.add_argument("--provider", choices=("gemini", "azure"),
                   help="model API to call (default gemini; also DGZ_PROVIDER)")
    g.add_argument("--refresh", action="store_true",
                   help="bypass the model response cache and sample again. Without it a re-run "
                        "replays cached responses and is reproducible.")
    g.add_argument("--allow-partial", action="store_true",
                   help="write the registry even when slices failed. Off by default: a partial "
                        "extraction must not overwrite a complete one.")
    g = sp.add_argument_group("parity and schemas")
    g.add_argument("--block", default="pp_er_calcs",
                   help="policy block (policy/blocks/<name>.js) the parity stage runs "
                        "(default pp_er_calcs)")
    g.add_argument("--label", help="methodology label written into the schema workbooks "
                                   "(default: the package id, upper-cased)")
    g = sp.add_argument_group("guardian")
    g.add_argument("--guardian-url", help="Guardian API URL (default: gdn's stored profile or GUARDIAN_URL)")
    g.add_argument("--import-schemas", action="store_true",
                   help="import the generated workbooks into a policy topic (needs gdn login)")
    g.add_argument("--policy", help="with --import-schemas: the policy whose topic receives the schemas")
    g.add_argument("--topic", help="with --import-schemas: the topic id, instead of --policy")
    g = sp.add_argument_group("lint")
    g.add_argument("--bundle", help="the release candidate: a .policy file or unzipped bundle "
                                    "(default: the package's policy/ when it is a bundle)")
    g.add_argument("--reference", action="append",
                   help="a bundle linted beside the candidate for context (repeatable)")
    g.add_argument("--corpus", help="a directory of reference bundles (also DGZ_CORPUS)")


def cmd_rules(args) -> int:
    from . import catalogue

    out = catalogue.main(markdown=args.markdown, as_json=args.json)
    # The Markdown page already ends in a newline, so redirecting it to
    # docs/lint-rules.md reproduces the file byte for byte.
    sys.stdout.write(out if out.endswith("\n") else out + "\n")
    return 0


def cmd_fetch(args) -> int:
    from . import fetch

    try:
        return fetch.fetch(args.target, force=args.force)
    except fetch.FetchError as exc:
        print(f"dgz fetch: {exc}", file=sys.stderr)
        return 2


def cmd_skills_list(args) -> int:
    from . import skills

    try:
        rows = skills.bundled()
    except skills.SkillsError as exc:
        print(f"dgz skills: {exc}", file=sys.stderr)
        return 2
    for row in rows:
        desc = row["description"]
        first = desc.split(". ")[0].rstrip(".") + "." if desc else ""
        print(f"  {row['name']:<30} {first}")
    print(f"\n  {len(rows)} skills, from {skills.source_dir()}")
    print("  Install them with: dgz skills install [--agent claude-code|codex|agents] [--global] [--dest DIR]")
    return 0


def cmd_skills_install(args) -> int:
    from . import skills

    try:
        dest = skills.destination(args.agent, args.global_, args.dest)
        rows = skills.install(dest, force=args.force, version=__version__)
    except (skills.SkillsError, OSError) as exc:
        print(f"dgz skills: {exc}", file=sys.stderr)
        return 2
    for row in rows:
        print(f"  {row['status']:<10} {row['name']:<30} -> {row['path']}")
    kept = [r["name"] for r in rows if r["status"] == "kept"]
    if kept:
        print(f"\n  {', '.join(kept)}: edited since it was installed, or not installed by dgz, so left as it is.\n"
              "  Pass --force to replace it with the bundled version.", file=sys.stderr)
        return 1
    return 0


def cmd_doctor(args) -> int:
    from . import doctor

    return doctor.main()


def cmd_setup(args) -> int:
    from . import onboard

    return onboard.run(args)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="dgz", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"dgz {__version__}")
    parser.add_argument("--packages", default=None,
                        help="root that package names resolve under (default: DGZ_PACKAGES, "
                             "then ./packages). A package given as a path ignores it.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create a package from a methodology PDF")
    p_init.add_argument("package", help="package directory, or a name under --packages")
    p_init.add_argument("--pdf", required=True, help="the methodology PDF")
    p_init.add_argument("--tool", action="append", help="a tool PDF the methodology cites (repeatable)")
    p_init.add_argument("--artifact", action="append", help="the standard's calculation workbook (repeatable)")
    p_init.set_defaults(func=cmd_init)

    p_fetch = sub.add_parser("fetch", help="download a package's public inputs, pinned by SHA-256")
    p_fetch.add_argument("target", help="a directory holding sources.yaml, or the file itself")
    p_fetch.add_argument("--force", action="store_true", help="download again even when present")
    p_fetch.set_defaults(func=cmd_fetch)

    p_run = sub.add_parser("run", help="run every stage in order")
    p_run.add_argument("package")
    p_run.add_argument("--continue-on-fail", action="store_true",
                       help="run the remaining stages after a gate fails")
    p_run.add_argument("--only", help="comma-separated stage names to run")
    p_run.add_argument("--skip", help="comma-separated stage names to skip, e.g. guardian")
    _add_stage_options(p_run)
    p_run.set_defaults(func=cmd_run)

    # `lint` is both a stage and a standalone command. The standalone parser is
    # registered below and takes bundle paths rather than a package.
    for name in (n for n in STAGES if n != "lint"):
        sp = sub.add_parser(name, help=f"run the {name} stage only")
        sp.add_argument("package")
        _add_stage_options(sp)
        sp.set_defaults(func=lambda a, n=name: cmd_stage(a, n))

    p_lint = sub.add_parser("lint", help="scan policy bundles for defect classes")
    p_lint.add_argument("targets", nargs="+", help=".policy files or unzipped bundle directories")
    p_lint.add_argument("--out", help="write lint.json here")
    p_lint.add_argument(
        "--required-max", type=lambda v: float(v.rstrip("%")) / (100 if v.endswith("%") or float(v.rstrip("%")) > 1 else 1),
        default=None,
        help="H011: largest acceptable share of required fields per document, e.g. 0.25 or 25%% "
             "(default 25%%; Project Hub-bound policies should be near 0)",
    )
    p_lint.add_argument("--fail-on", choices=("critical", "high", "medium", "low"),
                        help="exit 1 if any finding at this severity or above fires (for build scripts)")
    p_lint.add_argument("--ignore", help="comma-separated rule ids the gate skips, e.g. D001,F004,U001")
    p_lint.add_argument("--documents", nargs="+", metavar="JSON",
                        help="test documents or registry payloads checked alongside every bundle "
                             "(H021 dates, X001 periods, R001); a Guardian request body's 'document' is used")
    p_lint.set_defaults(func=cmd_lint)

    p_prac = sub.add_parser(
        "practices",
        help="score bundles against Guardian's published digitalization best practices",
    )
    p_prac.add_argument("targets", nargs="+", help=".policy files or unzipped bundle directories")
    p_prac.add_argument("--baseline", action="append",
                        help="a bundle to compare against; repeatable "
                             "(use the methodologies already in production)")
    p_prac.add_argument("--out", help="write practices.json here")
    p_prac.set_defaults(func=cmd_practices)

    p_hub = sub.add_parser(
        "hub",
        help="compare what a policy sends a registry against the registry's own template",
    )
    p_hub.add_argument("targets", nargs="+", help=".policy files or unzipped bundle directories")
    p_hub.add_argument(
        "--template",
        help="kind:standard:methodology, e.g. project-description:vcs.v4.4:VM0047.v1.1",
    )
    p_hub.add_argument(
        "--template-file",
        help="a template read from disk instead of a registry API, for standards that do not "
             "publish one (Gold Standard); same shape as the API response",
    )
    p_hub.add_argument("--baseline-template-file", help="a baseline template read from disk")
    p_hub.add_argument("--kind", help="record type, when using --template-file")
    p_hub.add_argument(
        "--module", action="append", default=[],
        help="integrated module to include in the template, repeatable (e.g. VMD0055.v1.1)",
    )
    p_hub.add_argument(
        "--baseline-template",
        help="a second template to split shared standard fields from methodology-specific ones",
    )
    p_hub.add_argument("--base", default=None,
                       help="registry API base URL (default: DGZ_HUB_BASE, then Verra's Project Hub UAT API)")
    p_hub.add_argument("--cache", help="directory to cache fetched templates in")
    p_hub.add_argument("--root", help="document root schema IRI (default: auto-detect)")
    p_hub.add_argument("--transformation", help="transformationUIAddon tag (default: auto-detect)")
    p_hub.add_argument("--graft", help="a real fixture to borrow calculation inputs from")
    p_hub.add_argument("--cert-type", help="value for cert_type, when the transformation branches on it")
    p_hub.add_argument(
        "--reference-payload",
        help="a registry payload known to calculate; keyed sibling arrays are compared "
             "against its row coverage, so only genuine regressions are reported",
    )
    p_hub.add_argument(
        "--spec",
        help="a Project Hub UI spec (templates/get-templates-contents-by-entity-details, saved as "
             "{tabs:[{sectionPropertyName, schema, uiSchema}]}) used as the field list instead of "
             "the published template: only the fields the methodology's form renders, parameter "
             "cards expanded, section numbers kept",
    )
    p_hub.add_argument("--sections", action="store_true", help="with --spec, also print coverage per section number")
    p_hub.add_argument(
        "--payload",
        help="measure this registry payload (the transformation's output for a real document) "
             "instead of running the transformation over a maximally answered document",
    )
    p_hub.add_argument("--fail-under", type=float, default=0.0, help="exit 1 if coverage falls below this")
    p_hub.add_argument("--out", help="write reports/hub.json")
    p_hub.set_defaults(func=cmd_hub)

    p_tree = sub.add_parser("tree", help="dump a policy's form as a schema tree, or diff it across two bundles")
    p_tree.add_argument("targets", nargs="+", help="<bundle> <root schema name>, or two bundles with --diff "
                                                   "(a bundle is a .policy file or an unzipped directory)")
    p_tree.add_argument("--diff", action="store_true", help="compare the --root schema across two bundles")
    p_tree.add_argument("--root", help="root schema name, with --diff")
    p_tree.add_argument("--depth", type=int, default=6, help="levels to descend (default 6)")
    p_tree.add_argument("--leaves", action="store_true", help="include answerable fields, not only sections")
    p_tree.add_argument("--unified", action="store_true", help="with --diff, also print a unified diff of the rendered trees")
    p_tree.add_argument("--json", action="store_true", help="machine-readable output")
    p_tree.set_defaults(func=cmd_tree)

    p_sync = sub.add_parser(
        "sync",
        help="refresh policy/blocks from the release candidate, so the gates score "
             "the bundle being shipped",
    )
    p_sync.add_argument("package")
    p_sync.add_argument("--bundle", required=True, help=".policy archive or unzipped bundle dir")
    p_sync.add_argument(
        "--check",
        action="store_true",
        help="report drift and exit non-zero instead of writing. For CI.",
    )
    p_sync.set_defaults(func=cmd_sync)

    p_ren = sub.add_parser(
        "render",
        help="render a methodology page as an image, to look at an equation rather than parse it",
    )
    p_ren.add_argument("package")
    p_ren.add_argument("--equation", help="equation number, e.g. 1")
    p_ren.add_argument("--section", help="clause number, e.g. 7.3.7.2")
    p_ren.add_argument("--page", type=int, help="PDF page number")
    p_ren.add_argument("--doc", help="document id (default: the methodology)")
    p_ren.add_argument("--dpi", type=int, default=160)
    p_ren.add_argument("--context", type=int, default=0, help="also render N pages either side")
    p_ren.set_defaults(func=cmd_render)

    p_rep = sub.add_parser("report", help="rebuild reports/run.json")
    p_rep.add_argument("package")
    p_rep.set_defaults(func=cmd_report)

    p_rules = sub.add_parser("rules", help="list the lint rules, or render docs/lint-rules.md")
    fmt = p_rules.add_mutually_exclusive_group()
    fmt.add_argument("--markdown", action="store_true", help="the full catalogue as Markdown")
    fmt.add_argument("--json", action="store_true", help="the catalogue's rules as JSON")
    p_rules.set_defaults(func=cmd_rules)

    p_sk = sub.add_parser("skills", help="list or install the agent skills that ship with dgz")
    sk = p_sk.add_subparsers(dest="skills_command", required=True)
    p_skl = sk.add_parser("list", help="list the bundled skills")
    p_skl.set_defaults(func=cmd_skills_list)
    p_ski = sk.add_parser("install", help="copy the bundled skills to where an agent reads them")
    p_ski.add_argument("--agent", choices=["claude-code", "codex", "agents"], default="claude-code",
                       help="claude-code: .claude/skills; codex and agents: .agents/skills (default: claude-code)")
    p_ski.add_argument("--global", dest="global_", action="store_true",
                       help="install under your home directory instead of the current directory")
    p_ski.add_argument("--dest", help="install into this directory instead; overrides --agent and --global")
    p_ski.add_argument("--force", action="store_true",
                       help="replace a skill that was edited since it was installed")
    p_ski.set_defaults(func=cmd_skills_install)

    p_doc = sub.add_parser("doctor", help="check gdn, the Guardian login, the model key and external tools")
    p_doc.set_defaults(func=cmd_doctor)

    p_set = sub.add_parser(
        "setup",
        help="install gdn, log in to Guardian and install both skill sets, then run doctor",
    )
    p_set.add_argument("--yes", action="store_true",
                       help="answer every question with its default, for agents and scripts")
    p_set.add_argument("--skip-gdn", action="store_true", help="do not install gdn")
    p_set.add_argument("--skip-login", action="store_true", help="do not run gdn login")
    p_set.add_argument("--skip-skills", action="store_true", help="do not install skills")
    p_set.add_argument("--skip-source", action="store_true", help="do not offer gdn source fetch")
    p_set.add_argument("--source", action="store_true",
                       help="run gdn source fetch (docs, block sources and the API spec)")
    p_set.add_argument("--source-full", action="store_true", help="run gdn source fetch --full")
    p_set.add_argument("--url", help="log in to this self-hosted Guardian instead of Managed Guardian Service")
    p_set.add_argument("--agent", choices=["claude-code", "codex", "agents"], default=None,
                       help="passed to both skills installs (default: claude-code)")
    p_set.add_argument("--global", dest="global_", action="store_true",
                       help="passed to both skills installs")
    p_set.add_argument("--dest", help="passed to both skills installs")
    p_set.add_argument("--force", action="store_true", help="passed to both skills installs")
    p_set.set_defaults(func=cmd_setup)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
