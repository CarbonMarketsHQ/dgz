"""Agent skills that ship with dgz, and installing them where an agent reads them.

The skills live in the repository's `skills/` directory. A wheel carries them
as `dgz/_skills/`; a clone or an editable install reads `skills/` directly.

    dgz skills list
    dgz skills install [--agent claude-code|codex|agents] [--global] [--dest DIR] [--force]

Install copies each skill into `<dest>/<name>/` and records the SHA-256 of every
file it wrote in `<dest>/<name>/.dgz-skill.json`. On the next install a skill
whose files still match that record is updated in place; a skill whose files
were edited since, or that dgz did not install, is kept unless `--force` is given.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from typing import Dict, List, Optional, Tuple

MANIFEST = ".dgz-skill.json"

# Project-scope directory (relative to the current directory) and global
# directory for each agent. Codex reads `.agents/skills` from the working
# directory up to the repository root, and `$HOME/.agents/skills` for the user.
AGENT_DIRS: Dict[str, Tuple[str, str]] = {
    "claude-code": (os.path.join(".claude", "skills"), os.path.join("~", ".claude", "skills")),
    "codex": (os.path.join(".agents", "skills"), os.path.join("~", ".agents", "skills")),
    "agents": (os.path.join(".agents", "skills"), os.path.join("~", ".agents", "skills")),
}
DEFAULT_AGENT = "claude-code"


class SkillsError(Exception):
    pass


def source_dir() -> str:
    """Where the bundled skills are: inside the installed package, else the checkout."""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "_skills"), os.path.join(os.path.dirname(here), "skills")):
        if os.path.isdir(candidate):
            return candidate
    raise SkillsError("no bundled skills found; this dgz installation is incomplete")


def _frontmatter(path: str) -> Dict[str, object]:
    import yaml

    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    block = text[3:end]
    try:
        data = yaml.safe_load(block) or {}
    except yaml.YAMLError:
        # Agents read SKILL.md front matter leniently, so a description with an
        # unquoted colon still loads there. Read `key: value` lines the same way.
        data = {}
        for line in block.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip() and not line.startswith((" ", "\t")):
                data[key.strip()] = value.strip().strip('"')
    return data if isinstance(data, dict) else {}


def bundled() -> List[Dict[str, str]]:
    """Each bundled skill: name, description and the directory it is read from."""
    root = source_dir()
    out = []
    for entry in sorted(os.listdir(root)):
        skill_md = os.path.join(root, entry, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        meta = _frontmatter(skill_md)
        out.append({
            "name": str(meta.get("name") or entry),
            "description": " ".join(str(meta.get("description") or "").split()),
            "path": os.path.join(root, entry),
        })
    return out


def destination(agent: Optional[str] = None, global_: bool = False, dest: Optional[str] = None) -> str:
    """The skills directory to install into. `dest` wins over agent and scope."""
    if dest:
        return os.path.abspath(os.path.expanduser(dest))
    agent = agent or DEFAULT_AGENT
    if agent not in AGENT_DIRS:
        raise SkillsError("unknown agent %r; choose one of: %s" % (agent, ", ".join(AGENT_DIRS)))
    project, home = AGENT_DIRS[agent]
    return os.path.abspath(os.path.expanduser(home) if global_ else project)


def _files(directory: str) -> Dict[str, str]:
    """Relative path -> SHA-256 for every file under a directory, the manifest excepted."""
    out = {}
    for base, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name == MANIFEST or name.endswith((".pyc", ".pyo")):
                continue
            full = os.path.join(base, name)
            with open(full, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            out[os.path.relpath(full, directory).replace(os.sep, "/")] = digest
    return out


def _recorded(target: str) -> Optional[Dict[str, str]]:
    path = os.path.join(target, MANIFEST)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    return files if isinstance(files, dict) else None


def _copy(source: str, target: str, version: str) -> None:
    if os.path.isdir(target):
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", MANIFEST))
    with open(os.path.join(target, MANIFEST), "w", encoding="utf-8") as fh:
        json.dump({"installed_by": "dgz", "dgz_version": version, "files": _files(target)}, fh, indent=1)
        fh.write("\n")


def install(dest_dir: str, force: bool = False, version: str = "") -> List[Dict[str, str]]:
    """Install every bundled skill into `dest_dir`. Returns one row per skill.

    status is one of: installed, updated, unchanged, replaced (with --force),
    kept (edited since install, or not installed by dgz; pass --force).
    """
    rows = []
    os.makedirs(dest_dir, exist_ok=True)
    for skill in bundled():
        target = os.path.join(dest_dir, skill["name"])
        row = {"name": skill["name"], "path": target}
        if not os.path.exists(target):
            _copy(skill["path"], target, version)
            row["status"] = "installed"
        else:
            current = _files(target)
            if current == _files(skill["path"]):
                row["status"] = "unchanged"
            elif current == _recorded(target):
                _copy(skill["path"], target, version)
                row["status"] = "updated"
            elif force:
                _copy(skill["path"], target, version)
                row["status"] = "replaced"
            else:
                row["status"] = "kept"
        rows.append(row)
    return rows
