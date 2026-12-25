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



def _table_after(preceding_text_nodes):
    """A table whose parent holds the given text nodes right before it, as a parsed page would."""
    from types import SimpleNamespace as Node
    table = Node(caption=None, headers=[], footer=[], rows=[], children=[], parent=None)
    parent = Node(children=[Node(content=t, children=[], parent=None) for t in preceding_text_nodes] + [table],
                  parent=None)
    for child in parent.children:
        child.parent = parent
    return table


def test_unit_declared_about_2000_characters_above_the_table_sets_the_scale():
    # Four nodes above the table: the unit line sits outside the 3-sibling window, about 2,100
    # characters back, inside the 3,000-character reading limit (foreign-issuer footnote case).
    import pandas as pd

    from edgar.earnings import _detect_table_scale
    table = _table_after(['(in millions)', 'Notes to the statements. ' * 40,
                          'Notes to the statements. ' * 40, 'Notes to the statements.'])
    df = pd.DataFrame({'2025': [1234.0]}, index=['Revenues'])
    assert _detect_table_scale(table, df, Scale.UNITS) == Scale.MILLIONS


def test_unit_declared_beyond_the_reading_limit_is_not_used():
    # Same shape, but the unit line is about 4,500 characters back: past the reading limit.
    import pandas as pd

    from edgar.earnings import _detect_table_scale
    table = _table_after(['(in millions)', 'Notes to the statements. ' * 60,
                          'Notes to the statements. ' * 60, 'Notes to the statements.'])
    df = pd.DataFrame({'2025': [1234.0]}, index=['Revenues'])
    assert _detect_table_scale(table, df, Scale.UNITS) == Scale.UNITS
