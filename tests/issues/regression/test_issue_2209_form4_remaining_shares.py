"""Regression test: `remaining_shares` on a Form 4 stopped at the last sale.

``remaining_shares`` read the balance on the last open-market (P/S) line, so a gift
or a tax withholding after the sale was ignored. ``to_context()`` then printed
"HOLDINGS AFTER: N/A shares", because the balance was a numpy integer, which
``safe_numeric`` did not count as a number.

Filings, read from copies already in this repository:

- Apple, accession 0001140361-26-038674, Timothy D. Cook: the last sale leaves 3,264,168
  shares, then a gift of 26,325 leaves 3,237,843. Replays the cassette of issue 1716.
- Snowflake, Michael Scarpelli, 2022-12-13 (data/form4.snow.xml): 101,097 shares held
  directly after the last sale, and eight trust holdings on lines of their own.

The GLOBALFOUNDRIES excerpt is the reduced fixture of test_issue_xvxp_footnoted_shares.py,
not a full filing: a sale that leaves 18,995 shares, then a gift of 150 that leaves 18,845.

GitHub PR: https://github.com/dgunning/edgartools/pull/2209
"""
from pathlib import Path

import numpy as np
import pytest

import edgar.ownership.owners as owners_module
from edgar import Filing
from edgar.ownership import Ownership
from edgar.ownership.core import safe_numeric
from tests.issues.regression.test_issue_xvxp_footnoted_shares import GFS_SHAPE_FORM4

SNOW_FORM4 = Path("data/form4.snow.xml")
SNOW_FORM5 = Path("data/ownership/form5.snow.xml")
HEAD, TAIL = GFS_SHAPE_FORM4.split("<nonDerivativeTable>")[0], "</ownershipDocument>"


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Only the reporting-owner lookup would fetch; keep the parse offline."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


@pytest.fixture
def vcr_cassette_name():
    return "test_issue_1716_large_net_sale_is_printed"


def _line(code, shares, balance, *, date="2026-06-15", side="D", title="Common Stock", title_note="",
          held="D", nature="", nature_note=""):
    def note(ref):
        return f'<footnoteId id="{ref}"/>' if ref else ""

    after = f"<sharesOwnedFollowingTransaction><value>{balance}</value></sharesOwnedFollowingTransaction>"
    if balance is None:
        after = "<valueOwnedFollowingTransaction><value>5000</value></valueOwnedFollowingTransaction>"
    return f"""<nonDerivativeTransaction>
      <securityTitle><value>{title}</value>{note(title_note)}</securityTitle>
      <transactionDate><value>{date}</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType>
        <transactionCode>{code}</transactionCode><equitySwapInvolved>0</equitySwapInvolved></transactionCoding>
      <transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
        <transactionPricePerShare><value>10</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>{side}</value></transactionAcquiredDisposedCode></transactionAmounts>
      <postTransactionAmounts>{after}</postTransactionAmounts>
      <ownershipNature><directOrIndirectOwnership><value>{held}</value></directOrIndirectOwnership>
        <natureOfOwnership><value>{nature}</value>{note(nature_note)}</natureOfOwnership></ownershipNature>
    </nonDerivativeTransaction>"""


def _summary(*lines):
    xml = f"{HEAD}<nonDerivativeTable>{''.join(lines)}</nonDerivativeTable>{TAIL}"
    return Ownership.from_xml(xml).get_ownership_summary()


def _holdings_after(form):
    return form.to_context().split("HOLDINGS AFTER:\n")[1].splitlines()[0].strip()


@pytest.mark.vcr
def test_cook_form4_counts_the_gift_after_the_sales():
    form4 = Filing(form="4", filing_date="2026-10-05", company="Apple Inc.", cik=320193,
                   accession_no="0001140361-26-038674").obj()
    summary = form4.get_ownership_summary()

    assert summary.remaining_shares == 3_237_843  # not 3,264,168, the balance before the gift
    assert summary.other_holdings == 0
    assert _holdings_after(form4) == "3,237,843 shares, Direct"


def test_gift_after_the_sale_is_in_the_balance():
    form4 = Ownership.from_xml(GFS_SHAPE_FORM4)
    summary = form4.get_ownership_summary()

    assert summary.remaining_shares == 18845  # not 18,995, the balance before the gift
    assert summary.to_dataframe(detailed=False)["Remaining Shares"].tolist() == [18845]
    assert summary.to_dataframe()["Remaining Shares"].tolist() == [18845, 18845]
    assert _holdings_after(form4) == "18,845 shares, Direct"
    assert "REMAINING POSITION: 18,845 shares, Direct" in repr(form4)


def test_snowflake_form4_prints_its_balance_and_counts_the_trusts():
    form4 = Ownership.from_xml(SNOW_FORM4.read_text())
    summary = form4.get_ownership_summary()

    assert summary.remaining_shares == 101097
    assert type(summary.remaining_shares) is int
    assert summary.other_holdings == 8
    assert _holdings_after(form4) == "101,097 shares, Direct; 8 other holdings not included"


def test_snowflake_form5_gift_only():
    # John McMahon's Form 5: a gift that leaves 54,666, and two trust holdings.
    summary = Ownership.from_xml(SNOW_FORM5.read_text()).get_ownership_summary()
    assert (summary.remaining_shares, summary.other_holdings) == (54666, 2)


def test_tax_withholding_after_a_sale():
    summary = _summary(_line("S", 100, 900), _line("F", 40, 860))
    assert summary.remaining_shares == 860


def test_a_later_line_for_another_holding_is_not_the_balance():
    summary = _summary(_line("S", 100, 900), _line("G", 5, 70, held="I", nature="By Trust"))
    assert (summary.remaining_shares, summary.remaining_ownership, summary.other_holdings) == (900, "Direct", 1)


def test_an_indirect_line_with_no_nature_is_still_another_holding():
    summary = _summary(_line("S", 100, 900), _line("G", 5, 70, held="I"))
    assert (summary.remaining_shares, summary.other_holdings) == (900, 1)


def test_a_later_line_for_another_class_is_not_the_balance():
    summary = _summary(_line("S", 100, 900, title="Class A Common Stock"),
                       _line("G", 5, 70, title="Class B Common Stock"))
    assert (summary.remaining_shares, summary.other_holdings) == (900, 1)


def test_two_trusts_told_apart_only_by_footnote():
    summary = _summary(_line("S", 100, 900, held="I", nature="By Trust", nature_note="F1"),
                       _line("G", 5, 70, held="I", nature="By Trust", nature_note="F2"))
    assert (summary.remaining_shares, summary.remaining_ownership) == (900, "Indirect (By Trust)")
    assert summary.other_holdings == 1
    assert summary.remaining_description == "900 shares, Indirect (By Trust); 1 other holding not included"


def test_a_footnote_on_one_title_does_not_split_a_holding():
    summary = _summary(_line("S", 100, 900, title_note="F1"), _line("G", 40, 860))
    assert summary.remaining_shares == 860
    assert summary.other_holdings == 0


def test_newest_transaction_listed_first():
    # 1,000 - 40 withheld on the 12th = 960, - 100 sold on the 15th = 860
    summary = _summary(_line("S", 100, 860, date="2026-06-15"), _line("F", 40, 960, date="2026-06-12"))
    assert summary.remaining_shares == 860


def test_no_share_balance_is_none_and_not_zero():
    # The line reports a dollar value owned instead of a share count.
    summary = _summary(_line("S", 100, None))
    assert summary.remaining_shares is None
    assert summary.remaining_description == "Not reported"


def test_a_balance_of_zero_is_reported():
    form = Ownership.from_xml(f"{HEAD}<nonDerivativeTable>{_line('S', 100, 0)}</nonDerivativeTable>{TAIL}")
    assert form.get_ownership_summary().remaining_shares == 0
    assert _holdings_after(form) == "0 shares, Direct"


@pytest.mark.parametrize("value, expected", [
    (np.int64(101097), 101097), (np.float64(196.356), 196.356), (np.float64("nan"), None),
])
def test_safe_numeric_reads_numpy_scalars(value, expected):
    assert safe_numeric(value) == expected
