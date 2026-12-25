"""Prose amounts do not set a table's scale; share units do not scale dollars.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

The #2226 change read bare words ('billion', 'million') when it looked for a unit. On real
8-K exhibits that set BILLIONS on a share-buyback notice ("US$1 billion" in the program
sentence) and MILLIONS on a note table ("$10.7 million" in prose). Only unit phrases count.
"""
from edgar.earnings import Scale, _amount_scale


def test_bare_amount_words_in_prose_do_not_set_a_scale():
    assert _amount_scale('the program authorizes up to US$1 billion of repurchases') == Scale.UNITS
    assert _amount_scale('a charge of $10.7 million was recorded in the quarter') == Scale.UNITS
    assert _amount_scale('Date of this notification') == Scale.UNITS


def test_unit_phrases_still_set_a_scale():
    assert _amount_scale('(in millions, except per share data)') == Scale.MILLIONS
    assert _amount_scale('Revenues (thousands)') == Scale.THOUSANDS
    assert _amount_scale('Amounts in billions') == Scale.BILLIONS


def test_share_unit_does_not_scale_dollars():
    # Expedia's line: dollars in thousands, shares in millions -> dollars are thousands
    assert _amount_scale('($ in thousands, shares in millions)') == Scale.THOUSANDS
    # A text that names only a share unit keeps it (the "Dollars and shares in millions" case)
    assert _amount_scale('Dollars and shares in millions') == Scale.MILLIONS
