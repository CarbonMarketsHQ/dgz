"""Check that this machine has what the dgz workflow needs. Never installs anything.

    dgz doctor

Prints a JSON report on stdout and a short summary on stderr. Exits 0 when every
required check passes and 1 otherwise. Optional checks never change the exit code.

Required, because the full workflow cannot finish without them:
    gdn command      on PATH, version 0.3.0 or later (`dgz setup` installs it)
    gdn library      importable by dgz, for the Guardian stage
    Guardian session `gdn whoami` succeeds
    model key        for the extract stage
    node             for the parity stage

Optional, because a stage falls back or only one command needs them:
    marker_single    better PDF parsing in ingest (falls back to the text layer)
    pdftoppm         `dgz render`
    git              installing gdn from git, and `gdn source fetch`

Secrets are never read into the report: the model key check reports which
setting names are set, never a value, and the session check reports only
whether `gdn whoami` succeeded and the instance URL.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import env_file_path, read_env_file

GDN_MIN_VERSION = (0, 3, 0)
DGZ_GIT = "git+https://github.com/CarbonMarketsHQ/dgz"


def run(cmd: Sequence[str], timeout: int = 60) -> Tuple[int, str, str]:
    """Run a command and capture its output. A missing program is exit code 127."""
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "", "not found: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ds: %s" % (timeout, " ".join(cmd))
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def parse_version(text: str) -> Optional[Tuple[int, ...]]:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return None
    return tuple(int(g) for g in m.groups(default="0"))


def _fmt(version: Optional[Tuple[int, ...]]) -> str:
    return ".".join(str(n) for n in version) if version else "unknown"


def _in_checkout() -> bool:
    """True when dgz runs from a clone (an editable install), not an installed wheel."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.isfile(os.path.join(root, "pyproject.toml"))


def _check(name: str, required: bool, ok: bool, detail: str, fix: Optional[str] = None,
           **extra: Any) -> Dict[str, Any]:
    out = {"name": name, "required": required, "ok": ok, "detail": detail, "fix": None if ok else fix}
    out.update(extra)
    return out


def gdn_command(gdn: Optional[str] = None) -> Dict[str, Any]:
    path = gdn or shutil.which("gdn")
    if not path:
        return _check("gdn command", True, False, "gdn is not on PATH",
                      "run `dgz setup`, or install it yourself with `uv tool install gdn` "
                      "(or `pipx install gdn`)", path=None, version=None)
    code, out, err = run([path, "--version"])
    version = parse_version(out + err) if code == 0 else None
    if version is None:
        return _check("gdn command", True, False, "`gdn --version` failed at %s" % path,
                      "reinstall gdn: `uv tool install --force gdn`, or run `dgz setup`",
                      path=path, version=None)
    if version < GDN_MIN_VERSION:
        return _check("gdn command", True, False,
                      "gdn %s at %s is older than %s" % (_fmt(version), path, _fmt(GDN_MIN_VERSION)),
                      "upgrade gdn: `uv tool upgrade gdn` (or `pipx upgrade gdn`)",
                      path=path, version=_fmt(version))
    return _check("gdn command", True, True, "gdn %s at %s" % (_fmt(version), path),
                  path=path, version=_fmt(version))


def gdn_library() -> Dict[str, Any]:
    try:
        import gdn  # noqa: F401
        version = getattr(gdn, "__version__", "unknown")
        return _check("gdn library", True, True, "dgz can import gdn %s" % version, version=version)
    except ImportError:
        fix = ("add `--extra all` to `uv sync` in this checkout" if _in_checkout() else
               "reinstall dgz with its all extra: `uv tool install --force \"dgz[all] @ %s\"` "
               "(or `pipx install --include-deps \"dgz[all] @ %s\"`)" % (DGZ_GIT, DGZ_GIT))
        return _check("gdn library", True, False, "dgz cannot import gdn, which the Guardian stage needs",
                      fix, version=None)


def guardian_session(gdn: Optional[str]) -> Dict[str, Any]:
    if not gdn:
        return _check("Guardian session", True, False, "no gdn command to ask",
                      "install gdn first (see the gdn command check), then run `gdn login`", url=None)
    code, out, err = run([gdn, "whoami"])
    url = None
    try:
        data = json.loads(out)
        if isinstance(data, dict):
            data = data.get("data", data)
            url = data.get("url") if isinstance(data, dict) else None
    except ValueError:
        pass
    if code == 0:
        return _check("Guardian session", True, True,
                      "logged in" + (" to %s" % url if url else ""), url=url)
    if code == 3:  # gdn's EXIT_UNAVAILABLE: the instance did not answer at all, so a login will not help
        said = (err or out).strip().splitlines()
        return _check("Guardian session", True, False,
                      "`gdn whoami` exited 3: the Guardian instance could not be reached"
                      + (" (%s)" % said[0][:160] if said else ""),
                      "start Guardian (a local Docker install: Docker running, then `docker compose start` in "
                      "the Guardian folder), or point gdn at the right instance with `gdn login --url <URL>`",
                      url=None)
    return _check("Guardian session", True, False, "`gdn whoami` exited %d: not logged in" % code,
                  "run `gdn login` (Managed Guardian Service), or `gdn login --url <your Guardian URL>`",
                  url=None)


def _where(name: str, env_file: Dict[str, str]) -> Optional[str]:
    if os.environ.get(name):
        return "environment"
    if env_file.get(name):
        return "env file"
    return None


def model_key() -> Dict[str, Any]:
    env_file = read_env_file()
    provider = (os.environ.get("DGZ_PROVIDER") or env_file.get("DGZ_PROVIDER") or "gemini").lower()
    if provider == "azure":
        names = ("AZURE_AI_ENDPOINT", "AZURE_AI_KEY")
        set_ = {n: _where(n, env_file) for n in names}
        deployment = _where("DGZ_MODEL", env_file) or _where("AZURE_AI_DEPLOYMENT", env_file)
        missing = [n for n, w in set_.items() if not w] + ([] if deployment else ["AZURE_AI_DEPLOYMENT"])
        found = {n: w for n, w in set_.items() if w}
        ok = not missing
        fix = "set %s in your shell or in %s" % (", ".join(missing), env_file_path())
    else:
        names = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY")
        found = {n: w for n in names for w in [_where(n, env_file)] if w}
        missing = [] if found else ["GEMINI_API_KEY"]
        ok = bool(found)
        fix = "set GEMINI_API_KEY in your shell or in %s" % env_file_path()
    detail = ("%s: %s set" % (provider, ", ".join("%s (%s)" % kv for kv in found.items())) if ok
              else "%s: %s not set" % (provider, ", ".join(missing)))
    return _check("model key", True, ok, detail, fix, provider=provider, set=sorted(found), missing=missing)


TOOLS = (
    # name, program, version args, required, purpose, fix
    ("node", "node", ["--version"], True, "the parity stage runs policy blocks under Node.js",
     "install Node.js 22 from https://nodejs.org/ or your package manager"),
    ("marker", "marker_single", None, False, "better PDF parsing in ingest; without it ingest reads the text layer",
     "`uv tool install marker-pdf` (GPL-3.0; see docs/getting-started.md)"),
    ("pdftoppm", "pdftoppm", ["-v"], False, "`dgz render`",
     "`brew install poppler` or `apt-get install poppler-utils`"),
    ("git", "git", ["--version"], False, "installing gdn from git, and `gdn source fetch`",
     "install git from https://git-scm.com/"),
)


def tool(name: str, program: str, version_args: Optional[List[str]], required: bool,
         purpose: str, fix: str) -> Dict[str, Any]:
    path = shutil.which(program)
    if not path:
        return _check(name, required, False, "%s is not on PATH (%s)" % (program, purpose), fix,
                      path=None, version=None)
    version = None
    if version_args:
        code, out, err = run([path] + version_args)
        version = _fmt(parse_version(out + err)) if parse_version(out + err) else None
    detail = "%s%s at %s" % (program, " " + version if version else "", path)
    return _check(name, required, True, detail, path=path, version=version)


def run_checks() -> Dict[str, Any]:
    checks = [gdn_command()]
    gdn = checks[0].get("path")
    checks += [gdn_library(), guardian_session(gdn), model_key()]
    checks += [tool(*spec) for spec in TOOLS]
    failed = [c["name"] for c in checks if c["required"] and not c["ok"]]
    return {
        "ok": not failed,
        "failed_required": failed,
        "missing_optional": [c["name"] for c in checks if not c["required"] and not c["ok"]],
        "required": [c["name"] for c in checks if c["required"]],
        "optional": [c["name"] for c in checks if not c["required"]],
        "checks": checks,
    }


def summary(report: Dict[str, Any]) -> str:
    lines = []
    for c in report["checks"]:
        mark = "ok  " if c["ok"] else ("FAIL" if c["required"] else "warn")
        lines.append("  %s  %-17s %s" % (mark, c["name"], c["detail"]))
        if not c["ok"] and c.get("fix"):
            lines.append("        -> %s" % c["fix"])
    lines.append("")
    lines.append("  required: %s" % ", ".join(report["required"]))
    lines.append("  optional: %s" % ", ".join(report["optional"]))
    if report["ok"]:
        lines.append("  every required check passes")
    else:
        lines.append("  %d required check(s) fail: %s" % (len(report["failed_required"]),
                                                        ", ".join(report["failed_required"])))
    return "\n".join(lines)


def main() -> int:
    report = run_checks()
    print(json.dumps(report, indent=1))
    print(summary(report), file=sys.stderr)
    return 0 if report["ok"] else 1
