"""The command line, on its offline paths.

Every case here runs without a model key, a network or a Guardian instance. The
parity cases need Node.js and are skipped without it.
"""

from __future__ import annotations

import json
import os
import shutil
import zipfile

import pytest

from dgz import __version__, cli

HAS_NODE = shutil.which("node") is not None


def _bundle(root, name="Synthetic Policy", blocks=(), schemas=None):
    """A minimal unzipped policy export: policy.json plus schemas/."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "schemas").mkdir(exist_ok=True)
    policy = {"name": name, "config": {"blockType": "interfaceContainerBlock", "tag": "root",
                                        "children": list(blocks)}}
    (root / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    for i, (iri, sname, doc) in enumerate(schemas or []):
        (root / "schemas" / f"{i}.json").write_text(
            json.dumps({"iri": iri, "name": sname, "document": json.dumps(doc)}), encoding="utf-8")
    return root


def _numeric_bundle(root):
    doc = {"type": "object", "properties": {
        "amount": {"type": "number", "title": "Amount", "description": "Fuel used"},
        "label": {"type": "string", "title": "Label", "description": "A name"},
    }}
    return _bundle(root, schemas=[("#11111111-0000-4000-8000-000000000001", "Root", doc)])


def _zip(directory, archive):
    with zipfile.ZipFile(archive, "w") as z:
        for base, _dirs, files in os.walk(directory):
            for f in files:
                full = os.path.join(base, f)
                z.write(full, os.path.relpath(full, directory))
    return archive


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_rules_lists_every_rule(capsys):
    from dgz import lint

    assert cli.main(["rules"]) == 0
    out = capsys.readouterr().out
    for rule in lint.RULES:
        assert rule.id in out
    assert cli.main(["rules", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == len(lint.RULES)


def test_lint_a_directory_and_gate_on_severity(tmp_path, capsys):
    b = _numeric_bundle(tmp_path / "bundle")
    assert cli.main(["lint", str(b), "--out", str(tmp_path / "lint.json")]) == 0
    report = json.loads((tmp_path / "lint.json").read_text(encoding="utf-8"))
    assert {f["rule"] for f in report["findings"]} >= {"U001"}
    assert cli.main(["lint", str(b), "--fail-on", "high"]) == 1
    assert cli.main(["lint", str(b), "--fail-on", "high", "--ignore", "U001"]) == 0
    assert cli.main(["lint", str(b), "--fail-on", "critical"]) == 0
    capsys.readouterr()


def test_lint_reads_a_policy_archive(tmp_path, capsys):
    b = _numeric_bundle(tmp_path / "bundle")
    archive = _zip(b, tmp_path / "Synthetic.policy")
    assert cli.main(["lint", str(archive), "--out", str(tmp_path / "lint.json")]) == 0
    report = json.loads((tmp_path / "lint.json").read_text(encoding="utf-8"))
    assert report["targets"][0]["name"] == "Synthetic"
    assert report["targets"][0]["schemas"] == 1
    capsys.readouterr()


def test_lint_refuses_a_path_that_holds_no_policy(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(SystemExit) as exc:
        cli.main(["lint", str(tmp_path / "empty")])
    assert "no policy.json" in str(exc.value)
    with pytest.raises(SystemExit) as exc:
        cli.main(["lint", str(tmp_path / "missing")])
    assert "does not exist" in str(exc.value)


def test_tree_prints_a_schema_and_suggests_names(tmp_path, capsys):
    b = _numeric_bundle(tmp_path / "bundle")
    assert cli.main(["tree", str(b), "Root", "--leaves"]) == 0
    assert "amount" in capsys.readouterr().out
    assert cli.main(["tree", str(b), "Roo"]) == 2
    assert "Root" in capsys.readouterr().err


def test_sync_writes_blocks_and_check_reports_drift(tmp_path, capsys):
    block = {"blockType": "customLogicBlock", "tag": "calc", "expression": "done(documents);"}
    b = _bundle(tmp_path / "bundle", blocks=[block])
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    assert cli.main(["sync", str(pkg), "--bundle", str(b), "--check"]) == 1
    assert cli.main(["sync", str(pkg), "--bundle", str(b)]) == 0
    assert (pkg / "policy" / "blocks" / "calc.js").read_text(encoding="utf-8") == "done(documents);"
    assert cli.main(["sync", str(pkg), "--bundle", str(b), "--check"]) == 0
    (pkg / "policy" / "blocks" / "calc.js").write_text("done([]);", encoding="utf-8")
    assert cli.main(["sync", str(pkg), "--bundle", str(b), "--check"]) == 1
    capsys.readouterr()


def test_a_command_on_a_missing_package_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DGZ_PACKAGES", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["calc", "ghost"])
    assert os.listdir(tmp_path) == []


ENGINE = '''
def calculate(cs):
    out = dict(cs)
    out["result"] = {"er_y": cs["be"] - cs["ae"]}
    return out
'''

BLOCK = '''
const cs = documents[0].document.credentialSubject[0];
cs.result = { er_y: cs.be - cs.ae };
done(cs);
'''


def _calc_package(root, block=BLOCK):
    (root / "calc").mkdir(parents=True)
    (root / "fixtures").mkdir()
    (root / "policy" / "blocks").mkdir(parents=True)
    (root / "calc" / "engine.py").write_text(ENGINE, encoding="utf-8")
    (root / "policy" / "blocks" / "calc.js").write_text(block, encoding="utf-8")
    fixture = {"_label": "synthetic", "be": 10.0, "ae": 4.0, "_expected": {"er_y": 6.0}}
    (root / "fixtures" / "one.json").write_text(json.dumps(fixture), encoding="utf-8")
    return root


def test_calc_runs_the_reference_engine_on_every_fixture(tmp_path, capsys):
    pkg = _calc_package(tmp_path / "pkg")
    assert cli.main(["calc", str(pkg)]) == 0
    assert "1 of 1 fixtures executed" in capsys.readouterr().out


@pytest.mark.skipif(not HAS_NODE, reason="parity runs policy blocks under Node.js")
def test_parity_agrees_three_ways_and_fails_on_a_divergent_block(tmp_path, capsys):
    pkg = _calc_package(tmp_path / "pkg")
    assert cli.main(["parity", str(pkg), "--block", "calc"]) == 0
    report = json.loads((pkg / "reports" / "parity.json").read_text(encoding="utf-8"))
    assert report["summary"]["three_way"] == 1
    bad = _calc_package(tmp_path / "bad", block=BLOCK.replace("cs.be - cs.ae", "cs.be - cs.ae + 1"))
    assert cli.main(["parity", str(bad), "--block", "calc"]) == 1
    capsys.readouterr()


@pytest.mark.skipif(not HAS_NODE, reason="parity runs policy blocks under Node.js")
def test_run_stops_at_the_first_failed_gate(tmp_path, capsys):
    pkg = _calc_package(tmp_path / "pkg", block=BLOCK.replace("cs.be - cs.ae", "0"))
    assert cli.main(["run", str(pkg), "--only", "calc,parity,schemas", "--block", "calc"]) == 1
    out = capsys.readouterr().out
    assert "G4-PARITY failed; stopping" in out
    stages = json.loads((pkg / "reports" / "stages.json").read_text(encoding="utf-8"))
    assert "schemas" not in stages
    run = json.loads((pkg / "reports" / "run.json").read_text(encoding="utf-8"))
    assert run["totals"]["fixtures"] == 1


def test_render_by_equation_asks_for_extract_when_there_is_no_registry(tmp_path, capsys):
    pkg = tmp_path / "pkg"
    (pkg / "parsed").mkdir(parents=True)
    (pkg / "source").mkdir()
    (pkg / "source" / "method.pdf").write_bytes(b"%PDF-1.4\n")
    index = {"documents": [{"id": "method", "file": "method.pdf", "role": "methodology"}]}
    (pkg / "parsed" / "index.json").write_text(json.dumps(index), encoding="utf-8")
    assert cli.main(["render", str(pkg), "--equation", "1"]) == 1
    out = capsys.readouterr().out
    assert "run `dgz extract` first" in out
    assert not (pkg / "rendered").exists()
