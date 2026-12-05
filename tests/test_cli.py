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


UAT = "https://projecthub-uat.verra.org/dpm-api"


def _hub(tmp_path, monkeypatch, capsys, *extra, env_base=None):
    """Run `dgz hub` against a stub template fetch and return (exit, stderr, report, bases)."""
    from dgz import hub
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DGZ_ENV_FILE", str(tmp_path / "absent.env"))
    if env_base:
        monkeypatch.setenv("DGZ_HUB_BASE", env_base)
    else:
        monkeypatch.delenv("DGZ_HUB_BASE", raising=False)
    bases = []

    def fake_fetch(kind, standard, methodology, modules=None, base=hub.DEFAULT_BASE, **_kw):
        bases.append(base)
        return {"type": "object", "properties": {}}

    monkeypatch.setattr(hub, "fetch_template", fake_fetch)
    bundle = _numeric_bundle(tmp_path / "bundle")
    out = tmp_path / "hub.json"
    code = cli.main(["hub", str(bundle), "--template", "project-description:vcs:vm0047",
                     "--out", str(out), *extra])
    err = capsys.readouterr().err
    return code, err, json.loads(out.read_text(encoding="utf-8")), bases


def test_hub_default_base_is_flagged_as_a_test_environment(tmp_path, monkeypatch, capsys):
    code, err, report, bases = _hub(tmp_path, monkeypatch, capsys)
    assert code == 0
    assert bases == [UAT]
    assert "dgz hub: note: The templates come from Verra's test Project Hub" in err
    assert "--base or DGZ_HUB_BASE" in err
    assert report["registry_environment"] == "test"
    assert report["registry_base"] == UAT
    assert "registry account" in report["registry_note"]


def test_hub_explicit_uat_or_test_host_is_flagged(tmp_path, monkeypatch, capsys):
    code, err, report, _ = _hub(tmp_path, monkeypatch, capsys, "--base", UAT + "/")
    assert code == 0 and report["registry_environment"] == "test"
    assert "Verra's test Project Hub" in err
    code, err, report, bases = _hub(tmp_path, monkeypatch, capsys,
                                    env_base="https://registry-test.example.org/api")
    assert code == 0 and bases == ["https://registry-test.example.org/api"]
    assert report["registry_environment"] == "test"
    assert "a registry test environment (registry-test.example.org)" in err


def test_hub_production_base_prints_no_notice(tmp_path, monkeypatch, capsys):
    code, err, report, bases = _hub(tmp_path, monkeypatch, capsys,
                                    "--base", "https://projecthub.verra.org/dpm-api")
    assert code == 0 and bases == ["https://projecthub.verra.org/dpm-api"]
    assert "note:" not in err
    assert report["registry_environment"] == "production"
    assert report["registry_note"] is None


def test_hub_template_file_names_no_registry_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DGZ_HUB_BASE", raising=False)
    template = tmp_path / "template.json"
    template.write_text(json.dumps({"type": "object", "properties": {}}), encoding="utf-8")
    bundle = _numeric_bundle(tmp_path / "bundle")
    out = tmp_path / "hub.json"
    assert cli.main(["hub", str(bundle), "--template-file", str(template), "--out", str(out)]) == 0
    assert "note:" not in capsys.readouterr().err
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["registry_environment"] is None and report["registry_base"] is None


def test_registry_environment_reads_host_parts_not_substrings():
    from dgz import hub
    assert hub.registry_environment("https://uat.example.org/api")["environment"] == "test"
    assert hub.registry_environment("https://example-staging.org")["environment"] == "test"
    assert hub.registry_environment("https://attestation.example.org")["environment"] == "production"
    assert hub.registry_environment("https://contest.example.org")["environment"] == "production"
