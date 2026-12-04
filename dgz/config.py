"""Settings lookup.

Every setting dgz reads goes through `setting()`, so the lookup order is
defined once and documented once (docs/configuration.md):

    1. the process environment
    2. an env file: the path in DGZ_ENV_FILE if that is set, otherwise
       `.dgz.env` in the current working directory

The first non-empty value wins. Nothing is read from any other location, so a
run depends only on the shell and the directory it was started in.

The env file is `KEY=value` lines. Blank lines and `#` comments are ignored,
an `export ` prefix is accepted, and one pair of surrounding quotes is
stripped. Values are never printed by dgz.
"""

from __future__ import annotations

import os
from typing import Dict, Optional

ENV_FILE_NAME = ".dgz.env"


def env_file_path() -> str:
    """The env file this process reads, whether or not it exists."""
    explicit = os.environ.get("DGZ_ENV_FILE")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    return os.path.abspath(ENV_FILE_NAME)


def read_env_file(path: Optional[str] = None) -> Dict[str, str]:
    """Parse an env file. A missing file is an empty mapping, not an error."""
    path = path or env_file_path()
    out: Dict[str, str] = {}
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key:
                out.setdefault(key, value)
    return out


def setting(name: str, default: Optional[str] = None) -> Optional[str]:
    """One setting, from the environment first and the env file second."""
    value = os.environ.get(name)
    if value:
        return value
    value = read_env_file().get(name)
    if value:
        return value
    return default


def first_setting(*names: str) -> Optional[str]:
    """The first of several names that has a value, in the order given."""
    for name in names:
        value = setting(name)
        if value:
            return value
    return None
