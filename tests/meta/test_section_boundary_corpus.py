"""Section-boundary corpus regressions (edgartools-llmp.5).

The safety net the phased section-extraction refactor leans on. Three guards over
the canonical fixture corpus (offline — local HTML under tests/fixtures/html,
measured through the live pipeline by ``parser_corpus/scoring.py``):

1. **Ground truth** — exact per-item text lengths for a diverse, hand-verified
   set of healthy filings. Asserts specific values, not existence (Verification
   Constitution #2), across industries (tech / beverage / software / social /
   industrial / rail) and both 10-K and 10-Q.
2. **Overlap** — detected sections must not overlap or duplicate each other: the
   sum of item text stays at/under the whole-document text (the GH #871 bleed
   class — a boundary overshoot pulling a neighbour's body in).
3. **Anomaly census** — the set of size-anomalous filings must not grow beyond a
   recorded baseline, so a change that regresses a currently-healthy filing
   (across any form / detection method) turns this red.

Deliberately NOT a full golden-drift gate: ``manifest.json`` is a stale h44r-era
snapshot and current ``main`` already diverges from it with *both* fixes (jpm/gs/
xom via the rv86 + Phase work) and pre-existing regressions (edgartools-gegs).
A full regenerate-and-golden gate is future work once those regressions land; the
curated ground-truth above is the reliable subset that is stable today.
"""
import sys

import pytest

from tests.paths import FIXTURES_DIR

sys.path.insert(0, str(FIXTURES_DIR / "parser_corpus"))
import scoring  # noqa: E402

# Offline but multi-minute (the census re-parses the whole corpus): run in the
# slow lane, not test-fast. Explicit so conftest auto-marking doesn't tag it fast.
pytestmark = pytest.mark.slow


# ---------------------------------------------------------------------------
# 1. Ground truth — exact per-item text lengths, hand-verified, diverse.
# ---------------------------------------------------------------------------
# Values captured from the live pipeline and sanity-checked by hand (e.g. Apple's
# 10-K is famously concise — Item 1 Business ~16k, MD&A ~15k; Meta's Item 1A Risk
# Factors is enormous at ~188k). These filings are byte-stable across the whole
# section refactor, so exact assertions are both safe and maximally sensitive.
# If an intended parser change moves one, update the number in the same commit.
# edgartools-wzgu re-pinned every table-bearing item: TOC sections now render
# tables cell by cell; every letter and digit of the old text is still present.
# Re-pinned for the page-furniture start (edgartools-llmp.12): Caterpillar Items 7
# and 8, Meta Items 1A, 7 and 8 and Union Pacific Item 8 each lost the leading
# "Table of Contents" backlink line (19 or 24 chars); nothing else moved.
# Re-pinned for the page-furniture end (llmp.12 step 6): Apple 10-K Items 7 and 8
# (15563, 61021) and 10-Q Item 1 (25844) each lost the trailing "Apple Inc. | ...
# Form 10-K | NN" footer line (34 or 37 chars); nothing else moved.
GROUND_TRUTH = {
    ("aapl", "10-K"): {"1": 15767, "1A": 68887, "7": 15529, "8": 60987},
    # KO 10-K Items 7 and 8, Meta Item 8, Union Pacific Item 7 and NVIDIA 10-Q Item 2 grew
    # for GH #2140: figure columns that ran together ("5 % 1%") keep their gap; whitespace only.
    ("ko",   "10-K"): {"1": 54971, "1A": 90883, "7": 115105, "8": 237869},
    ("msft", "10-K"): {"1": 48674, "1A": 68824, "7": 48069, "8": 102166},
    ("meta", "10-K"): {"1": 40273, "1A": 188447, "7": 61483, "8": 125826},
    # Item 7 was 104421 before #1904 aligned the header over the "$" column; the +4 is
    # "$  11,437" from a latent currency-merge bug (bead edgartools-k7mi8.4). Restore when fixed.
    ("cat",  "10-K"): {"1": 39269, "1A": 53487, "7": 104425, "8": 185337},
    ("unp",  "10-K"): {"1": 27521, "1A": 32791, "7": 57280, "8": 97003},
    ("aapl", "10-Q"): {"1": 25807, "2": 20053},
    ("nvda", "10-Q"): {"1": 53892, "2": 32996},
    # KO 10-Q Item 1 103,213 -> 103,212 for GH #1485, as in test_xhmd_size_bands_by_part.
    # KO 10-Q Item 2 77,610 -> 77,648 for GH #2140: its date headers print as four aligned
    # columns instead of a scrambled "2024 June 27," row; the only content change is word order.
    ("ko",   "10-Q"): {"1": 103212, "2": 77648},
}

# Filings whose detected sections size-anomalously today (oversize >300k, or an
# undersized substantial item). A mix of genuine boundary bugs and benign
# incorporation-by-reference (e.g. nvda/orcl Item 8 incorporated -> small). This
# is the *baseline*: the guard asserts the live set is a SUBSET of it, so new
# breakage fails while a fix that drops a filing from the set still passes.
# cvx 10-K was here until edgartools-gegs fixed its incorporation-by-reference
# recovery (Item 7/8 now recovered, Item 14 clamped); removed so a cvx regression
# re-trips this guard.
#
# ('c', '10-K') joined the set at ab3a1725 (#951) and is NOT a boundary bug —
# measured before recording it. That commit taught the parser to read
# Citigroup's FORM 10-K CROSS-REFERENCE INDEX, which maps items to printed page
# ranges instead of labelling them in the body, so items became extractable for
# the first time. They are legitimately enormous and legitimately overlapping:
# Item 8 is pages 142-313 of a 16.7MB filing and opens on "CONSOLIDATED BALANCE
# SHEET", Item 7 opens on "MANAGEMENT'S DISCUSSION AND ANALYSIS", and Items 7
# and 7A both cite pages 70-129 because Citi's market-risk disclosure lives
# inside MD&A. The slices land where they should; the >300k marker is a
# heuristic tuned for filings that label their items in the body, and a
# cross-reference index is a different shape. See the bead for the sharper fix
# (exempt detection_method='index' from the size markers), which would let this
# entry come back out.
ANOMALY_BASELINE = {
    ("915358", "10-K"), ("bac", "10-K"), ("c", "10-K"),
    ("gbdc", "10-K"), ("gbdc", "10-Q"), ("gs", "10-K"), ("gs", "10-Q"),
    ("ibm", "10-K"), ("jpm", "10-K"), ("jpm", "10-Q"), ("ms", "10-K"),
    ("nflx", "10-K"), ("nvda", "10-K"), ("orcl", "10-K"), ("xom", "10-Q"),
    # Items 1A/1C/7/8 are one-paragraph pointers to the Annual Report, which is
    # correct. Their pattern sections are named 'risk_factors', 'mda', ... and
    # were invisible to the harness until it keyed on section.item (llmp.11.2).
    ("wfc", "10-K"),
}

OVERLAP_MAX = 1.10  # healthy filings cap at ~0.95; >1.0 means sections overlap.


def _fixture_rel(ticker: str, form: str) -> str:
    for e in scoring.load_manifest()["filings"]:
        if e["ticker"] == ticker and e["form"] == form:
            return e["fixture"]
    raise KeyError(f"{ticker} {form} not in corpus manifest")


@pytest.mark.parametrize("key", list(GROUND_TRUTH), ids=lambda k: f"{k[0]}-{k[1]}")
def test_ground_truth_item_lengths(key):
    """Exact per-item text lengths for hand-verified healthy filings."""
    ticker, form = key
    measured = scoring.measure_fixture(_fixture_rel(ticker, form), form)
    items = measured["items"]
    for item_key, expected in GROUND_TRUTH[key].items():
        assert item_key in items, f"{ticker} {form}: Item {item_key} not detected"
        actual = items[item_key]["text_len"]
        assert actual == expected, (
            f"{ticker} {form} Item {item_key}: expected {expected} chars, got {actual}. "
            f"If this is an intended parser change, update GROUND_TRUTH."
        )


@pytest.mark.parametrize("key", list(GROUND_TRUTH), ids=lambda k: f"{k[0]}-{k[1]}")
def test_no_section_overlap(key):
    """Sections must not overlap/duplicate (GH #871 bleed class)."""
    ticker, form = key
    measured = scoring.measure_fixture(_fixture_rel(ticker, form), form)
    ratio = scoring.overlap_ratio(measured)
    assert ratio <= OVERLAP_MAX, (
        f"{ticker} {form}: section text sums to {ratio:.2f}x the document — "
        f"sections overlap (a boundary overshoot pulled a neighbour's body in)."
    )


def test_anomaly_census_has_not_grown():
    """No currently-healthy filing has regressed into a size anomaly.

    Re-measures the whole corpus and asserts the size-anomalous set is a subset of
    ANOMALY_BASELINE — a new entrant means a fresh boundary regression.
    """
    live = set()
    for e in scoring.load_manifest()["filings"]:
        if "parse_error" in e:
            continue
        measured = scoring.measure_fixture(e["fixture"], e["form"])
        if scoring.auto_markers(measured, e["form"]):
            live.add((e["ticker"], e["form"]))
    new = live - ANOMALY_BASELINE
    assert not new, f"new size-anomalous filings (boundary regression): {sorted(new)}"
