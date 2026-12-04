"""Fetch a package's public inputs, pinned by SHA-256.

A methodology PDF and a published policy bundle are other people's documents,
so the repository does not copy them. A package lists where each one is
published and the SHA-256 of the exact file it was built against, in
`sources.yaml`:

    sources:
      - dest: source/methodology.pdf
        url: https://example.org/methodology.pdf
        sha256: <64 hex characters>
      - dest: bundle/policy.policy
        url: https://raw.githubusercontent.com/<owner>/<repo>/<commit>/<path>
        sha256: <64 hex characters>
        unpack: bundle/policy          # optional: unzip into this directory

`dgz fetch <package>` downloads each file into the package, refuses one whose
hash differs, and leaves a file that is already present and correct alone. A
mismatch means the publisher changed the document, and a run against the new
one is a different run, so it is an error rather than a warning.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from typing import Any, Callable, Dict, List, Optional

SOURCES_FILE = "sources.yaml"
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"
_RAW = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/(.+)$")


class FetchError(Exception):
    pass


def _user_agent() -> str:
    from . import __version__

    return f"dgz/{__version__}"


def sources_path(target: str) -> str:
    """`target` is a package directory or a sources.yaml file."""
    if os.path.isdir(target):
        return os.path.join(target, SOURCES_FILE)
    return target


def load_sources(target: str) -> List[Dict[str, Any]]:
    import yaml

    path = sources_path(target)
    if not os.path.isfile(path):
        raise FetchError(f"no {SOURCES_FILE} at {path}")
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    entries = data.get("sources") or []
    for i, e in enumerate(entries):
        for key in ("dest", "url", "sha256"):
            if not e.get(key):
                raise FetchError(f"{path}: source {i + 1} has no {key}")
        if not re.fullmatch(r"[0-9a-f]{64}", str(e["sha256"]).lower()):
            raise FetchError(f"{path}: source {i + 1}: sha256 is not 64 hex characters")
        if os.path.isabs(e["dest"]) or ".." in e["dest"].replace("\\", "/").split("/"):
            raise FetchError(f"{path}: source {i + 1}: dest must be a path inside the package")
    return entries


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: str, timeout: int = 120) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": _user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


def _lfs_media_url(url: str) -> Optional[str]:
    """The Git LFS download URL for a raw.githubusercontent.com file, if it is one."""
    m = _RAW.match(url)
    if not m:
        return None
    owner, repo, rest = m.groups()
    return f"https://media.githubusercontent.com/media/{owner}/{repo}/{rest}"


def _is_lfs_pointer(path: str) -> bool:
    with open(path, "rb") as fh:
        return fh.read(len(LFS_POINTER)) == LFS_POINTER


def _unpack(archive: str, into: str) -> int:
    root = os.path.realpath(into)
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        for member in names:
            target = os.path.realpath(os.path.join(into, member))
            if target != root and not target.startswith(root + os.sep):
                raise FetchError(f"{archive}: unsafe path in archive: {member}")
        os.makedirs(into, exist_ok=True)
        z.extractall(into)
    return len(names)


def fetch(target: str, force: bool = False, say: Callable[[str], None] = print) -> int:
    """Fetch every source. Returns a process exit code: 0 when all are present and verified."""
    root = os.path.dirname(os.path.abspath(sources_path(target)))
    entries = load_sources(target)
    failed = 0
    for e in entries:
        dest = os.path.join(root, e["dest"])
        want = str(e["sha256"]).lower()
        rel = os.path.relpath(dest, root)

        if os.path.exists(dest) and not force:
            have = sha256_of(dest)
            if have == want:
                say(f"  present   {rel}")
                _maybe_unpack(e, dest, root, force, say)
                continue
            say(f"  MISMATCH  {rel}: on disk {have[:12]}, sources.yaml pins {want[:12]} "
                f"(pass --force to download again)")
            failed += 1
            continue

        os.makedirs(os.path.dirname(dest), exist_ok=True)
        fd, part = tempfile.mkstemp(prefix=".dgz-fetch-", dir=os.path.dirname(dest))
        os.close(fd)
        try:
            try:
                _download(e["url"], part)
                if _is_lfs_pointer(part):
                    media = _lfs_media_url(e["url"])
                    if not media:
                        raise FetchError("the URL serves a Git LFS pointer, not the file")
                    _download(media, part)
            except (urllib.error.URLError, OSError) as exc:
                raise FetchError(f"download failed: {exc}") from exc
            have = sha256_of(part)
            if have != want:
                raise FetchError(f"downloaded file hashes to {have[:12]}, sources.yaml pins "
                                 f"{want[:12]}; the publisher may have changed it")
            os.replace(part, dest)
            say(f"  fetched   {rel}  ({os.path.getsize(dest):,} bytes, sha256 verified)")
        except FetchError as exc:
            say(f"  FAILED    {rel}: {exc}")
            say(f"            {e['url']}")
            failed += 1
            continue
        finally:
            if os.path.exists(part):
                os.unlink(part)
        _maybe_unpack(e, dest, root, force, say)

    say("")
    say(f"  {len(entries) - failed} of {len(entries)} sources present and verified")
    return 1 if failed else 0


def _maybe_unpack(e: Dict[str, Any], dest: str, root: str, force: bool, say: Callable[[str], None]) -> None:
    if not e.get("unpack"):
        return
    into = os.path.join(root, e["unpack"])
    if os.path.isdir(into) and os.listdir(into) and not force:
        return
    if force and os.path.isdir(into):
        shutil.rmtree(into)
    n = _unpack(dest, into)
    say(f"  unpacked  {os.path.relpath(into, root)}  ({n} files)")
