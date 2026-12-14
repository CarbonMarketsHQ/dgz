"""`dgz doctor` and `dgz setup`, with every subprocess and network call stubbed.

Nothing here installs anything or contacts a Guardian instance: `shutil.which`,
the command runners and the gdn import are replaced, and HOME
points at a temporary directory.
"""

from __future__ import annotations

import json
import shutil
import sys
import types

import pytest

from dgz import cli, doctor, onboard

SECRET = "sk-test-value-that-must-never-print"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DGZ_ENV_FILE", str(tmp_path / "absent.env"))
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "DGZ_PROVIDER",
                 "AZURE_AI_ENDPOINT", "AZURE_AI_KEY", "AZURE_AI_DEPLOYMENT", "DGZ_MODEL"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def fake_machine(monkeypatch, programs, responses, gdn_module=True):
    """Programs on PATH, canned (code, stdout, stderr) per command, and whether gdn imports."""
    monkeypatch.setattr(shutil, "which", lambda p: "/fake/bin/%s" % p if p in programs else None)

    def run(cmd, timeout=60):
        key = " ".join([cmd[0].rsplit("/", 1)[-1]] + list(cmd[1:]))
        return responses.get(key, (127, "", "not found"))

    monkeypatch.setattr(doctor, "run", run)
    if gdn_module:
        monkeypatch.setitem(sys.modules, "gdn", types.SimpleNamespace(__version__="0.3.0"))
    else:
        monkeypatch.setitem(sys.modules, "gdn", None)  # makes `import gdn` raise ImportError


HEALTHY = {
    "gdn --version": (0, "gdn 0.3.1\n", ""),
    "gdn whoami": (0, json.dumps({"url": "https://guardian.example.org", "username": "someone"}), ""),
    "node --version": (0, "v22.11.0\n", ""),
    "pdftoppm -v": (0, "", "pdftoppm version 25.6.0\n"),
    "git --version": (0, "git version 2.47.0\n", ""),
}
ALL_PROGRAMS = {"gdn", "node", "marker_single", "pdftoppm", "git"}


def _doctor(capsys):
    code = cli.main(["doctor"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_doctor_passes_when_everything_required_is_present(sandbox, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    fake_machine(monkeypatch, ALL_PROGRAMS, HEALTHY)
    code, report, err = _doctor(capsys)
    assert code == 0 and report["ok"] is True
    by = {c["name"]: c for c in report["checks"]}
    assert by["gdn command"]["version"] == "0.3.1"
    assert by["Guardian session"]["url"] == "https://guardian.example.org"
    assert by["model key"]["set"] == ["GEMINI_API_KEY"]
    assert "every required check passes" in err
    assert SECRET not in json.dumps(report) and SECRET not in err
    assert "someone" not in json.dumps(report)


def test_doctor_fails_on_required_and_names_each_fix(sandbox, monkeypatch, capsys):
    responses = dict(HEALTHY)
    responses["gdn --version"] = (0, "gdn 0.2.0\n", "")
    responses["gdn whoami"] = (1, "", "not logged in")
    fake_machine(monkeypatch, ALL_PROGRAMS - {"node"}, responses, gdn_module=False)
    code, report, err = _doctor(capsys)
    assert code == 1
    assert set(report["failed_required"]) == {"gdn command", "gdn library", "Guardian session",
                                              "model key", "node"}
    by = {c["name"]: c for c in report["checks"]}
    assert "uv tool upgrade gdn" in by["gdn command"]["fix"]
    assert "gdn login" in by["Guardian session"]["fix"]
    assert "GEMINI_API_KEY" in by["model key"]["fix"]
    assert "nodejs.org" in by["node"]["fix"]
    assert "5 required check(s) fail" in err


def test_doctor_unreachable_guardian_is_not_called_a_login_problem(sandbox, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    responses = dict(HEALTHY)
    responses["gdn whoami"] = (3, "", "gdn: could not reach http://localhost:3000\n")  # EXIT_UNAVAILABLE
    fake_machine(monkeypatch, ALL_PROGRAMS, responses)
    code, report, _ = _doctor(capsys)
    assert code == 1
    session = {c["name"]: c for c in report["checks"]}["Guardian session"]
    assert "could not be reached" in session["detail"] and "localhost:3000" in session["detail"]
    assert "docker compose start" in session["fix"] and "not logged in" not in session["detail"]


def test_doctor_missing_gdn_points_at_setup(sandbox, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    fake_machine(monkeypatch, ALL_PROGRAMS - {"gdn"}, HEALTHY)
    code, report, _err = _doctor(capsys)
    assert code == 1
    by = {c["name"]: c for c in report["checks"]}
    assert "dgz setup" in by["gdn command"]["fix"]
    assert by["Guardian session"]["ok"] is False


def test_doctor_optional_tools_never_change_the_exit_code(sandbox, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    fake_machine(monkeypatch, {"gdn", "node"}, HEALTHY)
    code, report, err = _doctor(capsys)
    assert code == 0
    assert set(report["missing_optional"]) == {"marker", "pdftoppm", "git"}
    assert "warn" in err


def test_doctor_reads_azure_settings_by_name_only(sandbox, monkeypatch, capsys):
    monkeypatch.setenv("DGZ_PROVIDER", "azure")
    monkeypatch.setenv("AZURE_AI_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("AZURE_AI_KEY", SECRET)
    fake_machine(monkeypatch, ALL_PROGRAMS, HEALTHY)
    code, report, err = _doctor(capsys)
    key = {c["name"]: c for c in report["checks"]}["model key"]
    assert code == 1 and key["missing"] == ["AZURE_AI_DEPLOYMENT"]
    assert SECRET not in json.dumps(report) and SECRET not in err


# --------------------------------------------------------------------------- #
# dgz setup
# --------------------------------------------------------------------------- #

@pytest.fixture
def setup_env(sandbox, monkeypatch):
    """A machine with uv and no gdn; records every attached command setup runs."""
    state = {"calls": [], "gdn": None, "subcommands": set(), "whoami": 1, "tty": False,
             "programs": {"uv"}}

    def which(p):
        if p == "gdn":
            return state["gdn"]
        return "/fake/bin/%s" % p if p in state["programs"] else None

    def run(cmd, timeout=60):
        name = cmd[0].rsplit("/", 1)[-1]
        rest = list(cmd[1:])
        if name == "gdn" and rest == ["--version"]:
            return 0, "gdn 0.3.0\n", ""
        if name == "gdn" and rest == ["whoami"]:
            return state["whoami"], "{}", ""
        if name == "gdn" and len(rest) == 2 and rest[1] == "--help":
            return (0 if rest[0] in state["subcommands"] else 2), "", ""
        if name == "uv" and rest == ["tool", "dir", "--bin"]:
            return 0, str(sandbox / "tool-bin") + "\n", ""
        return 127, "", ""

    def call(cmd):
        state["calls"].append(list(cmd))
        if cmd[:3] == ["uv", "tool", "install"] or cmd[:2] == ["pipx", "install"]:
            state["gdn"] = "/fake/bin/gdn"
        return 0

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(doctor, "run", run)
    monkeypatch.setattr(onboard, "call", call)
    monkeypatch.setattr(onboard.sys, "stdin", types.SimpleNamespace(isatty=lambda: state["tty"]))
    monkeypatch.setattr(doctor, "run_checks", lambda: {"ok": True, "failed_required": [], "missing_optional": [],
                                                      "required": [], "optional": [], "checks": []})
    return state


def test_setup_installs_gdn_from_pypi_with_uv(setup_env, capsys):
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 0
    assert setup_env["calls"] == [["uv", "tool", "install", "gdn"]]
    assert "installed: gdn 0.3.0" in capsys.readouterr().out


def test_setup_uses_pipx_without_uv_and_stops_without_either(setup_env, capsys):
    setup_env["programs"] = {"pipx"}
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 0
    assert setup_env["calls"] == [["pipx", "install", "gdn"]]
    setup_env.update(calls=[], gdn=None, programs=set())
    capsys.readouterr()
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 1
    out = capsys.readouterr().out
    assert setup_env["calls"] == [] and "neither uv nor pipx" in out and "uv tool install gdn" in out


def test_setup_leaves_an_installed_gdn_alone(setup_env, capsys):
    setup_env["gdn"] = "/fake/bin/gdn"
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 0
    assert setup_env["calls"] == []
    assert "found: gdn 0.3.0" in capsys.readouterr().out


def test_setup_login_runs_at_a_terminal_and_never_passes_a_password(setup_env, capsys):
    setup_env.update(gdn="/fake/bin/gdn", tty=True)
    assert cli.main(["setup", "--yes", "--skip-skills", "--url", "https://guardian.example.org"]) == 0
    assert setup_env["calls"] == [["/fake/bin/gdn", "login", "--url", "https://guardian.example.org"]]
    assert not any("--password" in c for call in setup_env["calls"] for c in call)


def test_setup_login_is_skipped_when_logged_in_or_without_a_terminal(setup_env, capsys):
    setup_env.update(gdn="/fake/bin/gdn", whoami=0, tty=True)
    assert cli.main(["setup", "--yes", "--skip-skills"]) == 0
    assert setup_env["calls"] == [] and "already logged in" in capsys.readouterr().out
    setup_env.update(whoami=1, tty=False)
    assert cli.main(["setup", "--yes", "--skip-skills"]) == 0
    assert setup_env["calls"] == [] and "Run `gdn login` yourself" in capsys.readouterr().out


def test_setup_skills_passes_flags_to_both_and_notes_a_missing_gdn_command(setup_env, sandbox, capsys):
    setup_env["gdn"] = "/fake/bin/gdn"
    dest = sandbox / "skills"
    assert cli.main(["setup", "--yes", "--skip-login", "--dest", str(dest), "--agent", "codex"]) == 0
    out = capsys.readouterr().out
    assert "no `skills` command yet" in out
    assert {p.name for p in dest.iterdir()} == {"dgz", "methodology-registry-parity"}
    setup_env["subcommands"].add("skills")
    assert cli.main(["setup", "--yes", "--skip-login", "--dest", str(dest), "--agent", "codex"]) == 0
    assert setup_env["calls"] == [["/fake/bin/gdn", "skills", "install", "--agent", "codex",
                                   "--dest", str(dest)]]


def test_setup_source_fetch_only_when_asked(setup_env, capsys):
    setup_env["gdn"] = "/fake/bin/gdn"
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 0
    assert setup_env["calls"] == []
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills", "--source"]) == 0
    assert "no `source` command yet" in capsys.readouterr().out
    setup_env["subcommands"].add("source")
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills", "--source-full"]) == 0
    assert setup_env["calls"] == [["/fake/bin/gdn", "source", "fetch", "--full"]]


def test_setup_exit_code_follows_doctor(setup_env, monkeypatch, capsys):
    setup_env["gdn"] = "/fake/bin/gdn"
    monkeypatch.setattr(doctor, "run_checks", lambda: {"ok": False, "failed_required": ["model key"],
                                                      "missing_optional": [], "required": ["model key"],
                                                      "optional": [], "checks": []})
    assert cli.main(["setup", "--yes", "--skip-login", "--skip-skills"]) == 1
