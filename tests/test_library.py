"""Integration with published bundles from the Guardian Methodology Library.

Opt in with DGZ_TEST_LIBRARY=1. The bundles are fetched with `dgz fetch` into
examples/library, pinned by SHA-256, and are not committed.
"""

from __future__ import annotations

import os

import pytest

from dgz import cli, fetch, lint

pytestmark = pytest.mark.library

LIBRARY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples", "library")


@pytest.fixture(scope="module")
def bundles():
    assert fetch.fetch(LIBRARY, say=lambda _l: None) == 0
    return {os.path.splitext(e["dest"])[0]: os.path.join(LIBRARY, e["dest"])
            for e in fetch.load_sources(LIBRARY)}


def test_every_library_bundle_loads_and_lints(bundles):
    report = lint.run(list(bundles.values()))
    assert report.summary["targets"] == len(bundles)
    for t in report.targets:
        assert t["blocks"] > 0 and t["schemas"] > 0, t
    assert report.summary["rules_total"] == len(lint.RULES)


def test_mecd_findings_are_stable(bundles):
    """The rules that fire on the pinned MECD v2.0 bundle. A change here is a
    change in a rule's behaviour on a real policy, and should be deliberate."""
    report = lint.run([bundles["MECD-v2.0"]])
    fired = {f.rule for f in report.findings}
    assert {"F001", "U001", "V001", "BP001", "BP002", "H020"} <= fired, sorted(fired)


def test_practices_and_tree_run_on_library_bundles(bundles, capsys):
    assert cli.main(["practices", bundles["MECD-v2.0"], "--baseline", bundles["VM0047_1.1"]]) == 0
    assert cli.main(["tree", bundles["MECD-v2.0"], "GS PDD", "--depth", "1"]) == 0
    capsys.readouterr()
