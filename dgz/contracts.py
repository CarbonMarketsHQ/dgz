"""Artefact contracts for the digitization engine.

Every stage reads and writes files under a package directory. This module is the
single definition of what those files contain. Stage code imports from here, and
anything that reads the reports (a dashboard, CI, another tool) can rely on the
JSON shapes these writers produce.

Package layout
--------------
    packages/<id>/
        source/         original PDFs, XLSX, DOCX
        parsed/         parser output: <doc>/<doc>.md + <doc>_meta.json
        registry/       parameters.yaml equations.yaml applicability.yaml switches.yaml
        calc/           engine.py  (authoritative Python implementation)
        fixtures/       <case>.json  inputs + expected answers
        schemas/        generated Guardian import workbooks (.xlsx) + exports (.json)
        policy/         policy.json + blocks/*.js
        reports/        run.json coverage.json parity.json lint.json gaps.json

Registry records are YAML lists of the dataclasses below. Reports are JSON
documents whose top-level shape is fixed by the `*Report` dataclasses.
"""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "1.0"

# --------------------------------------------------------------------------
# vocabularies
# --------------------------------------------------------------------------

# How a parameter gets its value.
PARAM_KINDS = ("monitored", "default", "fixed", "calculated", "input")

# What a gate did.
GATE_STATUSES = ("pass", "warn", "fail", "skipped")

# What a stage did.
STAGE_STATUSES = ("pass", "warn", "fail", "skipped", "pending")

# Who ran a stage.
STAGE_MODES = ("deterministic", "agent", "human")

# Typed gap kinds. Nothing is guessed; anything the extractor cannot resolve
# becomes one of these and waits for a named human.
GAP_KINDS = (
    "missing-parameter",
    "unmapped-equation",
    "unit-missing",
    "unit-mismatch",
    "ambiguous-clause",
    "contradiction",
    "unenforced-condition",
    "missing-provenance",
)

SEVERITIES = ("critical", "high", "medium", "low", "info")


# --------------------------------------------------------------------------
# provenance
# --------------------------------------------------------------------------


@dataclass
class Provenance:
    """Where a value came from in the source document.

    `page` is zero-indexed to match marker's `page_id`. `polygon` is marker's
    four-point hull in PDF points, kept verbatim so the viewer can draw it.
    """

    doc: str = ""
    page: Optional[int] = None
    polygon: Optional[List[List[float]]] = None
    section: str = ""
    snippet: str = ""

    def is_anchored(self) -> bool:
        return self.doc != "" and self.page is not None


# --------------------------------------------------------------------------
# registry records
# --------------------------------------------------------------------------


@dataclass
class Parameter:
    """One quantity the methodology names.

    Eight fields that matter, not thirty-five. `unit` is a string from a
    controlled vocabulary rather than a dimension vector; `index` names the
    axes the quantity varies over (fuel, year, device, stratum).
    """

    id: str
    name: str
    symbol: str = ""
    unit: str = ""
    kind: str = "input"
    index: List[str] = field(default_factory=list)
    normative_ref: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    value: Optional[float] = None
    schema_field: str = ""
    notes: str = ""


@dataclass
class Equation:
    """One numbered equation, stored as written plus a pointer to the code."""

    id: str
    number: str
    name: str = ""
    statement: str = ""
    latex: str = ""
    inputs: List[str] = field(default_factory=list)
    output: str = ""
    calc_fn: str = ""
    applies_when: List[str] = field(default_factory=list)
    normative_ref: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    notes: str = ""


@dataclass
class ApplicabilityCondition:
    """One eligibility or scope condition, and how the policy enforces it."""

    id: str
    statement: str
    kind: str = "eligibility"  # eligibility | scope | exclusion
    enforced_by: str = "unenforced"  # schema_field | switch | calc_guard | manual | unenforced
    target: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    notes: str = ""


@dataclass
class Switch:
    """A methodology option that turns equations on and off."""

    id: str
    name: str
    options: List[str] = field(default_factory=list)
    affects_equations: List[str] = field(default_factory=list)
    schema_field: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    notes: str = ""


# --------------------------------------------------------------------------
# gaps
# --------------------------------------------------------------------------


@dataclass
class Gap:
    """Something the extractor could not resolve. Typed, countable, greppable."""

    id: str
    kind: str
    title: str
    detail: str = ""
    severity: str = "medium"
    provenance: Provenance = field(default_factory=Provenance)
    status: str = "open"  # open | resolved | accepted
    resolved_by: str = ""
    resolved_at: str = ""
    resolution: str = ""


# --------------------------------------------------------------------------
# reports
# --------------------------------------------------------------------------


@dataclass
class Gate:
    """A deterministic check standing between two stages."""

    id: str
    stage: str
    name: str
    status: str = "skipped"
    headline: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Stage:
    id: str
    name: str
    mode: str
    status: str = "pending"
    headline: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)
    artefacts: List[str] = field(default_factory=list)
    duration_ms: int = 0
    gate: Optional[str] = None


@dataclass
class RunReport:
    """reports/run.json — the manifest the page renders as the spine."""

    schema_version: str = SCHEMA_VERSION
    package: str = ""
    methodology: Dict[str, Any] = field(default_factory=dict)
    generated_at: str = ""
    engine_version: str = "0.1.0"
    stages: List[Stage] = field(default_factory=list)
    gates: List[Gate] = field(default_factory=list)
    totals: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CoverageItem:
    """One thing found in the source and its fate in the registry."""

    kind: str  # equation | parameter | applicability | monitoring
    ref: str
    label: str = ""
    status: str = "gap"  # mapped | gap | out-of-scope
    target: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    note: str = ""


@dataclass
class CoverageReport:
    """reports/coverage.json — the S2 gate output."""

    schema_version: str = SCHEMA_VERSION
    package: str = ""
    generated_at: str = ""
    totals: Dict[str, Dict[str, int]] = field(default_factory=dict)
    items: List[CoverageItem] = field(default_factory=list)
    thresholds: Dict[str, float] = field(default_factory=dict)
    status: str = "skipped"


@dataclass
class FixtureResult:
    """One fixture run through every implementation the package has."""

    id: str
    label: str = ""
    expected: Dict[str, float] = field(default_factory=dict)
    python: Dict[str, float] = field(default_factory=dict)
    guardian: Dict[str, float] = field(default_factory=dict)
    deltas: Dict[str, Any] = field(default_factory=dict)
    status: str = "skipped"
    note: str = ""


@dataclass
class ParityReport:
    """reports/parity.json — S4 and S8 gate output, one file, three columns."""

    schema_version: str = SCHEMA_VERSION
    package: str = ""
    generated_at: str = ""
    tolerance: float = 1e-6
    implementations: List[str] = field(default_factory=lambda: ["expected", "python", "guardian"])
    fixtures: List[FixtureResult] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)
    status: str = "skipped"


@dataclass
class LintFinding:
    rule: str
    severity: str
    target: str
    location: str
    message: str
    evidence: str = ""
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LintRule:
    id: str
    title: str
    severity: str
    rationale: str
    count: int = 0


@dataclass
class LintReport:
    """reports/lint.json — runs standalone against any Guardian policy bundle."""

    schema_version: str = SCHEMA_VERSION
    generated_at: str = ""
    targets: List[Dict[str, Any]] = field(default_factory=list)
    rules: List[LintRule] = field(default_factory=list)
    findings: List[LintFinding] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GapReport:
    """reports/gaps.json — the typed gap register."""

    schema_version: str = SCHEMA_VERSION
    package: str = ""
    generated_at: str = ""
    gaps: List[Gap] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# io helpers
# --------------------------------------------------------------------------


def _plain(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _plain(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


def write_json(path: str, obj: Any) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(_plain(obj), fh, indent=2, ensure_ascii=False, sort_keys=False)
        fh.write("\n")
    return path


def read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_yaml(path: str, records: List[Any], header: str = "") -> str:
    import yaml

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        if header:
            for line in header.strip().splitlines():
                fh.write(f"# {line}\n".rstrip() + "\n")
            fh.write("\n")
        yaml.safe_dump(
            _plain(records), fh, sort_keys=False, allow_unicode=True, default_flow_style=False, width=100
        )
    return path


def read_yaml(path: str) -> List[Dict[str, Any]]:
    import yaml

    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or []


class Package:
    """Path resolution for one methodology package."""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.id = os.path.basename(self.root)

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    # directories
    @property
    def source(self) -> str:
        return self.path("source")

    @property
    def parsed(self) -> str:
        return self.path("parsed")

    @property
    def registry(self) -> str:
        return self.path("registry")

    @property
    def calc(self) -> str:
        return self.path("calc")

    @property
    def fixtures(self) -> str:
        return self.path("fixtures")

    @property
    def schemas(self) -> str:
        return self.path("schemas")

    @property
    def policy(self) -> str:
        return self.path("policy")

    @property
    def reports(self) -> str:
        return self.path("reports")

    # registry files
    def parameters_file(self) -> str:
        return self.path("registry", "parameters.yaml")

    def equations_file(self) -> str:
        return self.path("registry", "equations.yaml")

    def applicability_file(self) -> str:
        return self.path("registry", "applicability.yaml")

    def switches_file(self) -> str:
        return self.path("registry", "switches.yaml")

    # report files
    def report_file(self, name: str) -> str:
        return self.path("reports", name)

    def ensure(self) -> "Package":
        for d in (
            self.source,
            self.parsed,
            self.registry,
            self.calc,
            self.fixtures,
            self.schemas,
            self.policy,
            self.reports,
        ):
            os.makedirs(d, exist_ok=True)
        return self


def now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
