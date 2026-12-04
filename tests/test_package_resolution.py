"""Cases for `dgz.cli._resolve`: locating a package directory.

A package is named by path, or by name under a packages root (--packages, then
DGZ_PACKAGES, then ./packages). The trap this guards against: a command given a
name that did not exist created an empty package, read nothing out of it, and
reported every block as "added". That reads like drift, and without `--check`
sync then wrote the candidate into the phantom tree and exited 0. So a missing
package is an error that names where dgz looked, and nothing is created except
by `dgz init`.

Run: python3 -m pytest tests/ -q
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dgz.cli import _resolve  # noqa: E402


class Args:
    def __init__(self, package, packages=None):
        self.package = package
        self.packages = packages


@pytest.fixture(autouse=True)
def no_env_root(monkeypatch, tmp_path):
    # Keep the caller's environment and any .dgz.env out of these cases.
    monkeypatch.delenv("DGZ_PACKAGES", raising=False)
    monkeypatch.setenv("DGZ_ENV_FILE", str(tmp_path / "absent.env"))


def test_an_existing_directory_is_used_as_given(tmp_path):
    pkg = tmp_path / "anywhere" / "mecd"
    pkg.mkdir(parents=True)
    assert _resolve(Args(str(pkg))) == str(pkg)


def test_a_name_resolves_under_packages_in_the_cwd(tmp_path, monkeypatch):
    (tmp_path / "packages" / "demo").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    got = _resolve(Args("demo"))
    assert os.path.realpath(got) == os.path.realpath(tmp_path / "packages" / "demo")


def test_dgz_packages_sets_the_root(tmp_path, monkeypatch):
    root = tmp_path / "elsewhere"
    (root / "demo").mkdir(parents=True)
    monkeypatch.setenv("DGZ_PACKAGES", str(root))
    monkeypatch.chdir(tmp_path)
    assert os.path.realpath(_resolve(Args("demo"))) == os.path.realpath(root / "demo")


def test_an_explicit_packages_flag_beats_the_environment(tmp_path, monkeypatch):
    env_root, flag_root = tmp_path / "env", tmp_path / "flag"
    (env_root / "demo").mkdir(parents=True)
    (flag_root / "demo").mkdir(parents=True)
    monkeypatch.setenv("DGZ_PACKAGES", str(env_root))
    got = _resolve(Args("demo", packages=str(flag_root)))
    assert os.path.realpath(got) == os.path.realpath(flag_root / "demo")


def test_a_missing_package_fails_naming_where_it_looked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        _resolve(Args("no-such-package"))
    msg = str(exc.value)
    assert "no-such-package" in msg
    assert os.path.join("packages", "no-such-package") in msg


def test_an_explicit_root_that_lacks_the_package_does_not_fall_back(tmp_path, monkeypatch):
    (tmp_path / "packages" / "demo").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        _resolve(Args("demo", packages=str(tmp_path / "empty-root")))


def test_resolve_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = sorted(os.listdir(tmp_path))
    with pytest.raises(SystemExit):
        _resolve(Args("ghost"))
    with pytest.raises(SystemExit):
        _resolve(Args("./ghost-path"))
    assert sorted(os.listdir(tmp_path)) == before


def test_init_may_name_a_package_that_does_not_exist_yet(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    got = _resolve(Args("fresh"), must_exist=False)
    assert os.path.realpath(got) == os.path.realpath(tmp_path / "packages" / "fresh")
    assert not os.path.exists(got)
    got = _resolve(Args("./work/fresh"), must_exist=False)
    assert os.path.realpath(got) == os.path.realpath(tmp_path / "work" / "fresh")
