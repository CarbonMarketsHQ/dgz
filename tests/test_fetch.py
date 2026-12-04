"""`dgz fetch`: pinned downloads, verified by SHA-256, with no network.

The sources point at file:// URLs, which urllib reads like any other.
"""

from __future__ import annotations

import hashlib
import io
import os
import zipfile

import pytest

from dgz import fetch


def _write_sources(root, entries):
    import yaml

    (root / "sources.yaml").write_text(yaml.safe_dump({"sources": entries}), encoding="utf-8")


def _published(tmp_path, name, data: bytes):
    pub = tmp_path / "publisher"
    pub.mkdir(exist_ok=True)
    f = pub / name
    f.write_bytes(data)
    return f.as_uri(), hashlib.sha256(data).hexdigest()


def test_fetch_downloads_verifies_and_then_leaves_alone(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    url, sha = _published(tmp_path, "m.pdf", b"%PDF-1.7 synthetic")
    _write_sources(pkg, [{"dest": "source/m.pdf", "url": url, "sha256": sha}])
    lines = []
    assert fetch.fetch(str(pkg), say=lines.append) == 0
    assert (pkg / "source" / "m.pdf").read_bytes() == b"%PDF-1.7 synthetic"
    assert any("fetched" in line for line in lines)
    lines.clear()
    assert fetch.fetch(str(pkg), say=lines.append) == 0
    assert any("present" in line for line in lines)


def test_a_hash_mismatch_fails_and_writes_nothing(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    url, _ = _published(tmp_path, "m.pdf", b"changed by the publisher")
    _write_sources(pkg, [{"dest": "source/m.pdf", "url": url, "sha256": "0" * 64}])
    assert fetch.fetch(str(pkg), say=lambda _l: None) == 1
    assert not (pkg / "source" / "m.pdf").exists()
    assert [p for p in os.listdir(pkg / "source") if p.startswith(".dgz-fetch-")] == []


def test_a_changed_file_on_disk_is_reported_not_overwritten(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "source").mkdir(parents=True)
    url, sha = _published(tmp_path, "m.pdf", b"original")
    (pkg / "source" / "m.pdf").write_bytes(b"edited locally")
    _write_sources(pkg, [{"dest": "source/m.pdf", "url": url, "sha256": sha}])
    lines = []
    assert fetch.fetch(str(pkg), say=lines.append) == 1
    assert any("MISMATCH" in line for line in lines)
    assert (pkg / "source" / "m.pdf").read_bytes() == b"edited locally"
    assert fetch.fetch(str(pkg), force=True, say=lambda _l: None) == 0
    assert (pkg / "source" / "m.pdf").read_bytes() == b"original"


def test_unpack_extracts_a_policy_archive(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("policy.json", "{}")
        z.writestr("schemas/a.json", "{}")
    url, sha = _published(tmp_path, "p.policy", buf.getvalue())
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    _write_sources(pkg, [{"dest": "bundle/p.policy", "url": url, "sha256": sha, "unpack": "bundle/p"}])
    assert fetch.fetch(str(pkg), say=lambda _l: None) == 0
    assert (pkg / "bundle" / "p" / "schemas" / "a.json").exists()


def test_an_archive_entry_outside_the_target_is_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../escape.txt", "x")
    archive = tmp_path / "bad.zip"
    archive.write_bytes(buf.getvalue())
    with pytest.raises(fetch.FetchError):
        fetch._unpack(str(archive), str(tmp_path / "into"))
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("entry", [
    {"dest": "x", "url": "file:///x"},
    {"dest": "x", "url": "file:///x", "sha256": "abc"},
    {"dest": "../outside", "url": "file:///x", "sha256": "0" * 64},
    {"dest": "/abs/path", "url": "file:///x", "sha256": "0" * 64},
])
def test_malformed_sources_are_rejected(tmp_path, entry):
    _write_sources(tmp_path, [entry])
    with pytest.raises(fetch.FetchError):
        fetch.load_sources(str(tmp_path))


def test_lfs_pointers_are_recognised_and_redirected(tmp_path):
    p = tmp_path / "pointer"
    p.write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 1\n")
    assert fetch._is_lfs_pointer(str(p))
    url = "https://raw.githubusercontent.com/owner/repo/0123abc/Some%20Dir/file.policy"
    assert fetch._lfs_media_url(url) == "https://media.githubusercontent.com/media/owner/repo/0123abc/Some%20Dir/file.policy"
    assert fetch._lfs_media_url("https://example.org/file.pdf") is None


def test_the_shipped_sources_files_are_well_formed():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("examples/mecd-v2.0", "examples/library"):
        entries = fetch.load_sources(os.path.join(here, rel))
        assert entries, rel
        for e in entries:
            assert e["url"].startswith("https://"), e
