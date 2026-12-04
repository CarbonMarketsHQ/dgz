"""The rule catalogue, its generated page, and the code agree.

dgz/rules.yaml is the one place a rule is described. docs/lint-rules.md is
generated from it, and lint.py reports the titles and severities it holds. These
tests fail when any of the three drift apart.
"""

from __future__ import annotations

import os

from dgz import catalogue, lint

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT = lint.load_catalogue()
RULES = CAT["rules"]
BY_ID = {r["id"]: r for r in RULES}


def test_docs_page_matches_the_catalogue():
    with open(os.path.join(ROOT, "docs", "lint-rules.md"), encoding="utf-8") as fh:
        on_disk = fh.read()
    assert on_disk == catalogue.render_markdown(CAT), (
        "docs/lint-rules.md is stale: run `dgz rules --markdown > docs/lint-rules.md`")


def test_rule_ids_are_unique_and_every_rule_is_documented():
    assert len(BY_ID) == len(RULES)
    families = {f["id"] for f in CAT["families"]}
    for r in RULES:
        assert r["severity"] in catalogue.SEVERITY_ORDER, r["id"]
        assert r.get("family") in families, r["id"]
        for key in ("title", "checks", "why", "fix"):
            assert str(r.get(key) or "").strip(), f"{r['id']} has no {key}"


def test_lint_reports_exactly_the_rules_it_evaluates():
    """Every id lint.py emits is catalogued, and every catalogued rule lint.py
    owns (no other evaluator named) is emitted somewhere in lint.py."""
    emitted = catalogue.rule_ids_in_source("lint.py")
    assert emitted <= set(BY_ID), emitted - set(BY_ID)
    owned = {i for i, r in BY_ID.items() if "dgz lint" in (r.get("evaluated_by") or catalogue.DEFAULT_EVALUATOR)}
    assert owned <= emitted, owned - emitted


def test_rules_evaluated_elsewhere_name_their_evaluator():
    hub_ids = catalogue.rule_ids_in_source("hub.py")
    for i, r in BY_ID.items():
        where = r.get("evaluated_by") or ""
        if "dgz hub" in where:
            assert i in hub_ids, f"{i} says dgz hub evaluates it, and hub.py does not name it"
        if "gdn" in where:
            assert i not in catalogue.rule_ids_in_source("lint.py"), i


def test_lint_titles_and_severities_come_from_the_catalogue():
    for rule in lint.RULES:
        assert rule.title == BY_ID[rule.id]["title"]
        assert rule.severity == BY_ID[rule.id]["severity"]


def test_findings_use_the_catalogued_severity_or_lower():
    """A finding may be reported below the rule's catalogue severity (F004, X001
    grade their checks), never above it."""
    import re

    order = {s: i for i, s in enumerate(catalogue.SEVERITY_ORDER)}
    with open(os.path.join(ROOT, "dgz", "lint.py"), encoding="utf-8") as fh:
        src = fh.read()
    for rid, sev in re.findall(r'rule="([A-Z]+\d{3})",\s*severity="(\w+)"', src):
        assert order[sev] >= order[BY_ID[rid]["severity"]], (rid, sev)


def test_anchors_link_to_headings():
    page = catalogue.render_markdown(CAT)
    for r in RULES:
        assert f"### {catalogue.heading(r)}" in page
        assert f"(#{catalogue.anchor(catalogue.heading(r))})" in page
