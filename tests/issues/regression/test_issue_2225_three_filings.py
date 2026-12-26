"""A share-only unit line is another table's when a table and a nearer unit line come after it.

A line stating both an amount and a share unit still scales shares, and so does a share-only line
directly above the statement's own unit line, since the two are one caption.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2225

Captions come from Old National (0001628280-26-066598, basic shares 379,250), Array
(0000821130-26-000051, 86,489) and 0001157523-12-005335 (32,921), all thousands. The Gaiam
case (0001193125-12-451905) puts "(unaudited, shares in millions)" above the statement's
own "(In thousands, except per share data)".
"""
from types import SimpleNamespace

import pytest

from edgar.documents.types import NodeType
from edgar.earnings import Scale, _declared_share_scale, _preceding_text

TABLE = object()  # stands for an earlier table among the lines


def _node(content="", children=(), parent=None, type=None):
    n = SimpleNamespace(content=content, children=list(children), parent=parent, type=type)
    for c in n.children:
        c.parent = n
    return n


def _table_after(*lines):
    """lines are in document order, TABLE for an earlier table; the table follows the last one."""
    table = _node(type=NodeType.TABLE)
    _node(children=[*(_node(type=NodeType.TABLE) if t is TABLE else _node(t) for t in lines), table])
    return table


@pytest.mark.parametrize("caption", [
    "($ and shares in thousands, except per share data)",
    "(Dollars and shares in thousands, except per share amounts)",
    "(dollars and shares in thousands, except per share amounts)",
])
def test_amount_and_share_unit_line_is_kept(caption):
    table = _table_after(caption, TABLE, "(in thousands)")
    assert _declared_share_scale(table, []) == Scale.THOUSANDS


def test_share_only_line_above_an_earlier_table_is_skipped():
    table = _table_after("(unaudited, shares in millions)", TABLE, "(In thousands, except per share data)")
    assert _declared_share_scale(table, []) is None
    assert "(unaudited, shares in millions)" not in _preceding_text(table)


def test_share_only_line_directly_above_own_unit_line_is_kept():
    """No table between them: the two lines are one caption."""
    table = _table_after(TABLE, "(Shares in thousands)", "(In millions, except per share data)")
    assert _declared_share_scale(table, []) == Scale.THOUSANDS


def test_share_only_line_is_kept_when_no_nearer_line_states_a_unit():
    table = _table_after("(Shares in thousands)", TABLE, "Consolidated Statements of Operations")
    assert _declared_share_scale(table, []) == Scale.THOUSANDS
