"""`dgz setup`: install gdn, log in to Guardian, install both skill sets, then check.

Guided for a person at a terminal, and fully non-interactive for an agent with
`--yes` and the `--skip-*` flags. The steps, in order:

    gdn      if `gdn` is not on PATH, install it with uv, else pipx. While gdn is
             not on PyPI, install it from git instead, which clones the Guardian
             repository and takes several minutes the first time.
    login    `gdn login`, interactively, unless `gdn whoami` already succeeds.
             A password is never taken as a flag value.
    skills   `gdn skills install` and `dgz skills install`, with the same
             --agent, --global and --dest.
    source   `gdn source fetch` (or `--full`), only when asked for.
    doctor   the checks `dgz doctor` runs.

A gdn subcommand that the installed gdn does not have yet is skipped with a note
rather than treated as a failure.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from typing import List, Optional, Sequence, Tuple

from . import doctor, skills

PYPI_JSON = "https://pypi.org/pypi/gdn/json"


def say(msg: str = "") -> None:
    print(msg, flush=True)


def call(cmd: Sequence[str]) -> int:
    """Run a command attached to this terminal, so a person sees and answers it."""
    try:
        return subprocess.call(list(cmd))
    except FileNotFoundError:
        return 127


def confirm(question: str, default: bool, assume_yes: bool) -> bool:
    if assume_yes:
        return default
    if not sys.stdin.isatty():
        return default
    hint = "[Y/n]" if default else "[y/N]"
    try:
        answer = input("%s %s " % (question, hint)).strip().lower()
    except EOFError:
        return default
    return default if not answer else answer in ("y", "yes")


def gdn_on_pypi(timeout: int = 10) -> Tuple[bool, str]:
    """Whether PyPI's `gdn` is the Guardian CLI. A different project of that name is refused."""
    try:
        with urllib.request.urlopen(PYPI_JSON, timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8")).get("info") or {}
    except urllib.error.HTTPError as exc:
        return False, "gdn is not on PyPI yet (HTTP %d)" % exc.code
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, "could not reach PyPI (%s)" % exc
    text = " ".join(str(v) for v in [info.get("summary"), info.get("home_page"),
                                     *(info.get("project_urls") or {}).values()]).lower()
    if "guardian" not in text:
        return False, "the gdn project on PyPI does not describe itself as the Guardian CLI"
    return True, "gdn %s is on PyPI" % info.get("version", "?")


def installer(spec: str) -> Optional[List[str]]:
    if shutil.which("uv"):
        return ["uv", "tool", "install", spec]
    if shutil.which("pipx"):
        return ["pipx", "install", spec]
    return None


def tool_bin_dirs() -> List[str]:
    """Where uv and pipx put tool commands, which may not be on PATH yet."""
    dirs = []
    if shutil.which("uv"):
        code, out, _ = doctor.run(["uv", "tool", "dir", "--bin"])
        if code == 0 and out.strip():
            dirs.append(out.strip())
    if shutil.which("pipx"):
        code, out, _ = doctor.run(["pipx", "environment", "--value", "PIPX_BIN_DIR"])
        if code == 0 and out.strip():
            dirs.append(out.strip())
    dirs.append(os.path.expanduser(os.path.join("~", ".local", "bin")))
    return dirs


def find_gdn() -> Optional[str]:
    path = shutil.which("gdn")
    if path:
        return path
    for d in tool_bin_dirs():
        candidate = os.path.join(d, "gdn")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def has_subcommand(gdn: str, name: str) -> bool:
    code, _out, _err = doctor.run([gdn, name, "--help"])
    return code == 0


def step_gdn(assume_yes: bool) -> Tuple[Optional[str], bool]:
    """Returns (path to gdn or None, whether setup can go on)."""
    path = find_gdn()
    if path:
        version = doctor.gdn_command(path)
        say("  gdn       found: %s" % version["detail"])
        if not version["ok"] and version.get("fix"):
            say("            %s" % version["fix"])
        if not shutil.which("gdn"):
            say("            %s is not on PATH. Add it, for example with `uv tool update-shell`."
                % os.path.dirname(path))
        library = doctor.gdn_library()
        if not library["ok"]:
            say("            dgz itself cannot import gdn, which the Guardian stage needs: %s" % library["fix"])
        return path, True

    on_pypi, why = gdn_on_pypi()
    spec = "gdn" if on_pypi else doctor.GDN_GIT
    cmd = installer(spec)
    if cmd is None:
        say("  gdn       not installed, and neither uv nor pipx is available. Install it yourself:")
        say("              uv tool install %s" % ("gdn" if on_pypi else '"%s"' % spec))
        say("            or install uv (https://docs.astral.sh/uv/) and run `dgz setup` again.")
        return None, False
    if not confirm("  gdn is not installed. Install it now with `%s`?" % " ".join(cmd), True, assume_yes):
        say("  gdn       skipped at your request")
        return None, True
    if not on_pypi:
        say("  gdn       %s, so installing from git." % why)
        say("            This first install clones the Guardian repository and can take several minutes.")
    say("  gdn       running: %s" % " ".join(cmd))
    code = call(cmd)
    if code != 0:
        say("  gdn       the install exited %d. Run the command above yourself to see the error." % code)
        return None, False
    path = find_gdn()
    if not path:
        say("  gdn       installed, but no gdn command was found on PATH or in the tool directories.")
        return None, False
    version = doctor.gdn_command(path)
    say("  gdn       installed: %s" % version["detail"])
    library = doctor.gdn_library()
    if not library["ok"]:
        say("            dgz itself cannot import gdn, which the Guardian stage needs: %s" % library["fix"])
    if not shutil.which("gdn"):
        say("            %s is not on PATH. Add it, for example with `uv tool update-shell`, then open a new shell."
            % os.path.dirname(path))
    return path, True


def step_login(gdn: str, url: Optional[str], assume_yes: bool) -> None:
    code, _out, _err = doctor.run([gdn, "whoami"])
    if code == 0:
        say("  login     already logged in (`gdn whoami` succeeds)")
        return
    if not sys.stdin.isatty():
        say("  login     skipped: logging in asks for a password, and there is no terminal to ask in.")
        say("            Run `gdn login` yourself%s." % (" --url %s" % url if url else ""))
        return
    cmd = [gdn, "login"] + (["--url", url] if url else [])
    say("  login     running: %s" % " ".join(cmd))
    code = call(cmd)
    if code != 0:
        say("  login     `gdn login` exited %d. Run it yourself; the gdn documentation covers each login option." % code)


def step_skills(gdn: Optional[str], agent: Optional[str], global_: bool, dest: Optional[str],
                force: bool) -> None:
    flags = (["--agent", agent] if agent else []) + (["--global"] if global_ else []) + \
            (["--dest", dest] if dest else []) + (["--force"] if force else [])
    if gdn and has_subcommand(gdn, "skills"):
        cmd = [gdn, "skills", "install"] + flags
        say("  skills    running: %s" % " ".join(cmd))
        code = call(cmd)
        if code != 0:
            say("  skills    `gdn skills install` exited %d" % code)
    elif gdn:
        say("  skills    this gdn has no `skills` command yet (it arrives in gdn 0.3.0); "
            "skipped the Guardian skills")
    else:
        say("  skills    no gdn, so the Guardian skills were skipped")
    try:
        target = skills.destination(agent, global_, dest)
        rows = skills.install(target, force=force, version=_version())
    except (skills.SkillsError, OSError) as exc:
        say("  skills    dgz skills install failed: %s" % exc)
        return
    for row in rows:
        say("  skills    %-10s %-30s -> %s" % (row["status"], row["name"], row["path"]))
    if any(r["status"] == "kept" for r in rows):
        say("            a dgz skill you edited was kept; pass --force to replace it")


def step_source(gdn: Optional[str], full: bool) -> None:
    if not gdn:
        say("  source    no gdn, so the Guardian source fetch was skipped")
        return
    if not has_subcommand(gdn, "source"):
        say("  source    this gdn has no `source` command yet (it arrives in gdn 0.3.0); skipped")
        return
    cmd = [gdn, "source", "fetch"] + (["--full"] if full else [])
    say("  source    running: %s" % " ".join(cmd))
    code = call(cmd)
    if code != 0:
        say("  source    `gdn source fetch` exited %d" % code)


def _version() -> str:
    from . import __version__
    return __version__


def run(args) -> int:
    assume_yes = bool(args.yes)
    say("dgz setup")
    gdn = None
    if args.skip_gdn:
        gdn = find_gdn()
        say("  gdn       skipped (--skip-gdn)%s" % ("; using %s" % gdn if gdn else ""))
    else:
        gdn, go_on = step_gdn(assume_yes)
        if not go_on:
            return 1

    if args.skip_login:
        say("  login     skipped (--skip-login)")
    elif gdn:
        step_login(gdn, args.url, assume_yes)
    else:
        say("  login     no gdn, so login was skipped")

    if args.skip_skills:
        say("  skills    skipped (--skip-skills)")
    elif confirm("  Install the Guardian and dgz agent skills?", True, assume_yes):
        step_skills(gdn, args.agent, args.global_, args.dest, args.force)
    else:
        say("  skills    skipped at your request")

    want_source = (args.source or args.source_full) and not args.skip_source
    if not want_source and not args.skip_source and not assume_yes:
        want_source = confirm("  Fetch Guardian's documentation and source for agents (gdn source fetch)?",
                              False, assume_yes)
    if want_source:
        step_source(gdn, args.source_full)
    else:
        say("  source    skipped (pass --source to fetch Guardian's documentation and source)")

    say("")
    say("dgz doctor")
    report = doctor.run_checks()
    say(doctor.summary(report))
    return 0 if report["ok"] else 1
