"""Shared pytest configuration.

Tests marked `library` download published policy bundles from the Guardian
Methodology Library. They are skipped unless DGZ_TEST_LIBRARY=1, so the default
run needs no network.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def pytest_collection_modifyitems(config, items):
    if os.environ.get("DGZ_TEST_LIBRARY") == "1":
        return
    skip = pytest.mark.skip(reason="fetches public bundles; set DGZ_TEST_LIBRARY=1 to run")
    for item in items:
        if "library" in item.keywords:
            item.add_marker(skip)
