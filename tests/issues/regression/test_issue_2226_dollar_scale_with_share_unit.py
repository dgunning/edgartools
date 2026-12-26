"""A share unit must not rescale dollar amounts.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

A release that says "$ in thousands, shares in millions" scaled the dollar
amounts as millions, because the declaration's first scale word was taken
for the amounts. The share unit belongs to the share rows only.
"""

import pytest

from edgar.earnings import Scale, _amount_scale, _declared_table_units

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("declaration, expected", [
    ("(Dollars in thousands; shares in millions", Scale.THOUSANDS),
    ("(In thousands of dollars, except shares in millions", Scale.THOUSANDS),
    ("$ in thousands, shares in millions", Scale.THOUSANDS),
    ("(in millions, shares in thousands)", Scale.MILLIONS),
    ("(in millions)", Scale.MILLIONS),
    # A text that names only a share unit keeps its own scale.
    ("shares in millions", Scale.MILLIONS),
])
def test_amount_scale_ignores_share_unit(declaration, expected):
    assert _amount_scale(declaration) == expected


def test_declared_table_units_keeps_dollar_scale_with_share_unit():
    declaration, currency, scale = _declared_table_units(["(Dollars in thousands; shares in millions"])
    assert scale == Scale.THOUSANDS
    assert currency == "USD"


@pytest.mark.parametrize("unit_line, expected", [
    # Header, title and footer rows that name dollars and shares together.
    ("Dollars and shares in millions", Scale.MILLIONS),
    ("(Dollars in thousands; shares in millions)", Scale.THOUSANDS),
    ("Net income in millions of dollars", Scale.MILLIONS),
])
def test_share_unit_fallback_for_unit_rows(unit_line, expected):
    assert _amount_scale(unit_line) == expected


def test_declared_table_units_accepts_dollar_lead_with_share_unit():
    declaration, currency, scale = _declared_table_units(["($ in thousands, shares in millions)"])
    assert scale == Scale.THOUSANDS
    assert currency == "USD"
