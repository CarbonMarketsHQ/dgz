"""Sync a package's policy block copies from the release candidate.

Why this exists
---------------
`<package>/policy/blocks/` holds copies of the policy's JavaScript and math
blocks. The parity, calc and coverage stages read those copies, not the bundle
being shipped. Kept by hand, the copies drift: every gate report then describes a
policy nobody is going to publish, and an error in the candidate's calculation
can hide behind a stale copy that still agrees with the reference engine.

A gate that scores a hand-maintained copy of the artefact under test is not a
gate. This makes the copy derived, and `--check` makes drift an error rather than
something you have to notice.

    dgz sync <package> --bundle <candidate.policy>
    dgz sync <package> --bundle <dir> --check     # exit 1 if out of step
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from .contracts import Package


class SyncError(Exception):
    pass


def open_bundle(path: str) -> Tuple[str, Optional[str]]:
    """Return (directory containing policy.json, tempdir to clean up).

    Accepts an unzipped bundle directory or a `.policy` zip archive, because
    both are what people actually have on disk.
    """
    path = os.path.abspath(path)
    if os.path.isdir(path):
        if not os.path.exists(os.path.join(path, "policy.json")):
            raise SyncError(f"{path} has no policy.json")
        return path, None
    if not zipfile.is_zipfile(path):
        raise SyncError(f"{path} is neither a bundle directory nor a .policy archive")
    tmp = tempfile.mkdtemp(prefix="dgz-bundle-")
    with zipfile.ZipFile(path) as z:
        z.extractall(tmp)
    if not os.path.exists(os.path.join(tmp, "policy.json")):
        shutil.rmtree(tmp, ignore_errors=True)
        raise SyncError(f"{path} contains no policy.json")
    return tmp, tmp


def block_sources(bundle_dir: str) -> Dict[str, str]:
    """Every block's source, keyed by the filename it belongs in.

    Guardian stores a customLogicBlock's code as `expression` (a string) and a
    mathBlock's as `expression.code` alongside `expression.formulas`. Both are
    written out: the `.js` is what parity executes, the `.math.json` is what
    `dgz.latex` compiles into the `formulas` the block's `EQ()` calls reach.
    """
    with open(os.path.join(bundle_dir, "policy.json"), encoding="utf-8") as fh:
        policy = json.load(fh)

    blocks: List[Dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "blockType" in node:
                blocks.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(policy)

    out: Dict[str, str] = {}
    for block in blocks:
        tag = block.get("tag")
        if not tag:
            continue
        expression = block.get("expression")
        if isinstance(expression, str) and expression.strip():
            out[f"{tag}.js"] = expression
        elif isinstance(expression, dict):
            code = expression.get("code")
            if isinstance(code, str) and code.strip():
                out[f"{tag}.js"] = code
            if expression.get("formulas") or code:
                out[f"{tag}.math.json"] = json.dumps(expression, indent=1, ensure_ascii=False)
        elif isinstance(block.get("code"), str) and block["code"].strip():
            out[f"{tag}.js"] = block["code"]
    return out


def run(
    pkg: Package,
    bundle: str,
    check: bool = False,
    backup: bool = True,
) -> Dict[str, Any]:
    bundle_dir, tmp = open_bundle(bundle)
    try:
        wanted = block_sources(bundle_dir)
        target = pkg.path("policy", "blocks")
        os.makedirs(target, exist_ok=True)

        have = {
            f: open(os.path.join(target, f), encoding="utf-8").read()
            for f in sorted(os.listdir(target))
            if f.endswith((".js", ".math.json"))
        }

        added = sorted(set(wanted) - set(have))
        removed = sorted(set(have) - set(wanted))
        changed = sorted(f for f in set(wanted) & set(have) if wanted[f].strip() != have[f].strip())
        in_step = not (added or removed or changed)

        if check or in_step:
            return {
                "in_step": in_step, "added": added, "removed": removed,
                "changed": changed, "written": [], "backup": "", "bundle": os.path.abspath(bundle),
            }

        backup_dir = ""
        if backup and have:
            backup_dir = target + ".bak"
            n = 1
            while os.path.exists(backup_dir):
                n += 1
                backup_dir = f"{target}.bak{n}"
            shutil.copytree(target, backup_dir)

        for name, source in wanted.items():
            with open(os.path.join(target, name), "w", encoding="utf-8") as fh:
                fh.write(source)
        # A block the candidate no longer defines is not evidence, it is a trap:
        # a stage reading it is scoring code that will never run.
        for name in removed:
            os.remove(os.path.join(target, name))

        return {
            "in_step": False, "added": added, "removed": removed, "changed": changed,
            "written": sorted(wanted), "backup": backup_dir, "bundle": os.path.abspath(bundle),
        }
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
