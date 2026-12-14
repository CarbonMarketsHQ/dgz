"""One firing case and one quiet case for every lint rule.

Each rule gets a small synthetic bundle that should make it fire, and a second
bundle that differs as little as possible and should not. The quiet case is the
one that catches a rule that has become too eager; the firing case catches one
that has stopped looking.

Test names follow `test_<RULE>_fires_...` and `test_<RULE>_quiet_...`, and the
last test in the file checks that every rule in the catalogue has both.

Three rules are not evaluated by `lint_bundle`:

    H008  keyed sibling arrays     dgz hub --reference-payload (hub.key_parity_diff)
    H022  answers outside options  dgz hub --spec (hub.check_options)
    H009  dead role grid           gdn policy visibility, at runtime against a live policy

H008 and H022 are tested here through the hub functions that evaluate them.
H009 has nothing in dgz to call, so it is checked only for being documented as
runtime-only and left out of the firing/quiet coverage count.

All data here is synthetic. Methodology codes (VM0047, VM0048, VMD0055) appear
only where a rule reads them as tokens.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dgz import hub, lint  # noqa: E402

RUNTIME_ONLY = {"H009"}


# --------------------------------------------------------------------------- helpers


def make_bundle(tmp_path, schemas: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
                blocks: Iterable[Dict[str, Any]] = (), name: str = "Synthetic test policy") -> lint.Bundle:
    """Write an unzipped policy bundle in Guardian's export shape and load it.

    schemas: {iri: (schema name, JSON-schema document)}
    blocks:  children of the root interfaceContainerBlock
    """
    root = str(tmp_path)
    os.makedirs(os.path.join(root, "schemas"), exist_ok=True)
    for i, (iri, (sname, doc)) in enumerate((schemas or {}).items()):
        with open(os.path.join(root, "schemas", "%d.json" % i), "w", encoding="utf-8") as fh:
            json.dump({"iri": iri, "name": sname, "document": json.dumps(doc)}, fh)
    policy = {"name": name, "config": {"blockType": "interfaceContainerBlock", "tag": "root",
                                       "children": list(blocks)}}
    with open(os.path.join(root, "policy.json"), "w", encoding="utf-8") as fh:
        json.dump(policy, fh)
    return lint.Bundle(root)


def field(desc: str, type_: str = "string", **extra: Any) -> Dict[str, Any]:
    comment = {"term": "x"}
    comment.update(extra.pop("comment", {}))
    out = {"type": type_, "description": desc, "$comment": json.dumps(comment)}
    out.update(extra)
    return out


def heading(text: str) -> Dict[str, Any]:
    return field(text, "null")


def obj(**props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": props}


def clb(tag: str, code: str, **extra: Any) -> Dict[str, Any]:
    blk = {"blockType": "customLogicBlock", "tag": tag, "expression": code}
    blk.update(extra)
    return blk


def math_block(tag: str, formulas: List[Dict[str, Any]], variables: Optional[List[Dict[str, Any]]] = None,
               outputs: Optional[List[Dict[str, Any]]] = None, code: str = "") -> Dict[str, Any]:
    payload: Dict[str, Any] = {"formulas": formulas, "variables": variables or [], "code": code}
    if outputs is not None:
        payload["outputs"] = outputs
    return {"blockType": "mathBlock", "tag": tag, "expression": payload}


def transformation(code: str, tag: str = "pd_transformation") -> Dict[str, Any]:
    return {"blockType": "transformationUIAddon", "tag": tag, "expression": code}


def ids(findings: Iterable[Any]) -> List[str]:
    return [f.rule for f in findings]


def only(findings: Iterable[Any], rule: str) -> List[Any]:
    return [f for f in findings if f.rule == rule]


EMPTY = {"#x": ("X", obj())}


# --------------------------------------------------------------------------- U001


def test_U001_fires_on_numeric_field_without_unit(tmp_path):
    b = make_bundle(tmp_path, {"#s": ("Inputs", obj(fuel=field("Fuel used", "number")))})
    found = lint.rule_u001(b)
    assert ids(found) == ["U001"]
    assert found[0].data["numeric_fields"] == 1 and found[0].data["with_unit"] == 0


def test_U001_quiet_when_unit_declared(tmp_path):
    b = make_bundle(tmp_path, {"#s": ("Inputs", obj(fuel=field("Fuel used", "number", comment={"unit": "t"})))})
    assert lint.rule_u001(b) == []


# --------------------------------------------------------------------------- C001


def test_C001_fires_on_one_constant_with_two_values(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [clb("a", "const GWP_CH4 = 28;"), clb("b", "const GWP_CH4 = 25;")])
    found = lint.rule_c001(b)
    assert ids(found) == ["C001"]
    assert found[0].data == {"constant": "GWP_CH4", "values": ["25", "28"]}


def test_C001_quiet_when_values_agree(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [clb("a", "const GWP_CH4 = 28;"), clb("b", "const GWP_CH4 = 28.0;")])
    assert lint.rule_c001(b) == []


# --------------------------------------------------------------------------- F001 F002 F003 L001


def test_F001_fires_when_formulas_have_no_outputs(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m", [{"name": "er", "body": "a-b"}], outputs=[])])
    found = only(lint.rule_f001_f002_f003_l001(b), "F001")
    assert len(found) == 1 and found[0].data == {"formulas": 1, "outputs": 0}


def test_F001_quiet_when_outputs_declared(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m", [{"name": "er", "body": "a-b"}], outputs=[{"name": "er"}])])
    assert only(lint.rule_f001_f002_f003_l001(b), "F001") == []


def test_F002_fires_on_a_formula_body_in_two_blocks(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m1", [{"name": "be", "body": "a*b"}], outputs=[{}]),
                                      math_block("m2", [{"name": "pe", "body": "a*b"}], outputs=[{}])])
    found = only(lint.rule_f001_f002_f003_l001(b), "F002")
    assert len(found) == 1 and found[0].data["duplicate_bodies"] == 1


def test_F002_quiet_when_bodies_differ(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m1", [{"name": "be", "body": "a*b"}], outputs=[{}]),
                                      math_block("m2", [{"name": "pe", "body": "a*c"}], outputs=[{}])])
    assert only(lint.rule_f001_f002_f003_l001(b), "F002") == []


def test_F003_fires_on_one_name_with_two_bodies(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m1", [{"name": "er", "body": "be-pe"}], outputs=[{}]),
                                      math_block("m2", [{"name": "er", "body": "be-pe-le"}], outputs=[{}])])
    found = only(lint.rule_f001_f002_f003_l001(b), "F003")
    assert len(found) == 1 and found[0].data == {"formula": "er", "variants": 2}


def test_F003_quiet_when_the_same_name_has_one_body(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [math_block("m1", [{"name": "er", "body": "be-pe"}], outputs=[{}]),
                                      math_block("m2", [{"name": "er", "body": "be-pe"}], outputs=[{}])])
    assert only(lint.rule_f001_f002_f003_l001(b), "F003") == []


def test_L001_fires_when_procedural_code_dwarfs_formulas(tmp_path):
    code = "var x = 1;\n" * 2500  # 27,500 characters, no formulas
    found = only(lint.rule_f001_f002_f003_l001(make_bundle(tmp_path, EMPTY, [clb("calc", code)])), "L001")
    assert len(found) == 1 and found[0].data["procedural_chars"] == len(code)


def test_L001_quiet_on_a_small_block(tmp_path):
    code = "var x = 1;\n" * 100
    assert only(lint.rule_f001_f002_f003_l001(make_bundle(tmp_path, EMPTY, [clb("calc", code)])), "L001") == []


# --------------------------------------------------------------------------- E001

E001_BODY = (
    "function calc(d) {\n"
    "  const r1 = d.x / d.y;\n"
    "  const r2 = d.p / d.q;\n"
    "  const r3 = d.m / d.n;\n"
    "%s"
    "  done({ er: r1 + r2 + r3 });\n"
    "}\n"
) + "const padding = 0;\n" * 20


def test_E001_fires_on_unguarded_divisions(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [clb("calc", E001_BODY % "")])
    found = lint.rule_e001(b)
    assert ids(found) == ["E001"] and found[0].data["divisions"] == 3


def test_E001_quiet_with_a_finiteness_guard(tmp_path):
    guard = "  if (!Number.isFinite(r1 + r2 + r3)) throw new Error('non-finite');\n"
    assert lint.rule_e001(make_bundle(tmp_path, EMPTY, [clb("calc", E001_BODY % guard)])) == []


def test_E001_quiet_when_slashes_are_only_comments_strings_and_regexes(tmp_path):
    code = ("// see https://example.org/a/b/c\n"
            "/* a / b / c */\n"
            "const path = 'x/y/z/w';\n"
            "const re = /a\\/b/g;\n") + "const padding = 0;\n" * 25
    assert lint.count_divisions(code) == 0
    assert lint.rule_e001(make_bundle(tmp_path, EMPTY, [clb("calc", code)])) == []


# --------------------------------------------------------------------------- S001

OUT_SCHEMA = {"#out": ("ER", {"type": "object", "additionalProperties": False,
                              "properties": {"total": field("Total", "number")}})}


def test_S001_fires_on_a_write_the_output_schema_does_not_declare(tmp_path):
    b = make_bundle(tmp_path, OUT_SCHEMA, [clb("calc", "cs.total = 1;\ncs.extra_field = 2;", outputSchema="#out")])
    found = lint.rule_s001(b)
    assert ids(found) == ["S001"] and found[0].data["orphans"] == ["extra_field"]


def test_S001_quiet_when_every_write_is_declared(tmp_path):
    b = make_bundle(tmp_path, OUT_SCHEMA, [clb("calc", "cs.total = 1;", outputSchema="#out")])
    assert lint.rule_s001(b) == []


# --------------------------------------------------------------------------- A001


def test_A001_fires_on_two_keys_with_one_label(tmp_path):
    doc = obj(start={"type": "string", "title": "Project start date"},
              startDate={"type": "string", "title": "Project start date"})
    found = lint.rule_a001(make_bundle(tmp_path, {"#s": ("Details", doc)}))
    assert ids(found) == ["A001"] and found[0].data["keys"] == ["start", "startDate"]


def test_A001_quiet_when_labels_differ(tmp_path):
    doc = obj(start={"type": "string", "title": "Project start date"},
              end={"type": "string", "title": "Project end date"})
    assert lint.rule_a001(make_bundle(tmp_path, {"#s": ("Details", doc)})) == []


# --------------------------------------------------------------------------- R001

ER_SCHEMA = {"#er": ("Emission reduction", obj(**{"f%d" % i: field("Input %d" % i, "number") for i in range(10)}))}


def test_R001_fires_when_a_result_carries_none_of_its_inputs(tmp_path):
    docs = [{"_label": "er.json", "credentialSubject": [{"type": "#er", "f0": 1}]}]
    found = lint.rule_r001(make_bundle(tmp_path, ER_SCHEMA), docs)
    assert ids(found) == ["R001"] and found[0].data == {"declared": 10, "carried": 1}


def test_R001_quiet_when_the_result_carries_its_inputs(tmp_path):
    subject = {"type": "#er"}
    subject.update({"f%d" % i: i for i in range(10)})
    docs = [{"_label": "er.json", "credentialSubject": [subject]}]
    assert lint.rule_r001(make_bundle(tmp_path, ER_SCHEMA), docs) == []


# --------------------------------------------------------------------------- P001


def test_P001_fires_on_numeric_field_citing_nothing(tmp_path):
    b = make_bundle(tmp_path, {"#s": ("Inputs", obj(be=field("Baseline emissions", "number")))})
    found = lint.rule_p001(b)
    assert ids(found) == ["P001"] and found[0].data == {"numeric_fields": 1, "without_reference": 1}


def test_P001_quiet_when_field_cites_an_equation(tmp_path):
    b = make_bundle(tmp_path, {"#s": ("Inputs", obj(be=field("Baseline emissions (Eq. 4)", "number")))})
    assert lint.rule_p001(b) == []


# --------------------------------------------------------------------------- F004


def test_F004_fires_when_code_calls_an_undeclared_formula(tmp_path):
    blk = math_block("m", [{"name": "be", "params": ["a"], "body": "a"}], code="EQ('be', [a]); EQ('pe', [b]);")
    found = lint.rule_f004(make_bundle(tmp_path, EMPTY, [blk]))
    assert ids(found) == ["F004"] and found[0].data == {"missing": ["pe"]}


def test_F004_fires_on_a_documented_equation_nothing_executes(tmp_path):
    blk = math_block("m", [{"name": "be", "params": ["a"], "body": "a"},
                           {"name": "doc_pe", "description": "Eq. 7 project emissions", "body": "x"}],
                     code="EQ('be', [a]);")
    found = lint.rule_f004(make_bundle(tmp_path, EMPTY, [blk]))
    assert ids(found) == ["F004"] and found[0].data["equations"] == [7]


def test_F004_quiet_when_formulas_and_code_agree(tmp_path):
    blk = math_block("m", [{"name": "be", "params": ["a"], "body": "a", "description": "Eq. 7 baseline"}],
                     code="EQ('be', [a]);")
    assert lint.rule_f004(make_bundle(tmp_path, EMPTY, [blk])) == []


# --------------------------------------------------------------------------- X001


def test_X001_fires_on_a_literal_null_registry_column(tmp_path):
    code = "const row = { monitoringPeriod: null, value: 1 };\noutput.calculationInputs = row;"
    found = lint.rule_x001(make_bundle(tmp_path, EMPTY, [transformation(code)]))
    assert ids(found) == ["X001"] and found[0].data == {"check": "null_column", "columns": ["monitoringPeriod"]}


def test_X001_fires_on_a_one_year_period_that_misses_the_leap_day(tmp_path):
    docs = [{"vintagePeriods": [{"periodId": "1", "startDate": "2028-01-01", "endDate": "2028-12-30"}]}]
    found = lint.rule_x001(make_bundle(tmp_path, EMPTY), docs)
    assert ids(found) == ["X001"] and found[0].data["check"] == "leap_year" and found[0].data["days"] == 365


def test_X001_quiet_on_a_filled_column_and_a_whole_leap_year(tmp_path):
    code = "const row = { monitoringPeriod: period, value: 1 };\noutput.calculationInputs = row;"
    docs = [{"vintagePeriods": [{"periodId": "1", "startDate": "2028-01-01", "endDate": "2028-12-31"}]}]
    assert lint.rule_x001(make_bundle(tmp_path, EMPTY, [transformation(code)]), docs) == []


# --------------------------------------------------------------------------- K001


def test_K001_fires_on_a_literal_methodology_constant(tmp_path):
    found = lint.rule_k001(make_bundle(tmp_path, EMPTY, [clb("calc", "const e = EQ('embodied', [mass, 0.017]);")]))
    assert ids(found) == ["K001"] and found[0].data["literals"] == ["embodied(… 0.017 …)"]


def test_K001_quiet_on_identities_and_named_inputs(tmp_path):
    code = "const e = EQ('embodied', [mass, ef, 1, 1000]);\n// EQ('x', [a, 0.017])"
    assert lint.rule_k001(make_bundle(tmp_path, EMPTY, [clb("calc", code)])) == []


# --------------------------------------------------------------------------- Z001


def test_Z001_fires_on_a_long_chain_ending_in_zero(tmp_path):
    found = lint.rule_z001(make_bundle(tmp_path, EMPTY, [clb("calc", "const ef = firstNumber(d.a, d.b, d.c, 0);")]))
    assert ids(found) == ["Z001"] and found[0].data["chains"] == ["firstNumber(… 4 candidates … , 0)"]


def test_Z001_quiet_on_a_two_candidate_default(tmp_path):
    assert lint.rule_z001(make_bundle(tmp_path, EMPTY, [clb("calc", "const ef = firstNumber(d.a, 0);")])) == []


def test_Z001_quiet_on_a_reduce_whose_initial_value_is_zero(tmp_path):
    # The 0 is reduce's initial value; num() has its own arguments.
    code = "const total = rows.reduce((s, v) => s + num({ v }, 'value', 'rows'), 0);"
    assert lint.rule_z001(make_bundle(tmp_path, EMPTY, [clb("calc", code)])) == []


def test_Z001_fires_on_a_chain_with_a_nested_call(tmp_path):
    code = "const ef = firstNumber(d.a, pick(d.b, 1), 0);"
    found = lint.rule_z001(make_bundle(tmp_path, EMPTY, [clb("calc", code)]))
    assert found[0].data["chains"] == ["firstNumber(… 3 candidates … , 0)"]


# --------------------------------------------------------------------------- B001

COND_SCHEMA = {"#app": ("Applicability", obj(cond_3_2_7=field(
    "The project may use a representative sample in lieu of 100% metering.", "boolean")))}


def test_B001_fires_on_a_calculation_altering_condition_nobody_reads(tmp_path):
    found = lint.rule_b001(make_bundle(tmp_path, COND_SCHEMA, [clb("calc", "const er = be - pe;")]))
    assert ids(found) == ["B001"] and found[0].data["unused"] == ["cond_3_2_7"]


def test_B001_quiet_when_a_block_reads_the_condition(tmp_path):
    code = "const er = doc.cond_3_2_7 ? extrapolate(be) - pe : be - pe;"
    assert lint.rule_b001(make_bundle(tmp_path, COND_SCHEMA, [clb("calc", code)])) == []


# --------------------------------------------------------------------------- M001


def test_M001_fires_on_an_unresolvable_symbol(tmp_path):
    blk = math_block("m", [{"name": "er", "params": ["a"], "body": "\\mathrm{a} + \\mathrm{Unknown}"}])
    found = lint.rule_m001(make_bundle(tmp_path, EMPTY, [blk]))
    assert ids(found) == ["M001"] and found[0].data["unresolved"] == ["Unknown"]


def test_M001_quiet_when_the_symbol_is_declared_or_bound(tmp_path):
    blk = math_block("m", [{"name": "er", "params": ["a"], "body": "\\mathrm{a} + \\mathrm{Unknown}"},
                           {"name": "sum", "params": ["rows"],
                            "body": "\\mathrm{Map}(\\mathrm{rows}, \\mathrm{row} \\mapsto \\mathrm{row})"}],
                     variables=[{"name": "Unknown", "field": "document.x"}])
    assert lint.rule_m001(make_bundle(tmp_path, EMPTY, [blk])) == []


# --------------------------------------------------------------------------- V001

V_VARS = [{"name": n, "field": "document.be_y"} for n in ("E", "F", "B")]


def test_V001_fires_on_single_letter_padding_variables(tmp_path):
    blk = math_block("m", [{"name": "er", "params": ["x"], "body": "\\mathrm{x} * 2"}], variables=V_VARS,
                     code="EQ('er', [x]);")
    found = lint.rule_v001(make_bundle(tmp_path, EMPTY, [blk]))
    assert ids(found) == ["V001"] and found[0].data["names"] == ["E", "F", "B"]


def test_V001_quiet_when_an_executable_formula_uses_them(tmp_path):
    blk = math_block("m", [{"name": "er", "params": ["x"],
                            "body": "\\mathrm{E} + \\mathrm{F} + \\mathrm{B}"}], variables=V_VARS,
                     code="EQ('er', [x]);")
    assert lint.rule_v001(make_bundle(tmp_path, EMPTY, [blk])) == []


# --------------------------------------------------------------------------- D001

HELPER = ("function sumRows(rows, factor) {\n  let total = 0;\n"
          + "".join("  total += rows[%d].value * factor;\n" % i for i in range(12))
          + "  return total;\n}\n")


def test_D001_fires_on_a_helper_copied_into_two_blocks(tmp_path):
    code = HELPER + "done(sumRows(doc.rows, 1));\n"
    found = lint.rule_d001(make_bundle(tmp_path, EMPTY, [clb("pd_calc", code), clb("mr_calc", code)]))
    assert ids(found) == ["D001"] and found[0].data["function"] == "sumRows"
    assert found[0].data["blocks"] == ["mr_calc", "pd_calc"]


def test_D001_quiet_when_the_copies_differ(tmp_path):
    code = HELPER + "done(sumRows(doc.rows, 1));\n"
    other = code.replace("rows[11].value", "rows[11].amount")
    assert lint.rule_d001(make_bundle(tmp_path, EMPTY, [clb("pd_calc", code), clb("mr_calc", other)])) == []


# --------------------------------------------------------------------------- N001


def test_N001_fires_on_a_non_ascii_key_in_an_outbound_csv(tmp_path):
    code = r"const csv = toCsv([{ 'ΔCOLB,t': row.delta, 'year': row.year }]);"
    found = lint.rule_n001(make_bundle(tmp_path, EMPTY, [transformation(code)]))
    assert ids(found) == ["N001"] and found[0].data["key"] == "ΔCOLB,t"


def test_N001_quiet_on_an_ascii_key(tmp_path):
    code = "const csv = toCsv([{ 'deltaCOLB,t': row.delta, 'year': row.year }]);"
    assert lint.rule_n001(make_bundle(tmp_path, EMPTY, [transformation(code)])) == []


# --------------------------------------------------------------------------- BP001

REPORTS = {"#pd": ("Project Description", obj(title=field("Title"))),
           "#mr": ("Monitoring Report", obj(period=field("Period")))}


def test_BP001_fires_with_two_reports_and_no_validator(tmp_path):
    found = lint.rule_bp001(make_bundle(tmp_path, REPORTS))
    assert ids(found) == ["BP001"] and found[0].data["reportSchemas"] == ["Monitoring Report", "Project Description"]


def test_BP001_quiet_with_a_document_validator(tmp_path):
    blk = {"blockType": "documentValidatorBlock", "tag": "mr_check", "schema": "#mr"}
    assert lint.rule_bp001(make_bundle(tmp_path, REPORTS, [blk])) == []


# --------------------------------------------------------------------------- BP002


def _many_fields(n: int, hidden: int) -> Dict[str, Any]:
    props = {}
    for i in range(n):
        props["f%d" % i] = field("Question %d" % i, comment={"hidden": True} if i < hidden else {})
    return {"type": "object", "properties": props}


def test_BP002_fires_when_almost_nothing_is_conditional(tmp_path):
    found = lint.rule_bp002(make_bundle(tmp_path, {"#s": ("Form", _many_fields(200, 0))}))
    assert ids(found) == ["BP002"] and found[0].data["fields"] == 200 and found[0].data["hidden"] == 0


def test_BP002_quiet_when_enough_fields_are_conditional(tmp_path):
    assert lint.rule_bp002(make_bundle(tmp_path, {"#s": ("Form", _many_fields(200, 10))})) == []


# --------------------------------------------------------------------------- BP003

ARITH = "".join("const x%d = a%d * b%d;\n" % (i, i, i) for i in range(25))


def test_BP003_fires_on_arithmetic_with_no_declared_formula(tmp_path):
    found = lint.rule_bp003(make_bundle(tmp_path, EMPTY, [clb("calc", ARITH)]))
    assert ids(found) == ["BP003"] and found[0].data["operations"] == 25


def test_BP003_quiet_when_the_policy_declares_formulas(tmp_path):
    blocks = [clb("calc", ARITH), math_block("m", [{"name": "er", "params": ["a"], "body": "a"}])]
    assert lint.rule_bp003(make_bundle(tmp_path, EMPTY, blocks)) == []


# --------------------------------------------------------------------------- BP004


def test_BP004_fires_on_coordinates_as_plain_numbers(tmp_path):
    doc = obj(latitude=field("Latitude", "number"), longitude=field("Longitude", "number"))
    found = lint.rule_bp004(make_bundle(tmp_path, {"#loc": ("Location", doc)}))
    assert ids(found) == ["BP004"] and found[0].data["looseCoordinateFields"] == ["Location.latitude",
                                                                                   "Location.longitude"]


def test_BP004_quiet_when_a_geo_field_is_used(tmp_path):
    doc = obj(latitude=field("Latitude", "number"), longitude=field("Longitude", "number"),
              site=field("Site", "object", comment={"customType": "geo"}))
    assert lint.rule_bp004(make_bundle(tmp_path, {"#loc": ("Location", doc)})) == []


# --------------------------------------------------------------------------- BP005


def _tables(n: int, link: bool) -> Dict[str, Any]:
    props = {"t%d" % i: {"type": "array", "items": {"type": "object", "properties": {"v": field("Value")}}}
             for i in range(n)}
    if link:
        props["instanceId"] = field("Instance")
    return {"type": "object", "properties": props}


def test_BP005_fires_on_repeating_tables_with_no_instance_link(tmp_path):
    found = lint.rule_bp005(make_bundle(tmp_path, {"#s": ("Tables", _tables(20, False))}))
    assert ids(found) == ["BP005"] and found[0].data["repeatingTables"] == 20


def test_BP005_quiet_with_an_instance_link_field(tmp_path):
    assert lint.rule_bp005(make_bundle(tmp_path, {"#s": ("Tables", _tables(20, True))})) == []


# --------------------------------------------------------------------------- BP006


def test_BP006_fires_on_a_cell_title_without_a_question(tmp_path):
    doc = obj(g12={"type": "number", "title": "G12"})
    found = lint.rule_bp006(make_bundle(tmp_path, {"#s": ("Inputs", doc)}))
    assert ids(found) == ["BP006"] and found[0].data["fields"] == ["Inputs.g12 (G12)"]


def test_BP006_quiet_when_the_cell_title_has_a_description(tmp_path):
    doc = obj(g12={"type": "number", "title": "G12", "description": "Project area (ha)"})
    assert lint.rule_bp006(make_bundle(tmp_path, {"#s": ("Inputs", doc)})) == []


# --------------------------------------------------------------------------- BP007


def _shared(n: int) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    keys = {"k%d" % i: field("Shared %d" % i) for i in range(n)}
    return {"#pd": ("Project Description", obj(**dict(keys, pdOnly=field("PD only")))),
            "#mr": ("Monitoring Report", obj(**dict(keys, mrOnly=field("MR only"))))}


def test_BP007_fires_on_five_data_points_collected_twice(tmp_path):
    found = lint.rule_bp007(make_bundle(tmp_path, _shared(5)))
    assert ids(found) == ["BP007"] and found[0].data["count"] == 5


def test_BP007_quiet_below_five_shared_points(tmp_path):
    assert lint.rule_bp007(make_bundle(tmp_path, _shared(4))) == []


# --------------------------------------------------------------------------- H001

H001_CODE = ("const rules = [\n"
             "  { hub: 'otherJsonContents.vm0047v111.file', guardian: 'pd.file' },\n"
             "];")


def test_H001_fires_on_a_mapping_into_another_methodology(tmp_path):
    found = lint.rule_h001(make_bundle(tmp_path, EMPTY, [transformation(H001_CODE)], name="VM0048 synthetic"))
    assert ids(found) == ["H001"] and found[0].data["foreign"] == "vm0047" and found[0].data["own"] == ["vm0048"]


def test_H001_quiet_when_the_mapping_is_the_policys_own(tmp_path):
    assert lint.rule_h001(make_bundle(tmp_path, EMPTY, [transformation(H001_CODE)], name="VM0047 synthetic")) == []


# --------------------------------------------------------------------------- H002

H002_UNGUARDED = """for (const rule of rules) {
  let value = getByPath(doc, rule.guardian);
  if (rule.lowercase) value = value.toLowerCase();
  if (value === undefined) continue;
  setByPath(output, rule.hub, value);
}"""

H002_GUARDED = """for (const rule of rules) {
  let value = getByPath(doc, rule.guardian);
  if (value === undefined) continue;
  if (rule.lowercase) value = value.toLowerCase();
  setByPath(output, rule.hub, value);
}"""


def test_H002_fires_when_a_string_method_runs_before_the_guard(tmp_path):
    found = lint.rule_h002(make_bundle(tmp_path, EMPTY, [transformation(H002_UNGUARDED)]))
    assert ids(found) == ["H002"] and found[0].data["method"] == "toLowerCase" and found[0].data["line"] == 3


def test_H002_quiet_when_the_guard_comes_first(tmp_path):
    assert lint.rule_h002(make_bundle(tmp_path, EMPTY, [transformation(H002_GUARDED)])) == []


# --------------------------------------------------------------------------- H003

U1, U2, U3, U4 = ("#%08d-0000-4000-8000-000000000000" % i for i in range(1, 5))


def _h003_schemas() -> Dict[str, Tuple[str, Dict[str, Any]]]:
    details = {"type": "object", "$id": U2, "properties": {
        "kmlFile": {"type": "array", "items": {"type": "string"}, "$comment": json.dumps({})},
        "title": field("Project title")}}
    root = {"type": "object", "$id": U1, "properties": {
        "vcs_project_description": {"$ref": U3}, "otherJsonContents": field("x"), "calculationInputs": field("x")}}
    pd = {"type": "object", "$id": U3, "properties": {"projectDetails": {"$ref": U2}}}
    return {U1: ("Root", root), U2: ("Details", details), U3: ("PD", pd)}


H003_CODE = ("const rules = [\n"
             "  { hub: 'otherJsonContents.projectDetails.kml', guardian: 'vcs_project_description.projectDetails.kmlFile' },\n"
             "  { hub: 'otherJsonContents.projectDetails.title', guardian: 'vcs_project_description.projectDetails.%s' },\n"
             "];")


def test_H003_fires_on_a_rule_reading_an_undefined_path(tmp_path):
    found = lint.rule_h003(make_bundle(tmp_path, _h003_schemas(), [transformation(H003_CODE % "missing")]))
    assert ids(found) == ["H003"]
    assert [r["guardian"] for r in found[0].data["broken"]] == ["vcs_project_description.projectDetails.missing"]


def test_H003_quiet_when_every_path_exists_including_a_whole_array(tmp_path):
    assert lint.rule_h003(make_bundle(tmp_path, _h003_schemas(), [transformation(H003_CODE % "title")])) == []


# --------------------------------------------------------------------------- H004


def _h004_schemas(copy_params: bool) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    params = obj(**{"p%d" % i: field("Parameter %d" % i, "number") for i in range(20)})
    other = obj(**{"q%d" % i: field("Other %d" % i, "number") for i in range(20)})
    root = obj(otherJsonContents=field("x"), calculationInputs=field("y"),
               vmd0055={"$ref": "#params"}, vmd0003={"$ref": "#params" if copy_params else "#other"})
    return {"#root": ("Root", root), "#params": ("Module parameters", params), "#other": ("Other", other)}


def test_H004_fires_when_one_module_copies_anothers_parameters(tmp_path):
    found = lint.rule_h004(make_bundle(tmp_path, _h004_schemas(True)))
    assert ids(found) == ["H004"] and sorted(found[0].data["modules"]) == ["vmd0003", "vmd0055"]


def test_H004_quiet_when_module_parameter_sets_differ(tmp_path):
    assert lint.rule_h004(make_bundle(tmp_path, _h004_schemas(False))) == []


# --------------------------------------------------------------------------- H005


def test_H005_fires_on_boundary_underscores(tmp_path):
    bad = obj(**{"k%d" % i: field(t) for i, t in enumerate(
        ["C_AB_tree,i", "A_i", "E_BSL,FC,i,t", "APA_Udef (ha)", "AD_PA-UDef"])})
    found = lint.rule_h005(make_bundle(tmp_path, {"#bad": ("Cards", bad)}))
    assert ids(found) == ["H005"] and set(found[0].data["tokens"]) == {"C", "A", "E", "APA", "AD"}


def test_H005_quiet_on_underscores_inside_a_subscript(tmp_path):
    ok = obj(**{"k%d" % i: field(t) for i, t in enumerate(
        ["CAB_tree,i; CAB_tree,post,i", "U(CBB_nontree,i)", "CAB_nontree,i", "VCU_end of period", "GWP_CH4"])})
    assert lint.rule_h005(make_bundle(tmp_path, {"#ok": ("Cards", ok)})) == []


# --------------------------------------------------------------------------- H006


def test_H006_fires_on_description_unit_and_equation_in_one_label(tmp_path):
    doc = obj(p=field("Data / Parameter: A_i\nData unit: ha\nEquation(s): 3"))
    found = lint.rule_h006(make_bundle(tmp_path, {"#s": ("Parameters", doc)}))
    assert ids(found) == ["H006"] and found[0].data["count"] == 1


def test_H006_quiet_on_a_label_with_one_marker(tmp_path):
    doc = obj(p=field("Data unit: ha"))
    assert lint.rule_h006(make_bundle(tmp_path, {"#s": ("Parameters", doc)})) == []


# --------------------------------------------------------------------------- H007


def _h007_schemas(child_label: str) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    mon = obj(params=field(child_label))
    root = obj(otherJsonContents=field("x"), calculationInputs=field("y"),
               monitoring={"$ref": "#mon", "description": "5 Monitoring"})
    return {"#root": ("Root", root), "#mon": ("Monitoring", mon)}


def test_H007_fires_when_a_child_number_does_not_extend_its_parent(tmp_path):
    found = lint.rule_h007(make_bundle(tmp_path, _h007_schemas("3.3.2 Data and Parameters Monitored")))
    assert ids(found) == ["H007"]
    assert found[0].data["number"] == "3.3.2" and found[0].data["parent_number"] == "5"


def test_H007_quiet_when_the_child_extends_its_parent(tmp_path):
    assert lint.rule_h007(make_bundle(tmp_path, _h007_schemas("5.2 Data and Parameters Monitored"))) == []


# --------------------------------------------------------------------------- H008 (dgz hub)


def _arrays(**periods: List[int]) -> Dict[str, Any]:
    return {"calculationInputs": {name: [{"period": p} for p in ps] for name, ps in periods.items()}}


# The reference is ragged in a third array, as a real registry payload can be;
# key_shape classifies arrays only at nodes where some array is short.
REFERENCE = _arrays(riskMap=[1, 2], stratMap=[1, 2], baselineValidity=[1])


def test_H008_fires_on_a_keyed_array_short_where_the_reference_is_full(tmp_path):
    payload = _arrays(riskMap=[1, 2], stratMap=[1], baselineValidity=[1])
    found = hub.key_parity_diff(payload, REFERENCE)
    assert [(r["array"], r["key"], r["missing"]) for r in found] == [("stratMap", "period", [2])]


def test_H008_quiet_when_the_payload_matches_the_reference_shape(tmp_path):
    payload = _arrays(riskMap=[1, 2], stratMap=[1, 2], baselineValidity=[1])
    assert hub.key_parity_diff(payload, REFERENCE) == []


def test_H008_fires_against_a_fully_aligned_reference(tmp_path):
    """A reference whose keyed arrays all agree still marks them full."""
    reference = _arrays(riskMap=[1, 2], stratMap=[1, 2])
    payload = _arrays(riskMap=[1, 2], stratMap=[1])
    assert hub.key_parity(payload), "reference-free check sees the ragged pair"
    assert [r["array"] for r in hub.key_parity_diff(payload, reference)] == ["stratMap"]


# --------------------------------------------------------------------------- H009 (gdn, runtime)


def test_H009_is_runtime_only_and_says_so():
    """H009 needs a lifecycle run on a live policy (`gdn policy visibility`).

    A bundle cannot decide it: the grid shape that is dead for one role is the
    one that works for another. dgz carries the catalogue entry and no evaluator.
    """
    assert "H009" in lint.RULE_BY_ID
    assert not hasattr(lint, "rule_h009")
    if hasattr(lint, "load_catalogue"):
        entry = next(r for r in lint.load_catalogue()["rules"] if r["id"] == "H009")
    else:
        entry = vars(lint.RULE_BY_ID["H009"])
    text = " ".join(str(v) for v in entry.values())
    assert "gdn" in text, "the H009 catalogue entry should name the gdn command that evaluates it"


# --------------------------------------------------------------------------- H010


def test_H010_fires_when_sections_render_out_of_order(tmp_path):
    doc = obj(monitored=field("5.2 Data and Parameters Monitored", comment={"orderPosition": 0}),
              plan=field("5.3 Monitoring Plan", comment={"orderPosition": 1}),
              validation=field("5.1 Data and Parameters Available at Validation", comment={"orderPosition": 2}))
    found = lint.rule_h010(make_bundle(tmp_path, {"#m": ("Monitoring", doc)}))
    assert ids(found) == ["H010"] and found[0].data["rendered"] == ["5.2", "5.3", "5.1"]


def test_H010_quiet_when_positions_follow_the_numbers(tmp_path):
    doc = obj(validation=field("5.1 Data and Parameters Available at Validation", comment={"orderPosition": 0}),
              monitored=field("5.2 Data and Parameters Monitored", comment={"orderPosition": 1}),
              plan=field("5.3 Monitoring Plan", comment={"orderPosition": 2}))
    assert lint.rule_h010(make_bundle(tmp_path, {"#m": ("Monitoring", doc)})) == []


# --------------------------------------------------------------------------- H011


def _h011_schemas() -> Dict[str, Tuple[str, Dict[str, Any]]]:
    sub = {"type": "object", "properties": {"f%d" % i: field("q%d" % i) for i in range(10)},
           "required": ["f%d" % i for i in range(4)]}
    root = obj(otherJsonContents=field("x"), calculationInputs=field("y"),
               vcs_project_description={"$ref": "#sub"})
    return {"#root": ("Project Description Schema", root), "#sub": ("VCS PD", sub)}


def test_H011_fires_above_the_required_share(tmp_path):
    found = lint.rule_h011(make_bundle(tmp_path, _h011_schemas()), 0.25)
    assert ids(found) == ["H011"] and found[0].data["documents"][0]["required"] == 4


def test_H011_quiet_at_a_higher_threshold(tmp_path):
    assert lint.rule_h011(make_bundle(tmp_path, _h011_schemas()), 0.5) == []


# --------------------------------------------------------------------------- H012


def test_H012_fires_on_location_fields_without_geo_types(tmp_path):
    doc = obj(continent=field("Continent", comment={"customType": "enum"}),
              projectSiteCountryarea=field("Project Site Country/Area"),
              projectSiteStateprovince=field("Project Site State/Province", comment={"customType": "state"}),
              locatedAnnex=field("Is the project located in an Annex 1 country?"))
    found = lint.rule_h012(make_bundle(tmp_path, {"#l": ("Project Location", doc)}))
    assert ids(found) == ["H012"]
    assert sorted(f["key"] for f in found[0].data["fields"]) == ["continent", "projectSiteCountryarea"]


def test_H012_quiet_when_each_location_field_uses_its_geo_type(tmp_path):
    doc = obj(continent=field("Continent", comment={"customType": "continent"}),
              projectSiteCountryarea=field("Project Site Country/Area", comment={"customType": "country"}),
              projectSiteStateprovince=field("Project Site State/Province", comment={"customType": "state"}))
    assert lint.rule_h012(make_bundle(tmp_path, {"#l": ("Project Location", doc)})) == []


# --------------------------------------------------------------------------- H013


def test_H013_fires_on_a_cell_name_title(tmp_path):
    doc = obj(a=dict(field("Project area"), title="G5"))
    found = lint.rule_h013(make_bundle(tmp_path, {"#s": ("Inputs", doc)}))
    assert ids(found) == ["H013"] and found[0].data == {"count": 1, "total": 1}


def test_H013_quiet_on_a_worded_title(tmp_path):
    doc = obj(a=dict(field("Project area"), title="Project area"))
    assert lint.rule_h013(make_bundle(tmp_path, {"#s": ("Inputs", doc)})) == []


# --------------------------------------------------------------------------- H014

H014_CODE = """
setByPath(output, 'otherJsonContents.applicationOfMethodology.vm0047v111.file', x);
const r = { hub: 'otherJsonContents.quantification.netGHGemission.censusBased', guardian: null };
// setByPath(output, 'otherJsonContents.quantification.vm0047.commentedOut', x);
const id = 'vm0010-application_of_methodology-additionality-methods';
"""


def test_H014_fires_on_code_writes_and_concept_keys(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [transformation(H014_CODE)], name="VM0048 synthetic")
    found = lint.rule_h014(b)
    assert ids(found) == ["H014"] and set(found[0].data["tokens"]) == {"vm0047", "vm0047:census"}
    assert lint.rule_h001(b) == [], "H001 reads only mapping-table hub: paths"


def test_H014_quiet_for_the_methodology_that_owns_the_concepts(tmp_path):
    b = make_bundle(tmp_path, EMPTY, [transformation(H014_CODE)], name="VM0047 synthetic")
    assert lint.rule_h014(b) == []


# --------------------------------------------------------------------------- H015


def _unit_rows(inner_array: bool, hidden: bool = False) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    card = {"$id": "#card", "type": "object", "properties": {
        "description": field("Description"),
        "valuesApplied": ({"type": "array", "items": {"$ref": "#row"}} if inner_array else field("Value applied"))}}
    row = {"$id": "#row", "type": "object", "properties": {"year": field("Year")}}
    unit = {"$id": "#unit", "type": "object", "properties": {"calculationUnit": field("Unit"), "MPL": {"$ref": "#card"}}}
    mon = {"type": "object", "properties": {
        "dataAndParameterForMonitoring": {"type": "array", "items": {"$ref": "#unit"},
                                          "$comment": json.dumps({"hidden": True} if hidden else {})}},
        "$defs": {"#unit": unit, "#card": card, "#row": row}}
    return {"#mon": ("Monitoring", mon), "#unit": ("By unit", unit), "#card": ("Card", card), "#row": ("Row", row)}


def test_H015_fires_on_an_array_whose_rows_hold_arrays(tmp_path):
    found = lint.rule_h015(make_bundle(tmp_path, _unit_rows(True)))
    assert ids(found) == ["H015"] and found[0].data["inner"] == ["MPL.valuesApplied"]


def test_H015_quiet_once_the_inner_table_is_flattened(tmp_path):
    assert lint.rule_h015(make_bundle(tmp_path, _unit_rows(False))) == []


def test_H015_quiet_when_the_outer_array_is_hidden(tmp_path):
    assert lint.rule_h015(make_bundle(tmp_path, _unit_rows(True, hidden=True))) == []


# --------------------------------------------------------------------------- H016


def test_H016_fires_on_a_readonly_user_field(tmp_path):
    doc = obj(policyId={"type": "string", "readOnly": True},
              periodYears=field("Period (Years)", "number", readOnly=True, comment={"autocalculate": True}),
              start=field("Start date"))
    found = lint.rule_h016(make_bundle(tmp_path, {"#pd": ("Project Details", doc)}))
    assert ids(found) == ["H016"] and found[0].data["key"] == "periodYears"
    assert "autocalculate" in found[0].message


def test_H016_quiet_on_a_hidden_calculation_field(tmp_path):
    doc = obj(netGhg=field("Net GHG by vintage", "array", comment={"hidden": True}),
              policyId={"type": "string", "readOnly": True})
    assert lint.rule_h016(make_bundle(tmp_path, {"#mr": ("Monitoring", doc)})) == []


# --------------------------------------------------------------------------- H017


def test_H017_fires_when_a_number_sits_only_on_a_heading(tmp_path):
    doc = obj(h=heading("1.5 Project Design"),
              design=field("Indicate if the project is a single location, multiple locations or grouped"))
    found = lint.rule_h017(make_bundle(tmp_path, {"#d": ("1 Project Details", doc)}))
    assert ids(found) == ["H017"] and found[0].data["number"] == "1.5"


def test_H017_quiet_once_a_value_field_carries_the_number(tmp_path):
    doc = obj(h=heading("1.5 Project Design"),
              design=field("1.5 Project Design: Indicate if the project is a single location or grouped"))
    assert lint.rule_h017(make_bundle(tmp_path, {"#d": ("1 Project Details", doc)})) == []


# --------------------------------------------------------------------------- H018

MERGED = ("Stakeholder Identification\nDescribe the process used to identify stakeholders likely "
          "impacted by the project. List the stakeholders identified.")


def test_H018_fires_on_help_text_in_a_label(tmp_path):
    found = lint.rule_h018(make_bundle(tmp_path, {"#s": ("Safeguards", obj(a=field(MERGED)))}))
    assert ids(found) == ["H018"] and found[0].data["keys"] == ["a"]


def test_H018_quiet_when_the_field_has_a_help_sibling(tmp_path):
    doc = obj(a=field(MERGED), a_help=heading("Describe the process used to identify stakeholders."))
    assert lint.rule_h018(make_bundle(tmp_path, {"#s": ("Safeguards", doc)})) == []


# --------------------------------------------------------------------------- H019

PD = {"type": "object", "properties": {"projectTitle": field("Title"), "endDate": field("End", format="date"),
                                       "instance": field("Instance")}, "required": ["endDate"]}
MR = {"type": "object", "properties": {"endDate": field("End", format="date"), "instance": field("Instance")},
      "required": ["endDate"]}
D = "document.credentialSubject.0."


def validator(filters: Iterable[Dict[str, Any]] = (), conditions: Iterable[Dict[str, Any]] = ()) -> Dict[str, Any]:
    return {"blockType": "documentValidatorBlock", "tag": "mr_source_validator", "schema": "#mr",
            "sourceValidations": [{"dbCollection": "VcDocument", "schema": "#pd", "filters": list(filters),
                                   "conditions": list(conditions)}]}


def test_H019_fires_on_a_filter_over_free_text(tmp_path):
    blk = validator(filters=[{"field": D + "projectTitle", "type": "equal",
                              "typeValue": "variable", "value": D + "title"}])
    found = lint.rule_h019(make_bundle(tmp_path, {"#pd": ("PD", PD), "#mr": ("MR", MR)}, [blk]))
    assert ids(found) == ["H019"] and found[0].data["kind"] == "filter-free-text"


def test_H019_fires_on_in_over_an_optional_field(tmp_path):
    blk = validator(conditions=[{"field": D + "instance", "fieldSource": "document", "type": "in",
                                 "value": D + "instance", "valueSource": "source"}])
    found = lint.rule_h019(make_bundle(tmp_path, {"#pd": ("PD", PD), "#mr": ("MR", MR)}, [blk]))
    assert ids(found) == ["H019"] and found[0].data["kind"] == "in-optional"


def test_H019_quiet_on_a_date_filter_and_equal_conditions(tmp_path):
    blk = validator(filters=[{"field": D + "endDate", "type": "equal", "typeValue": "variable", "value": D + "endDate"}],
                    conditions=[{"field": D + "instance", "fieldSource": "document", "type": "equal",
                                 "value": D + "instance", "valueSource": "source"},
                                {"field": D + "endDate", "fieldSource": "document", "type": "in",
                                 "value": D + "endDate", "valueSource": "source"}])
    assert lint.rule_h019(make_bundle(tmp_path, {"#pd": ("PD", PD), "#mr": ("MR", MR)}, [blk])) == []


# --------------------------------------------------------------------------- H020

H020_SCHEMAS = {"#pd": ("Project Description Schema", PD), "#mr": ("Monitoring Report", MR)}


def request(tag: str, iri: str, children: Iterable[Dict[str, Any]] = ()) -> Dict[str, Any]:
    return {"blockType": "requestVcDocumentBlock", "tag": tag, "schema": iri, "children": list(children)}


def test_H020_fires_when_a_report_is_not_checked_against_its_description(tmp_path):
    found = lint.rule_h020(make_bundle(tmp_path, H020_SCHEMAS, [request("pd_form", "#pd"), request("mr_form", "#mr")]))
    assert ids(found) == ["H020"] and found[0].location == "mr_form"


def test_H020_quiet_with_a_source_validation(tmp_path):
    blocks = [request("pd_form", "#pd"), request("mr_form", "#mr", [validator()])]
    assert lint.rule_h020(make_bundle(tmp_path, H020_SCHEMAS, blocks)) == []


# --------------------------------------------------------------------------- H021


def test_H021_fires_on_dates_that_do_not_exist(tmp_path):
    docs = [{"_label": "fixture.json", "periods": [{"startDate": "2024-03-01", "endDate": "2030-02-29"}],
             "bad": "2024-04-31T00:00:00"}]
    found = lint.rule_h021(make_bundle(tmp_path, EMPTY), docs)
    assert sorted(f.data["path"] for f in found) == ["bad", "periods[0].endDate"]
    assert set(ids(found)) == {"H021"}


def test_H021_quiet_on_real_dates_and_date_times(tmp_path):
    docs = [{"_label": "fixture.json", "leap": "2024-02-29", "at": "2024-03-01T00:00:00.000Z",
             "text": "29/02/2030"}]
    assert lint.rule_h021(make_bundle(tmp_path, EMPTY), docs) == []


# --------------------------------------------------------------------------- H022 (dgz hub)

SPEC = {"tabs": [{"sectionPropertyName": "projectDetails", "schema": {}, "uiSchema": {"type": "VerticalLayout", "elements": [
    {"type": "Control", "scope": "#/properties/doubleClaiming/properties/limit", "label": "Emissions trading?",
     "options": {"controlType": "radio-button-textarea", "fullJsonScope": "projectDetails.doubleClaiming.limit"}},
    {"type": "Control", "scope": "#/properties/doubleClaiming/properties/supplyChain", "label": "Supply chain?",
     "options": {"controlType": "radio-button", "fullJsonScope": "projectDetails.doubleClaiming.supplyChain",
                 "options": [{"key": "yes", "value": "Yes"}, {"key": "no", "value": "No"}]}},
    {"type": "Control", "scope": "#/properties/projectConfigurations", "label": "Project design",
     "options": {"controlType": "dropdown", "options": [{"key": "singleLocation", "value": "Single location"}]}}]}}]}

GOOD_ANSWERS = {"otherJsonContents": {"projectDetails": {
    "doubleClaiming": {"limit": {"radioButtonConditionValue": "Yes"}, "supplyChain": "yes"},
    "projectConfigurations": "singleLocation"}}}


def test_H022_fires_on_answers_outside_each_controls_keys():
    bad = copy.deepcopy(GOOD_ANSWERS)
    details = bad["otherJsonContents"]["projectDetails"]
    details["doubleClaiming"]["limit"]["radioButtonConditionValue"] = "yes"
    details["doubleClaiming"]["supplyChain"] = "Yes"
    details["projectConfigurations"] = "Single location"
    wrong = {w["path"]: w["case_only"] for w in hub.check_options(bad, hub.spec_options(SPEC))}
    assert wrong == {"projectDetails.doubleClaiming.limit.radioButtonConditionValue": True,
                     "projectDetails.doubleClaiming.supplyChain": True,
                     "projectDetails.projectConfigurations": False}


def test_H022_quiet_when_every_answer_is_an_option_key():
    assert hub.check_options(GOOD_ANSWERS, hub.spec_options(SPEC)) == []


# --------------------------------------------------------------------------- H023


def http(tag: str, method: str) -> Dict[str, Any]:
    return {"blockType": "httpRequestUIAddon", "tag": tag, "method": method, "authentication": "bearerToken",
            "authenticationURL": "https://login.example.org/signin", "authenticationClientId": "client"}


def test_H023_fires_on_two_signed_requests_in_one_submit(tmp_path):
    chain = {"blockType": "interfaceActionBlock", "tag": "mr_requests",
             "children": [transformation("", "t"), http("post", "post"), http("put", "put")]}
    found = lint.rule_h023(make_bundle(tmp_path, EMPTY, [chain]))
    assert ids(found) == ["H023"] and found[0].data["requests"] == ["post", "put"]


def test_H023_quiet_on_a_single_signed_request(tmp_path):
    single = {"blockType": "interfaceActionBlock", "tag": "pd_requests", "children": [http("pd_post", "post")]}
    assert lint.rule_h023(make_bundle(tmp_path, EMPTY, [single])) == []


# --------------------------------------------------------------------------- coverage

_NAME = re.compile(r"^test_([A-Z]+\d+)_(fires|quiet)_")


def test_every_rule_has_a_firing_and_a_quiet_case():
    seen: Dict[str, set] = {}
    for name in globals():
        m = _NAME.match(name)
        if m:
            seen.setdefault(m.group(1), set()).add(m.group(2))
    catalogue = set(lint.RULE_BY_ID) - RUNTIME_ONLY
    missing = sorted(r for r in catalogue if seen.get(r) != {"fires", "quiet"})
    assert not missing, "rules without both a firing and a quiet case: %s" % ", ".join(missing)
    unknown = sorted(set(seen) - set(lint.RULE_BY_ID))
    assert not unknown, "tests name rules that are not in the catalogue: %s" % ", ".join(unknown)


def test_lint_bundle_emits_only_catalogued_rules(tmp_path):
    """Every rule id a lint run can emit is in the catalogue, so counts never KeyError."""
    blocks = [clb("calc", E001_BODY % ""), transformation(H002_UNGUARDED), clb("z", "firstNumber(a, b, c, 0);")]
    report = lint.run([make_bundle(tmp_path, _shared(5), blocks).path])
    assert {f.rule for f in report.findings} <= set(lint.RULE_BY_ID)
    assert {"E001", "H002", "Z001", "BP007"} <= {f.rule for f in report.findings}
