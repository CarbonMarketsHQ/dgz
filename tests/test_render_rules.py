"""Precision cases for H016-H023: what Guardian renders, and what it refuses.

Each case pins one way a check could miss its defect, or fire where there is
none:

  H016  readOnly hides a field      a computed value marked readOnly never renders
  H017  number only on a heading    the document view drops value-less headings
  H018  help text in the label      instructions folded into the question
  H019  source validation traps     100-character field cache; `in` with both sides absent
  H020  no report-to-description    a mismatched monitoring report is accepted
  H021  impossible date             2030-02-29 is refused by Guardian's format check
  H022  answer outside the options  'yes' where the registry's key is 'Yes', and the reverse
  H023  two signed requests         the second sign-in popup is blocked after the first request

Every bundle is synthetic. tests/test_rules.py holds the firing and quiet case
for every rule; these add the edge cases.

Run: python3 -m pytest tests/ -q   (or python3 tests/test_render_rules.py)
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dgz import hub, lint  # noqa: E402

CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


def field(desc, type_="string", **extra):
    comment = {"term": "x", **extra.pop("comment", {})}
    return {"type": type_, "description": desc, "$comment": json.dumps(comment), **extra}


def heading(text):
    return field(text, "null")


def make_bundle(tmp, schemas, blocks=()):
    """schemas: {iri: (name, document)}; blocks: children of the root container."""
    os.makedirs(os.path.join(tmp, "schemas"), exist_ok=True)
    for i, (iri, (sname, doc)) in enumerate(schemas.items()):
        with open(os.path.join(tmp, "schemas", f"{i}.json"), "w") as fh:
            json.dump({"iri": iri, "name": sname, "document": json.dumps(doc)}, fh)
    policy = {"name": "VM0048 synthetic", "config": {"blockType": "interfaceContainerBlock", "children": list(blocks)}}
    with open(os.path.join(tmp, "policy.json"), "w") as fh:
        json.dump(policy, fh)
    return lint.Bundle(tmp)


# --------------------------------------------------------------------------- H016

@case("H016 fires on a readOnly user field, says autocalculate where it is one, ignores system keys")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "policyId": {"type": "string", "readOnly": True},
            "periodYears": field("Period (Years)", "number", readOnly=True, comment={"autocalculate": True}),
            "start": field("Start date")}}
        found = lint.rule_h016(make_bundle(tmp, {"#pd": ("Project Details", doc)}))
        assert [f.data["key"] for f in found] == ["periodYears"], found
        assert "autocalculate" in found[0].message, found[0].message


@case("H016 is quiet on a hidden, non-readOnly calculation field")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "netGhg": field("Net GHG by vintage", "array", readOnly=False, comment={"hidden": True})}}
        assert lint.rule_h016(make_bundle(tmp, {"#mr": ("Monitoring", doc)})) == []


# --------------------------------------------------------------------------- H017

@case("H017 fires when '1.5' sits only on a Help Text heading")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "h": heading("1.5 Project Design"),
            "design": field("Indicate if the project is a single location, multiple locations or grouped")}}
        found = lint.rule_h017(make_bundle(tmp, {"#d": ("1 Project Details", doc)}))
        assert [f.data["number"] for f in found] == ["1.5"], found


@case("H017 is quiet once a value field carries the number, at its start or after ' / '")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {
            "h1": heading("1.5 Project Design"),
            "design": field("1.5 Project Design: Indicate if the project is ..."),
            "h2": heading("1.16 Double Counting"),
            "issue": field("1.16 Double Counting / 1.16.1 No Double Issuance: Is the project ...?")}}
        assert lint.rule_h017(make_bundle(tmp, {"#d": ("1 Project Details", doc)})) == []


@case("H017 does not take 1.5.1 on a value field as showing 1.5")
def _():
    assert lint._has_number("1.5", "1.5 Project Design: x")
    assert lint._has_number("1.16.1", "1.16 Double Counting / 1.16.1 No Double Issuance")
    assert not lint._has_number("1.5", "1.5.1 Sub-section: x")
    assert not lint._has_number("1.1", "1.16 Double Counting")


# --------------------------------------------------------------------------- H018

@case("H018 finds a label line followed by instructions, and a question followed by instructions")
def _():
    assert lint.merged_help("Stakeholder Identification\nDescribe the process(es) used to identify stakeholders "
                            "likely impacted by the project. List the stakeholders identified.")
    assert lint.merged_help("Is the project registered under another GHG program? Provide the registration "
                            "number and describe any credits issued under that program for the same period.")
    assert not lint.merged_help("Describe the procedure for quantification of net GHG emission reductions.")
    assert not lint.merged_help("Period (Years)")


@case("H018 skips a field that already has its _help sibling, and reports once per schema")
def _():
    long = "Stakeholder Identification\nDescribe the process(es) used to identify stakeholders likely impacted. List them."
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {"a": field(long), "b": field(long + " Also more."),
                                                "c": field(long + " Third."), "c_help": heading("help")}}
        found = lint.rule_h018(make_bundle(tmp, {"#s": ("Safeguards", doc)}))
        assert len(found) == 1 and found[0].data["keys"] == ["a", "b"], found


# --------------------------------------------------------------------------- H019

PD = {"type": "object", "properties": {"projectTitle": field("Title"), "endDate": field("End", format="date"),
                                       "instance": field("Instance")}, "required": ["endDate"]}
MR = {"type": "object", "properties": {"endDate": field("End", format="date"), "instance": field("Instance")},
      "required": ["endDate"]}


def validator(filters=(), conditions=()):
    return {"blockType": "documentValidatorBlock", "tag": "mr_source_validator", "schema": "#mr",
            "sourceValidations": [{"dbCollection": "VcDocument", "schema": "#pd", "filters": list(filters),
                                   "conditions": list(conditions)}]}


@case("H019 fires on a filter over free text (the field cache drops 100+ characters)")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        blk = validator(filters=[{"field": "document.credentialSubject.0.projectTitle", "type": "equal",
                                  "typeValue": "variable", "value": "document.credentialSubject.0.title"}])
        found = lint.rule_h019(make_bundle(tmp, {"#pd": ("PD", PD), "#mr": ("MR", MR)}, [blk]))
        assert [f.data["kind"] for f in found] == ["filter-free-text"], found


@case("H019 fires on `in` over an optional field, and is quiet on `equal` and on required fields")
def _():
    D = "document.credentialSubject.0."
    with tempfile.TemporaryDirectory() as tmp:
        blk = validator(conditions=[
            {"field": D + "instance", "fieldSource": "document", "type": "in", "value": D + "instance", "valueSource": "source"},
            {"field": D + "endDate", "fieldSource": "document", "type": "in", "value": D + "endDate", "valueSource": "source"},
            {"field": D + "instance", "fieldSource": "document", "type": "equal", "value": D + "instance", "valueSource": "source"}])
        found = lint.rule_h019(make_bundle(tmp, {"#pd": ("PD", PD), "#mr": ("MR", MR)}, [blk]))
        assert [(f.data["kind"], f.data["field"].rsplit(".", 1)[1]) for f in found] == [("in-optional", "instance")], found


@case("resolve_field treats a condition-branch field as possibly absent")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        doc = {"type": "object", "properties": {"std": field("Standard"), "ccb": {"$ref": "#ccb"}},
               "required": ["std", "ccb"],
               "allOf": [{"if": {"properties": {"std": {"const": "VCS"}}},
                          "then": {"properties": {"vcsOnly": field("VCS only")}}}]}
        ccb = {"type": "object", "properties": {"start": field("Start")}, "required": ["start"]}
        b = make_bundle(tmp, {"#r": ("Root", doc), "#ccb": ("CCB", ccb)})
        assert lint.resolve_field(b, "#r", "document.credentialSubject.0.ccb.start")[1] is True
        assert lint.resolve_field(b, "#r", "document.credentialSubject.0.vcsOnly")[1] is False
        assert lint.resolve_field(b, "#r", "document.credentialSubject.0.nope")[0] is None


# --------------------------------------------------------------------------- H020

def request(tag, iri):
    return {"blockType": "requestVcDocumentBlock", "tag": tag, "schema": iri}


@case("H020 fires when monitoring reports are requested with no source validation, quiet with one")
def _():
    schemas = {"#pd": ("Project Description Schema", PD), "#mr": ("Monitoring Report", MR)}
    with tempfile.TemporaryDirectory() as tmp:
        found = lint.rule_h020(make_bundle(tmp, schemas, [request("pd_form", "#pd"), request("mr_form", "#mr")]))
        assert len(found) == 1 and found[0].location == "mr_form", found
    with tempfile.TemporaryDirectory() as tmp:
        blocks = [request("pd_form", "#pd"), {**request("mr_form", "#mr"), "children": [validator()]}]
        assert lint.rule_h020(make_bundle(tmp, schemas, blocks)) == []


# --------------------------------------------------------------------------- H021

@case("H021 fires on 2030-02-29 and 2024-04-31, and passes 2024-02-29 and date-times")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        b = make_bundle(tmp, {"#x": ("X", {"type": "object", "properties": {}})})
        docs = [{"_label": "fx-pd-vcs.json", "padaRequests": [{"startDate": "2024-03-01", "endDate": "2030-02-29"}],
                 "leap": "2024-02-29", "at": "2024-03-01T00:00:00.000Z", "bad": "2024-04-31T00:00:00", "text": "29/02/2030"}]
        found = lint.rule_h021(b, docs)
        assert sorted(f.data["path"] for f in found) == ["bad", "padaRequests[0].endDate"], found


# --------------------------------------------------------------------------- H022

SPEC = {"tabs": [{"sectionPropertyName": "projectDetails", "schema": {}, "uiSchema": {"type": "VerticalLayout", "elements": [
    {"type": "Control", "scope": "#/properties/doubleClaiming/properties/limit", "label": "Emissions trading?",
     "options": {"controlType": "radio-button-textarea", "fullJsonScope": "projectDetails.doubleClaiming.limit"}},
    {"type": "Control", "scope": "#/properties/doubleClaiming/properties/supplyChain", "label": "Supply chain?",
     "options": {"controlType": "radio-button", "fullJsonScope": "projectDetails.doubleClaiming.supplyChain",
                 "options": [{"key": "yes", "value": "Yes"}, {"key": "no", "value": "No"}]}},
    {"type": "Control", "scope": "#/properties/projectConfigurations", "label": "Project design",
     "options": {"controlType": "dropdown", "options": [{"key": "singleLocation", "value": "Single location"}]}}]}}]}


@case("H022 reads each control's own keys: 'Yes' on radio-with-text, 'yes' on a plain radio")
def _():
    opts = hub.spec_options(SPEC)
    assert opts["projectDetails.doubleClaiming.limit.radioButtonConditionValue"]["keys"] == ["Yes", "No"], opts
    assert opts["projectDetails.doubleClaiming.supplyChain"]["keys"] == ["yes", "no"], opts
    assert opts["projectDetails.projectConfigurations"]["keys"] == ["singleLocation"], opts
    good = {"otherJsonContents": {"projectDetails": {"doubleClaiming": {"limit": {"radioButtonConditionValue": "Yes"},
                                                                       "supplyChain": "yes"},
                                                    "projectConfigurations": "singleLocation"}}}
    assert hub.check_options(good, opts) == []
    bad = copy.deepcopy(good)
    bad["otherJsonContents"]["projectDetails"]["doubleClaiming"]["limit"]["radioButtonConditionValue"] = "yes"
    bad["otherJsonContents"]["projectDetails"]["doubleClaiming"]["supplyChain"] = "Yes"
    bad["otherJsonContents"]["projectDetails"]["projectConfigurations"] = "Single location"
    wrong = {w["path"]: w["case_only"] for w in hub.check_options(bad, opts)}
    assert wrong == {"projectDetails.doubleClaiming.limit.radioButtonConditionValue": True,
                     "projectDetails.doubleClaiming.supplyChain": True,
                     "projectDetails.projectConfigurations": False}, wrong


# --------------------------------------------------------------------------- H023

def http(tag, method):
    return {"blockType": "httpRequestUIAddon", "tag": tag, "method": method, "authentication": "bearerToken",
            "authenticationURL": "https://example.b2clogin.com/x/b2c_1_signin", "authenticationClientId": "c"}


@case("H023 fires on a POST-then-PUT chain, not on a single signed request")
def _():
    with tempfile.TemporaryDirectory() as tmp:
        chain = {"blockType": "interfaceActionBlock", "tag": "mr_requests",
                 "children": [{"blockType": "transformationUIAddon", "tag": "t"}, http("post", "post"), http("put", "put")]}
        single = {"blockType": "interfaceActionBlock", "tag": "pd_requests", "children": [http("pd_post", "post")]}
        found = lint.rule_h023(make_bundle(tmp, {"#x": ("X", {"type": "object", "properties": {}})}, [chain, single]))
        assert [f.location for f in found] == ["mr_requests"], found
        assert found[0].data["requests"] == ["post", "put"], found


def main() -> int:
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ok    {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  FAIL  {name}: {exc!r}")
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
