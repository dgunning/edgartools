r"""Regression test for GitHub Issue #2224.

``filing.obj()["Item 1"]`` never returned on Western Digital's FY2020 10-K
(accession 0000106040-20-000049). The stack sat in ``is_furniture`` at
``_CRUMB_LINE_RE.match(text)`` in ``edgar/documents/extractors/toc_section_extractor.py``.

``_CRUMB_LINE_RE`` repeats ``_CRUMB_RE`` followed by optional separators::

    ^(?:(?:(?:financial\s+)?table\s+of\s+contents|...|\d{1,4})[\s.|•·]*)+$

The digit alternative ``\d{1,4}`` can split one run of digits in many ways, and
the separators between repetitions are optional, so a run of N digits has
exponentially many readings. When the line ends in something that is not
furniture, every reading fails and the engine tries them all. The filing has a
table that reaches the pattern as one line::

    2021106 2022104 2023104 2024179 2025238 2026298 Total$1,029

That line did not finish in 60 seconds in the report, and ``re`` holds the GIL,
so every other thread in the process stopped too.

Fix: in ``_CRUMB_LINE_RE`` only, the digit alternative is ``\d+(?!\d)``, which
reads a whole run of digits at once. The group already repeats, so the lines it
accepts are unchanged.

The timing checks run the match in a child process, because a match that
backtracks exponentially cannot be interrupted from inside the interpreter.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2224
"""

import subprocess
import sys
from pathlib import Path

import pytest

from edgar.documents.extractors.toc_section_extractor import SECSectionExtractor
from tests.paths import FIXTURES_DIR

pytestmark = pytest.mark.regression

# The line from the report, and digit runs that fail the match the same way.
ISSUE_LINE = "2021106 2022104 2023104 2024179 2025238 2026298 Total$1,029"
SLOW_LINES = [
    ISSUE_LINE,
    "1" * 40 + "x",
    "12 " * 39 + "x",
    "table of contents " + "1" * 30 + "x",
]

# Well above the fixed pattern's time (microseconds) and well below the old
# pattern's (the 40-digit line alone does not finish in any practical time).
BUDGET_SECONDS = 5.0

_CHILD = (
    "import sys\n"
    "from edgar.documents.extractors.toc_section_extractor import SECSectionExtractor as S\n"
    "print(bool(S._CRUMB_LINE_RE.match(sys.stdin.read())))\n"
)


def _match_in_child(line: str) -> bool:
    try:
        out = subprocess.run(
            [sys.executable, "-c", _CHILD],
            input=line,
            capture_output=True,
            text=True,
            timeout=BUDGET_SECONDS,
            cwd=Path(__file__).parents[3],
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"_CRUMB_LINE_RE did not finish within {BUDGET_SECONDS}s on {line!r}")
    assert out.returncode == 0, out.stderr
    return out.stdout.strip() == "True"


@pytest.mark.parametrize("line", SLOW_LINES)
def test_long_digit_runs_are_rejected_quickly(line):
    assert _match_in_child(line) is False


@pytest.mark.parametrize(
    "line",
    [
        "12",
        "12345",
        "123456789012345",
        "Table of Contents 12",
        "12 | 34",
        "TABLE OF CONTENTS",
        "Financial Table of Contents",
        "Back to Top",
        "Index to Consolidated Financial Statements",
        "1. 2. 3.",
    ],
)
def test_furniture_lines_still_match(line):
    assert SECSectionExtractor._CRUMB_LINE_RE.match(line).group(0) == line


@pytest.mark.parametrize(
    "line",
    [
        "Total$1,029",
        "Item 1. Business",
        "12345x",
        "",
        "   ",
        ". . .",
    ],
)
def test_other_lines_still_do_not_match(line):
    assert SECSectionExtractor._CRUMB_LINE_RE.match(line) is None


def test_digit_alternative_of_crumb_re_is_unchanged():
    # Only the repeated line pattern changes; _CRUMB_RE keeps its 1 to 4 digit bound.
    assert SECSectionExtractor._CRUMB_RE.fullmatch("1234") is not None
    assert SECSectionExtractor._CRUMB_RE.fullmatch("12345") is None


def test_apple_10k_contents_backlink_is_furniture():
    """Apple's FY2024 10-K (filed 2024-11-01) prints 'TABLE OF CONTENTS' once as a page backlink."""
    from lxml import html as lxml_html

    doc = lxml_html.fromstring((FIXTURES_DIR / "html" / "aapl" / "10k" / "aapl-10-k-2024-11-01.html").read_bytes())
    lines = [" ".join(t.split()) for t in doc.itertext()]
    assert lines.count("TABLE OF CONTENTS") == 1
    assert SECSectionExtractor._CRUMB_LINE_RE.match("TABLE OF CONTENTS") is not None
