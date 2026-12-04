"""S5 Schema generation.

Turns the registry into Guardian-importable Excel workbooks. This is the most
mechanical step in the pipeline and the one most often left to improvisation,
so it is a script with a fixed column contract rather than a prompt.

Column contract, verified against production workbooks (GS PDD, VM0033 PDD):

    Required Field | Field Type | Parameter | Visibility | Question |
    Allow Multiple Answers | Answer | Default | Suggest | Key

Header block above it:

    <sheet name>
    Description   | <text>
    Schema Type   | Verifiable Credentials | Sub-Schema
    Tool          | (only for tool schemas)
    Tool Id       | (only for tool schemas)

Three workbooks come out, split by how each parameter gets its value:

    project-design      input, default and fixed parameters, switches, and one
                        attestation per applicability condition
    monitoring-report   monitored parameters for a reporting period
    emission-reduction  calculated parameters, one per equation output

Generating the attestation fields is what lets an applicability condition move
from 'unenforced' to a named schema field, so this stage writes that back into
registry/applicability.yaml.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .contracts import Package, Stage, now_iso, read_yaml, write_json, write_yaml

HEADER = [
    "Required Field",
    "Field Type",
    "Parameter",
    "Visibility",
    "Question",
    "Allow Multiple Answers",
    "Answer",
    "Default",
    "Suggest",
    "Key",
]

# Units that mean the quantity is a proportion rather than an amount.
FRACTION_HINTS = ("%", "fraction", "ratio", "proportion", "dimensionless")


def _sheet_name(raw: str) -> str:
    """Excel caps sheet names at 31 characters and bans a handful of glyphs."""
    clean = re.sub(r"[\[\]:*?/\\]", " ", raw).strip()
    clean = re.sub(r"\s+", " ", clean)
    return clean[:31] or "Sheet"


def _key(raw: str) -> str:
    k = re.sub(r"[^A-Za-z0-9]+", "_", (raw or "").strip()).strip("_").lower()
    return k or "field"


def _question(name: str, unit: str) -> str:
    label = (name or "").strip().rstrip(".")
    if unit and unit.lower() not in ("n/a", "none", "-"):
        return f"{label} ({unit})"
    return label


def _field_type(param: Dict[str, Any]) -> str:
    unit = (param.get("unit") or "").lower()
    kind = param.get("kind")
    if kind == "calculated":
        return "Number"
    if any(h in unit for h in FRACTION_HINTS):
        return "Number"
    if unit in ("years", "year", "count", "number", "devices"):
        return "Integer"
    if "date" in (param.get("name") or "").lower():
        return "Date"
    return "Number" if unit else "String"


class Workbook:
    """A Guardian schema workbook under construction."""

    def __init__(self, name: str, description: str, schema_type: str = "Verifiable Credentials"):
        self.name = name
        self.description = description
        self.schema_type = schema_type
        self.rows: List[List[Any]] = []
        self.enums: Dict[str, List[str]] = {}

    def add_help(self, text: str) -> None:
        self.rows.append(["No", "Help Text", "", "", text, "No", "", "", "", ""])

    def add_field(
        self,
        key: str,
        question: str,
        field_type: str = "String",
        required: bool = False,
        answer: Any = "",
        default: Any = "",
        parameter: str = "",
        visibility: str = "",
        multiple: bool = False,
    ) -> None:
        self.rows.append(
            [
                "Yes" if required else "No",
                field_type,
                parameter,
                visibility,
                question,
                "Yes" if multiple else "No",
                answer if answer is not None else "",
                default if default is not None else "",
                "",
                key,
            ]
        )

    def add_enum(self, key: str, question: str, options: List[str], required: bool = False) -> None:
        enum_sheet = _sheet_name(f"{key} (enum)")
        self.enums[enum_sheet] = options
        self.add_field(
            key=key,
            question=question,
            field_type="Enum",
            required=required,
            parameter=enum_sheet,
            answer=options[0] if options else "",
        )

    def save(self, path: str) -> str:
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = _sheet_name(self.name)
        ws.append([self.name])
        ws.append(["Description", self.description])
        ws.append(["Schema Type", self.schema_type])
        ws.append(["Tool", ""])
        ws.append(["Tool Id", ""])
        ws.append(HEADER)
        for row in self.rows:
            ws.append(row)

        for sheet_name, options in self.enums.items():
            es = wb.create_sheet(_sheet_name(sheet_name))
            es.append([self.name, sheet_name])
            es.append(["Field name", "Field description"])
            for opt in options:
                es.append([opt, ""])

        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        wb.save(path)
        return path


def _switch_options(switch: Dict[str, Any]) -> List[str]:
    opts = [str(o).strip() for o in (switch.get("options") or []) if str(o).strip()]
    return opts[:60]


def build_project_design(
    parameters: List[Dict[str, Any]],
    switches: List[Dict[str, Any]],
    conditions: List[Dict[str, Any]],
    methodology: str,
) -> Tuple[Workbook, Dict[str, str]]:
    wb = Workbook(
        f"{methodology} Project Design",
        f"Project design inputs, selected options and applicability attestations for {methodology}.",
    )
    enforcement: Dict[str, str] = {}

    wb.add_help("Project identification")
    wb.add_field("project_id", "Project identifier", "String", required=True, answer="example")
    wb.add_field("project_title", "Project title", "String", required=True, answer="example")
    wb.add_field("crediting_period_start", "Crediting period start", "Date")
    wb.add_field("crediting_period_end", "Crediting period end", "Date")

    if switches:
        wb.add_help("Methodology options")
        for sw in switches:
            options = _switch_options(sw)
            if not options:
                continue
            key = _key(sw.get("id") or sw.get("name") or "")
            wb.add_enum(key, sw.get("name") or key, options, required=True)
            enforcement[f"switch:{sw.get('id')}"] = key

    design = [p for p in parameters if p.get("kind") in ("input", "default", "fixed")]
    if design:
        wb.add_help("Design parameters, defaults and fixed values")
        for p in design:
            key = _key(p.get("id") or "")
            wb.add_field(
                key=key,
                question=_question(p.get("name") or key, p.get("unit") or ""),
                field_type=_field_type(p),
                required=p.get("kind") == "input",
                default=p.get("value") if p.get("value") is not None else "",
                answer=p.get("value") if p.get("value") is not None else "",
            )

    if conditions:
        wb.add_help("Applicability, scope and eligibility attestations")
        for c in conditions:
            key = "attest_" + _key(c.get("id") or "")
            statement = (c.get("statement") or "").strip()
            wb.add_field(
                key=key,
                question=(statement[:240] or key),
                field_type="Boolean",
                required=True,
            )
            enforcement[c.get("id") or ""] = key

    return wb, enforcement


def build_monitoring_report(parameters: List[Dict[str, Any]], methodology: str) -> Workbook:
    wb = Workbook(
        f"{methodology} Monitoring Report",
        f"Monitored values for one reporting period under {methodology}.",
    )
    wb.add_help("Reporting period")
    wb.add_field("monitoring_period_start", "Monitoring period start", "Date", required=True)
    wb.add_field("monitoring_period_end", "Monitoring period end", "Date", required=True)

    monitored = [p for p in parameters if p.get("kind") == "monitored"]
    if monitored:
        wb.add_help("Monitored parameters")
    for p in monitored:
        key = _key(p.get("id") or "")
        indexed = bool(p.get("index"))
        wb.add_field(
            key=key,
            question=_question(p.get("name") or key, p.get("unit") or ""),
            field_type=_field_type(p),
            required=True,
            multiple=indexed,
        )
    return wb


def build_emission_reduction(
    parameters: List[Dict[str, Any]], equations: List[Dict[str, Any]], methodology: str
) -> Workbook:
    wb = Workbook(
        f"{methodology} Emission Reduction",
        f"Calculated results for {methodology}. Written by the calculation block.",
    )
    wb.add_help("Calculated results")

    seen = set()
    calculated = [p for p in parameters if p.get("kind") == "calculated"]
    for p in calculated:
        key = _key(p.get("id") or "")
        if key in seen:
            continue
        seen.add(key)
        wb.add_field(
            key=key,
            question=_question(p.get("name") or key, p.get("unit") or ""),
            field_type="Number",
        )

    # Every equation output must have somewhere to land, or the calculation
    # will write a field the schema rejects.
    for eq in equations:
        out = str(eq.get("output") or "").strip()
        if not out:
            continue
        key = _key(out)
        if key in seen:
            continue
        seen.add(key)
        num = eq.get("number") or ""
        label = eq.get("name") or out
        wb.add_field(
            key=key,
            question=f"{label}" + (f" (Eq. {num})" if num else ""),
            field_type="Number",
        )
    return wb


def run(pkg: Package, methodology: Optional[str] = None) -> Stage:
    started = time.time()
    parameters = read_yaml(pkg.parameters_file())
    equations = read_yaml(pkg.equations_file())
    switches = read_yaml(pkg.switches_file())
    conditions = read_yaml(pkg.applicability_file())
    label = methodology or pkg.id.replace("-", " ").upper()

    design_wb, enforcement = build_project_design(parameters, switches, conditions, label)
    mr_wb = build_monitoring_report(parameters, label)
    er_wb = build_emission_reduction(parameters, equations, label)

    written: List[Dict[str, Any]] = []
    for wb, fname in (
        (design_wb, "project-design.xlsx"),
        (mr_wb, "monitoring-report.xlsx"),
        (er_wb, "emission-reduction.xlsx"),
    ):
        path = wb.save(pkg.path("schemas", fname))
        written.append(
            {
                "file": f"schemas/{fname}",
                "schema": wb.name,
                "fields": sum(1 for r in wb.rows if r[1] != "Help Text"),
                "sections": sum(1 for r in wb.rows if r[1] == "Help Text"),
                "enums": len(wb.enums),
                "bytes": os.path.getsize(path),
            }
        )

    # Close the enforcement loop the coverage gate complains about.
    enforced = 0
    for c in conditions:
        target = enforcement.get(c.get("id") or "")
        if target:
            c["enforced_by"] = "schema_field"
            c["target"] = f"project-design.{target}"
            enforced += 1
    if conditions:
        write_yaml(
            pkg.applicability_file(),
            conditions,
            "Generated by dgz extract; enforcement targets written by dgz schemas.",
        )

    manifest = {
        "generated_at": now_iso(),
        "package": pkg.id,
        "methodology": label,
        "workbooks": written,
        "column_contract": HEADER,
        "conditions_enforced": enforced,
        "conditions_total": len(conditions),
    }
    write_json(pkg.path("schemas", "manifest.json"), manifest)

    total_fields = sum(w["fields"] for w in written)
    return Stage(
        id="S5",
        name="Schemas",
        mode="deterministic",
        status="pass" if total_fields else "fail",
        headline=(
            f"3 workbooks, {total_fields} fields, "
            f"{enforced} of {len(conditions)} conditions bound to a field"
        ),
        metrics={
            "workbooks": len(written),
            "fields": total_fields,
            "enums": sum(w["enums"] for w in written),
            "conditions_enforced": enforced,
            "conditions_total": len(conditions),
            "design_fields": written[0]["fields"],
            "monitoring_fields": written[1]["fields"],
            "result_fields": written[2]["fields"],
        },
        artefacts=[w["file"] for w in written] + ["schemas/manifest.json"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G5-SCHEMA",
    )
