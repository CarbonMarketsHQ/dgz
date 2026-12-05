"""`dgz skills`: the bundled agent skills and where they are installed.

Every case installs into a temporary directory, with HOME and the working
directory pointed at it, so no real skills directory is read or written.
"""

from __future__ import annotations

import json
import os

import pytest

from dgz import cli, skills

NAMES = {"dgz", "methodology-registry-parity"}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(work)
    return home, work


def test_list_names_every_bundled_skill(capsys):
    assert {s["name"] for s in skills.bundled()} == NAMES
    assert all(s["description"] for s in skills.bundled())
    assert cli.main(["skills", "list"]) == 0
    out = capsys.readouterr().out
    assert "dgz " in out and "methodology-registry-parity" in out


@pytest.mark.parametrize("argv, where", [
    ([], ("work", ".claude", "skills")),
    (["--global"], ("home", ".claude", "skills")),
    (["--agent", "agents"], ("work", ".agents", "skills")),
    (["--agent", "codex"], ("work", ".agents", "skills")),
    (["--agent", "codex", "--global"], ("home", ".agents", "skills")),
])
def test_install_resolves_agent_and_scope(sandbox, capsys, argv, where):
    home, work = sandbox
    root = {"home": home, "work": work}[where[0]].joinpath(*where[1:])
    assert cli.main(["skills", "install", *argv]) == 0
    assert {p.name for p in root.iterdir()} == NAMES
    out = capsys.readouterr().out
    assert "installed  dgz" in out and str(root / "dgz") in out
    assert (root / "dgz" / "SKILL.md").read_bytes() == \
        open(os.path.join(skills.source_dir(), "dgz", "SKILL.md"), "rb").read()


def test_dest_overrides_agent_and_scope(sandbox, tmp_path):
    home, work = sandbox
    dest = tmp_path / "elsewhere"
    assert cli.main(["skills", "install", "--global", "--dest", str(dest)]) == 0
    assert {p.name for p in dest.iterdir()} == NAMES
    assert not (home / ".claude").exists() and not (work / ".claude").exists()


def test_a_second_install_is_unchanged_and_an_old_unedited_copy_is_updated(sandbox, tmp_path, capsys):
    dest = tmp_path / "d"
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 0
    capsys.readouterr()
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 0
    assert capsys.readouterr().out.count("unchanged") == 2
    # Simulate a copy installed by an older dgz: different content, matching its manifest.
    skill = dest / "dgz"
    (skill / "SKILL.md").write_text("---\nname: dgz\ndescription: older\n---\n", encoding="utf-8")
    manifest = json.loads((skill / skills.MANIFEST).read_text(encoding="utf-8"))
    manifest["files"] = skills._files(str(skill))
    (skill / skills.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 0
    assert "updated    dgz" in capsys.readouterr().out
    assert "older" not in (skill / "SKILL.md").read_text(encoding="utf-8")


def test_an_edited_skill_is_kept_without_force_and_replaced_with_it(sandbox, tmp_path, capsys):
    dest = tmp_path / "d"
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 0
    edited = dest / "dgz" / "SKILL.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmy local note\n", encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 1
    captured = capsys.readouterr()
    assert "kept       dgz" in captured.out and "--force" in captured.err
    assert "my local note" in edited.read_text(encoding="utf-8")
    assert cli.main(["skills", "install", "--dest", str(dest), "--force"]) == 0
    assert "replaced   dgz" in capsys.readouterr().out
    assert "my local note" not in edited.read_text(encoding="utf-8")


def test_a_skill_dgz_did_not_install_is_kept(sandbox, tmp_path, capsys):
    dest = tmp_path / "d"
    (dest / "dgz").mkdir(parents=True)
    (dest / "dgz" / "SKILL.md").write_text("someone else's skill\n", encoding="utf-8")
    assert cli.main(["skills", "install", "--dest", str(dest)]) == 1
    assert (dest / "dgz" / "SKILL.md").read_text(encoding="utf-8") == "someone else's skill\n"
    assert (dest / "methodology-registry-parity" / "SKILL.md").exists()


def test_front_matter_with_an_unquoted_colon_still_reads(tmp_path):
    path = tmp_path / "SKILL.md"
    path.write_text("---\nname: x\ndescription: Does a thing. Triggers: x, y\n---\nbody\n", encoding="utf-8")
    meta = skills._frontmatter(str(path))
    assert meta["name"] == "x" and meta["description"] == "Does a thing. Triggers: x, y"
