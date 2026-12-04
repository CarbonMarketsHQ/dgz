"""Cases for `dgz.extract._anchor`.

The anchor is the whole provenance guarantee: a registry entry is only checkable
because it carries a quote and a page, and both come from here. Two ways it can
be wrong, and they pull in opposite directions —

  too strict   a quote the model reflowed out of a markdown table fails to
               match, the record is dropped, and recall falls without any
               error being raised. This is what was happening: the fallback
               pass collapsed whitespace in the needle but searched the raw
               haystack, so it could only ever match text that was already
               single-spaced.

  too loose    a paraphrase matches something it did not come from, and the
               registry gains an entry whose citation points at the wrong page.
               Worse than the first, because it is invisible.

Run: python3 -m pytest tests/ -q   (or python3 tests/test_anchor.py)
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dgz.extract import _anchor, _collapsed  # noqa: E402

# Two pages, with the page markers dgz's parser emits.
DOC = (
    "{0}------------------------------------------------\n\n"
    "## 3.2 Applicability\n\n"
    "The project shall demonstrate that the technology is in continuous use.\n\n"
    "| Parameter | Description |\n"
    "| --- | --- |\n"
    "| NCV_i | Net calorific value of\n"
    "fuel i, in GJ per tonne, from the national inventory |\n\n"
    "{1}------------------------------------------------\n\n"
    "## 3.3 Baseline\n\n"
    "Baseline emissions shall be calculated using the weighted average\n"
    "emission factor of the fuels displaced.\n"
)
OFFSETS = [(0, 0), (DOC.index("{1}"), 1)]


def anchor(snippet: str, text: str = DOC):
    return _anchor(snippet, text, 0, text, "DOC", OFFSETS)


def check(name: str, got: bool, want: bool) -> bool:
    ok = got is want
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
    return ok


def main() -> int:
    results = []

    # --- matches that must succeed ------------------------------------------
    results.append(
        check("exact substring", bool(anchor("technology is in continuous use")), True)
    )
    results.append(
        check(
            "reflowed out of a table (same characters, different whitespace)",
            bool(anchor("NCV_i | Net calorific value of fuel i, in GJ per tonne")),
            True,
        )
    )
    results.append(
        check(
            "line wrap collapsed to a single space",
            bool(anchor("calculated using the weighted average emission factor")),
            True,
        )
    )
    results.append(
        check(
            "leading and trailing whitespace ignored",
            bool(anchor("\n   technology is in continuous use   \n")),
            True,
        )
    )

    # --- matches that must fail ---------------------------------------------
    results.append(
        check(
            "paraphrase does not anchor",
            bool(anchor("the equipment must be operated on an ongoing basis")),
            False,
        )
    )
    results.append(
        check(
            "text from another document does not anchor",
            bool(anchor("Leakage shall be assessed for displaced fuel collection")),
            False,
        )
    )
    results.append(check("empty snippet", bool(anchor("")), False))
    results.append(
        check(
            "short collapsed fragment is a coincidence, not evidence",
            # 'shall\ndemonstrate' does not appear verbatim; collapsed it is
            # under the 30-character floor, so the fallback must not fire.
            bool(anchor("shall  demonstrate")),
            False,
        )
    )

    # --- the page must be right, not merely present -------------------------
    first = anchor("technology is in continuous use")
    second = anchor("calculated using the weighted average emission factor")
    results.append(check("page 0 for a page 0 quote", first is not None and first.page == 0, True))
    results.append(
        check("page 1 for a page 1 quote (collapsed match)", second is not None and second.page == 1, True)
    )

    # --- the collapsed index maps back to the raw offset --------------------
    flat, index = _collapsed(DOC)
    j = flat.find("Net calorific")
    results.append(
        check("collapsed index maps back to raw", DOC[index[j] : index[j] + 13] == "Net calorific", True)
    )
    results.append(
        check("collapsed text has no runs of whitespace", "  " not in flat and "\n" not in flat, True)
    )

    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


def test_anchor_cases():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
