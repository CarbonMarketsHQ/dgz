"""The Guardian stage needs gdn; every other stage runs without it."""

from __future__ import annotations

import json
import sys

import pytest

from dgz import cli, guardian


@pytest.fixture
def no_gdn(monkeypatch):
    # A None entry in sys.modules makes `import gdn...` raise ImportError.
    for name in ("gdn", "gdn.client", "gdn.config", "gdn.errors"):
        monkeypatch.setitem(sys.modules, name, None)


def test_missing_gdn_raises_a_message_naming_the_extra(no_gdn):
    with pytest.raises(guardian.GdnMissing) as exc:
        guardian._gdn()
    assert "dgz[all]" in str(exc.value)
    assert "dgz setup" in str(exc.value) and "dgz doctor" in str(exc.value)
    assert "--skip guardian" in str(exc.value)


def test_guardian_stage_fails_cleanly_without_gdn(no_gdn, tmp_path, capsys):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    assert cli.main(["guardian", str(pkg)]) == 1
    out = capsys.readouterr().out
    assert "dgz[all]" in out
    report = json.loads((pkg / "reports" / "guardian.json").read_text(encoding="utf-8"))
    assert "dgz[all]" in report["error"]


def test_other_stages_do_not_import_gdn(no_gdn, tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "fixtures").mkdir(parents=True)
    # calc with no engine is a failed gate, not an import error
    assert cli.main(["calc", str(pkg)]) == 1
    assert cli.main(["rules"]) == 0
