"""Precision cases for the form-structure rules, the hub comparison and the tree.

Each case pins one way a check could miss its defect, or fire where there is
none:

  H010  section order        5.1/5.2/5.3 numbered right, rendered 5.2, 5.3, 5.1
  H011  required share       a registry form whose fields are mostly required
  H012  geo field types      continent/country/state as free text or a plain enum
  H013  cell-name titles     G5, G12 as field titles
  H014  foreign concepts     another methodology's keys written by code, not the map
  H015  nested arrays        unit rows -> cards -> value-applied tables
  hub   cert_type branches   "VCS" silently measured through the wrong branch
  hub   --spec               the registry's rendered form as the field list
  tree  diff                 two builds compared section by section

Every bundle is synthetic. tests/test_rules.py holds the firing and quiet case
for every rule; these add the edge cases.

Run: python3 -m pytest tests/ -q   (or python3 tests/test_form_rules.py)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dgz import hub, lint, tree  # noqa: E402

CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


def field(desc, order=None, **extra):
    c = {"term": "x"}
    if order is not None:
        c["orderPosition"] = order
    c.update(extra.pop("comment", {}))
    return {"type": "string", "description": desc, "$comment": json.dumps(c), **extra}


def make_bundle(tmp, schemas, code="", name="VM0048 synthetic"):
    """schemas: {iri: (name, document)}"""
    os.makedirs(os.path.join(tmp, "schemas"), exist_ok=True)
    for i, (iri, (sname, doc)) in enumerate(schemas.items()):
        with open(os.path.join(tmp, "schemas", f"{i}.json"), "w") as fh:
            json.dump({"iri": iri, "name": sname, "document": json.dumps(doc)}, fh)
    policy = {"name": name, "config": {"blockType": "interfaceContainerBlock", "children": [
        {"blockType": "transformationUIAddon", "tag": "pd_transformation", "expression": code}]}}
    with open(os.path.join(tmp, "policy.json"), "w") as fh:
        json.dump(policy, fh)
    return lint.Bundle(tmp)


# --------------------------------------------------------------------------- H010

@case("H010 fires when 5.1 renders after 5.3 (orderPosition 0 counts as unset)")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "monitored": field("5.2 Data and Parameters Monitored", 0),
            "plan": field("5.3 Monitoring Plan", 1),
            "validation": field("5.1 Data and Parameters Available at Validation", 2)}}
        b = make_bundle(tmp, {"#m": ("Monitoring", doc)})
        found = lint.rule_h010(b)
        assert len(found) == 1, found
        assert found[0].data["rendered"] == ["5.2", "5.3", "5.1"], found[0].data


@case("H010 is quiet when positions follow the numbers, including a 5.1 at position 0")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "validation": field("5.1 Data and Parameters Available at Validation", 0),
            "monitored": field("5.2 Data and Parameters Monitored", 1),
            "plan": field("5.3 Monitoring Plan", 2)}}
        b = make_bundle(tmp, {"#m": ("Monitoring", doc)})
        assert lint.rule_h010(b) == []


@case("rendered_order puts unpositioned fields first, then positioned ones sorted")
def _():
    node = {"properties": {"c": field("c", 3), "a": field("a"), "b": field("b", 1), "z": field("z", 0)}}
    assert lint.rendered_order(node) == ["a", "z", "b", "c"], lint.rendered_order(node)


# --------------------------------------------------------------------------- H011

@case("H011 reports the required share per document and honours the threshold")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        sub = {"type": "object", "properties": {f"f{i}": field(f"q{i}") for i in range(10)},
               "required": [f"f{i}" for i in range(4)]}
        root = {"type": "object", "properties": {
            "otherJsonContents": field("x"), "calculationInputs": field("y"),
            "vcs_project_description": {"$ref": "#sub"}}}
        b = make_bundle(tmp, {"#root": ("Project Description Schema", root), "#sub": ("VCS PD", sub)})
        found = lint.rule_h011(b, 0.25)
        assert len(found) == 1 and found[0].data["documents"][0]["required"] == 4, found
        assert lint.rule_h011(b, 0.5) == []


@case("H011 ignores hidden fields")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        props = {f"f{i}": field(f"q{i}") for i in range(4)}
        props["h"] = field("calc", comment={"hidden": True})
        root = {"type": "object", "properties": {"otherJsonContents": field("x"), "calculationInputs": field("y"), **props},
                "required": ["h"]}
        b = make_bundle(tmp, {"#root": ("Root", root)})
        assert lint.rule_h011(b, 0.0) == [], "a required hidden field is the policy's, not the developer's"


# --------------------------------------------------------------------------- H012 / H013

@case("H012 flags continent/country/state without geo customTypes, not a yes/no country question")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "continent": field("Continent", comment={"customType": "enum"}),
            "projectSiteCountryarea": field("Project Site Country/Area"),
            "projectSiteStateprovince": field("Project Site State/Province", comment={"customType": "state"}),
            "locatedAnnex": field("Is the project located in an Annex 1 country?")}}
        b = make_bundle(tmp, {"#l": ("Project Location", doc)})
        found = lint.rule_h012(b)
        keys = sorted(f["key"] for f in found[0].data["fields"])
        assert keys == ["continent", "projectSiteCountryarea"], keys


@case("H013 counts cell-name titles once per schema, not once per inlined copy")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        child = {"$id": "#c", "type": "object", "properties": {"a": {**field("Question A"), "title": "G5"}}}
        parent = {"type": "object", "properties": {"c": {"$ref": "#c"}}, "$defs": {"#c": child}}
        b = make_bundle(tmp, {"#c": ("Child", child), "#p": ("Parent", parent)})
        found = lint.rule_h013(b)
        assert found and found[0].data["count"] == 1, found and found[0].data


# --------------------------------------------------------------------------- H014

CODE_47_IN_48 = """
setByPath(output, 'otherJsonContents.applicationOfMethodology.multipleApplicationOfMethodologies.vm0047v111.file', x);
const r = { hub: 'otherJsonContents.quantification.netGHGemission.censusBased', guardian: null };
// setByPath(output, 'otherJsonContents.quantification.vm0047.commentedOut', x);
const id = 'vm0010-application_of_methodology-additionality-methods';
"""


@case("H014 catches code writes and concept keys H001 misses, skips comments and control ids")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        b = make_bundle(tmp, {}, CODE_47_IN_48, name="VM0048 synthetic")
        found = lint.rule_h014(b)
        assert len(found) == 1, found
        toks = found[0].data["tokens"]
        assert set(toks) == {"vm0047", "vm0047:census"}, toks
        assert lint.rule_h001(b) == [], "H001 reads only the mapping table; this is why H014 exists"


@case("H014 does not fire on a policy using its own methodology's concepts")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        b = make_bundle(tmp, {}, CODE_47_IN_48, name="VM0047 ARR")
        assert lint.rule_h014(b) == []


# --------------------------------------------------------------------------- H015

def _unit_rows(card_value_is_array: bool, hidden: bool = False):
    card = {"$id": "#card", "type": "object", "properties": {
        "description": field("Description"),
        "valuesApplied": ({"type": "array", "items": {"$ref": "#row"}} if card_value_is_array else field("Value applied"))}}
    row = {"$id": "#row", "type": "object", "properties": {"year": field("Year")}}
    unit = {"$id": "#unit", "type": "object", "properties": {"calculationUnit": field("Unit"), "MPL": {"$ref": "#card"}}}
    comment = {"hidden": True} if hidden else {}
    mon = {"type": "object", "properties": {
        "dataAndParameterForMonitoring": {"type": "array", "items": {"$ref": "#unit"},
                                          "$comment": json.dumps(comment)}},
        "$defs": {"#unit": unit, "#card": card, "#row": row}}
    return {"#mon": ("Monitoring", mon), "#unit": ("5.2 by unit", unit), "#card": ("Card", card), "#row": ("Row", row)}


@case("H015 flags unit rows -> card -> value-applied table (the shape that froze Guardian 3.7)")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        found = lint.rule_h015(make_bundle(tmp, _unit_rows(True)))
        assert len(found) == 1 and found[0].data["inner"] == ["MPL.valuesApplied"], [f.data for f in found]


@case("H015 is quiet once the inner table is flattened, or the outer array is hidden")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        assert lint.rule_h015(make_bundle(tmp, _unit_rows(False))) == []
    with tempfile.TemporaryDirectory() as tmp:
        assert lint.rule_h015(make_bundle(tmp, _unit_rows(True, hidden=True))) == []


# --------------------------------------------------------------------------- hub

@case("cert_type branches are read off the transformation")
def _():
    code = 'if (document.cert_type == "VCS v4.4") { a(); } else if ("CCB" === doc.cert_type) { b(); }'
    assert hub.cert_type_branches(code) == ["CCB", "VCS v4.4"], hub.cert_type_branches(code)


@case("unit keys under the parameter sections are normalised, others are not")
def _():
    assert hub.normalise_unit_keys("monitoring.dataAndParameterForMonitoring.AUD-PA-unit-1.MPL.comments") \
        == "monitoring.dataAndParameterForMonitoring.*.MPL.comments"
    assert hub.normalise_unit_keys("projectDetails.x.y") == "projectDetails.x.y"


SPEC = {"tabs": [{
    "sectionPropertyName": "monitoring",
    "schema": {"type": "object", "properties": {
        "dataAndParameterForMonitoring": {"type": "object", "properties": {"U1": {"type": "object", "properties": {
            "MPL": {"type": "object", "default": {"comments": "", "valuesApplied": ""}}}}}},
        "monitoringPlan": {"type": "object", "properties": {"description": {"type": "string"}}},
        "electricity": {"type": "string"}}},
    "uiSchema": {"type": "VerticalLayout", "elements": [
        {"type": "Group", "options": {"sectionNumber": "5.2"}, "elements": [
            {"type": "Control", "scope": "#/properties/dataAndParameterForMonitoring/properties/U1/properties/MPL",
             "options": {"controlType": "calculation-data-and-parameter"}}]},
        {"type": "Group", "options": {"sectionNumber": "5.3"}, "elements": [
            {"type": "Control", "scope": "#/properties/monitoringPlan/properties/description"}]}]}}]}


@case("spec_fields keeps rendered controls only, expands cards, keeps section numbers")
def _():
    f = hub.spec_fields(SPEC)
    leaves = {p: v["section"] for p, v in f.items() if v["leaf"]}
    assert leaves == {"monitoring.dataAndParameterForMonitoring.*.MPL.comments": "5.2",
                      "monitoring.dataAndParameterForMonitoring.*.MPL.valuesApplied": "5.2",
                      "monitoring.monitoringPlan.description": "5.3"}, leaves


@case("compare with a spec counts per tab and per section, and matches any unit name")
def _():
    payload = {"otherJsonContents": {"monitoring": {
        "dataAndParameterForMonitoring": {"MY-UNIT": {"MPL": {"comments": "c", "valuesApplied": ""}}},
        "monitoringPlan": {}}}}
    r = hub.compare(payload, {}, fields=hub.spec_fields(SPEC))
    assert r["filled"] == ["monitoring.dataAndParameterForMonitoring.*.MPL.comments"], r["filled"]
    assert r["by_section"]["5.2"] == {"fields": 2, "filled": 1, "empty": 1, "missing": 0}, r["by_section"]
    assert r["by_section"]["5.3"]["missing"] == 1


# --------------------------------------------------------------------------- tree

@case("tree.diff reports added, removed and changed paths by section")
def _():
    with tempfile.TemporaryDirectory() as ta, tempfile.TemporaryDirectory() as tb:
        sa = {"type": "object", "properties": {"s": {"$ref": "#s"}}}
        ca = {"type": "object", "properties": {"a": field("A"), "b": field("B")}, "required": ["a"]}
        cb = {"type": "object", "properties": {"a": field("A"), "c": field("C")}}
        a = make_bundle(ta, {"#r": ("Root", sa), "#s": ("S", ca)})
        b = make_bundle(tb, {"#r": ("Root", sa), "#s": ("S", cb)})
        d = tree.diff(a, b, "Root")
        assert d["added"] == ["s.c"] and d["removed"] == ["s.b"], (d["added"], d["removed"])
        assert d["changed"] == [{"path": "s.a", "changes": {"required": (True, False)}}], d["changed"]


# --------------------------------------------------------------------------- precision
# Findings a person would otherwise have to rule out by hand; each case pins one.

U1, U2, U3, U4 = ("#%08d-0000-4000-8000-000000000000" % i for i in range(1, 5))


def with_block(b, iri):
    """Point a block at one schema, as a real policy does."""
    pj = os.path.join(b.path, "policy.json")
    pol = json.load(open(pj))
    pol["config"]["children"].append({"blockType": "requestVcDocumentBlock", "tag": "form", "schema": iri})
    json.dump(pol, open(pj, "w"))
    return lint.Bundle(b.path)


@case("H010 and H012 skip orphan schemas and the sub-schemas of hidden fields")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        bad_order = {"type": "object", "$id": U2, "properties": {
            "b": field("5.2 Monitored", 1), "a": field("5.1 At validation", 2)}}
        geo = {"type": "object", "$id": U3, "properties": {"country": field("Country"), "state": field("State")}}
        root = {"type": "object", "$id": U1, "properties": {
            "name": field("Project name"),
            "locations": {"type": "array", "items": {"$ref": U3}, "$comment": json.dumps({"hidden": True})}}}
        b = with_block(make_bundle(tmp, {U1: ("Root", root), U2: ("Monitoring 1.1", bad_order), U3: ("Location row", geo)}), U1)
        assert lint.rule_h010(b) == [], "an orphan's order renders nowhere"
        assert lint.rule_h012(b) == [], "a hidden field's sub-schema renders nowhere"
        root["properties"]["monitoring"] = {"$ref": U2}
        root["properties"]["locations"]["$comment"] = json.dumps({})
        b = with_block(make_bundle(tmp, {U1: ("Root", root), U2: ("Monitoring 1.1", bad_order), U3: ("Location row", geo)}), U1)
        assert len(lint.rule_h010(b)) == 1 and len(lint.rule_h012(b)) == 1


@case("H005 accepts Project Hub's own spelling (CAB_tree,i) and still flags a boundary underscore")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        ok = {"type": "object", "properties": {f"k{i}": field(t) for i, t in enumerate(
            ["CAB_tree,i; CAB_tree,post,i", "U(CBB_nontree,i)", "CAB_nontree,i", "VCU_end of period"])}}
        assert lint.rule_h005(make_bundle(tmp, {"#ok": ("Cards", ok)})) == []
    with tempfile.TemporaryDirectory() as tmp:
        bad = {"type": "object", "properties": {f"k{i}": field(t) for i, t in enumerate(
            ["C_AB_tree,i", "A_i", "E_BSL,FC,i,t", "APA_Udef (ha)", "AD_PA-UDef"])}}
        found = lint.rule_h005(make_bundle(tmp, {"#bad": ("Cards", bad)}))
        assert found and set(found[0].data["tokens"]) == {"C", "A", "E", "APA", "AD"}, found


@case("S001 does not report an array's .length as an undeclared field")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        out = {"type": "object", "additionalProperties": False, "properties": {"rows": {"type": "array"}}}
        make_bundle(tmp, {"#out": ("Out", out)})
        pj = os.path.join(tmp, "policy.json")
        pol = json.load(open(pj))
        pol["config"]["children"].append({"blockType": "customLogicBlock", "tag": "calc", "outputSchema": "#out",
                                          "expression": "const d = document; d.rows = []; d.rows.length = 0; d.total = 1;"})
        json.dump(pol, open(pj, "w"))
        found = lint.rule_s001(lint.Bundle(tmp))
        orphans = found[0].data["orphans"] if found else []
        assert "rows.length" not in orphans and "length" not in orphans, orphans


@case("H003 accepts a rule that reads a whole array field, and still flags an undefined path")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        details = {"type": "object", "$id": U2, "properties": {
            "kmlFile": {"type": "array", "items": {"type": "string"}, "$comment": json.dumps({})},
            "title": field("Project title")}}
        root = {"type": "object", "$id": U1, "properties": {
            "vcs_project_description": {"$ref": U3}, "ccb_project_description": {"$ref": U3},
            "otherJsonContents": field("x"), "calculationInputs": field("x")}}
        pd = {"type": "object", "$id": U3, "properties": {"projectDetails": {"$ref": U2}}}
        code = ("const rules = [\n"
                "  { hub: 'otherJsonContents.projectDetails.projectActivities.kmlFile', guardian: 'vcs_project_description.projectDetails.kmlFile' },\n"
                "  { hub: 'otherJsonContents.projectDetails.title', guardian: 'vcs_project_description.projectDetails.title' },\n"
                "];")
        b = make_bundle(tmp, {U1: ("Root", root), U2: ("Details", details), U3: ("PD", pd)}, code)
        assert lint.rule_h003(b) == [], lint.rule_h003(b)
    with tempfile.TemporaryDirectory() as tmp:
        code = code.replace("projectDetails.title'", "projectDetails.missing'")
        b = make_bundle(tmp, {U1: ("Root", root), U2: ("Details", details), U3: ("PD", pd)}, code)
        found = lint.rule_h003(b)
        assert len(found) == 1 and [r["guardian"] for r in found[0].data["broken"]] == [
            "vcs_project_description.projectDetails.missing"], found


def main() -> int:
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ok    {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  FAIL  {name}: {exc}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


try:
    import pytest
except ImportError:  # script mode without pytest installed
    pytest = None

if pytest is not None:
    @pytest.mark.parametrize("fn", [fn for _, fn in CASES], ids=[name for name, _ in CASES])
    def test_case(fn):
        fn()


if __name__ == "__main__":
    raise SystemExit(main())
