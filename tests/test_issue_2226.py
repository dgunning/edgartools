"""Issue #2226: a caption that declares dollars and shares in different units.

"$ in thousands, shares in millions" means the dollar amounts are in thousands. The
share unit is not applied to dollar rows.
"""
import pytest

from edgar.earnings import Scale


@pytest.mark.parametrize("caption, expected", [
    ("$ in thousands, shares in millions", Scale.THOUSANDS),
    ("Dollars in thousands, shares in millions", Scale.THOUSANDS),
    ("$ in millions, shares in thousands", Scale.MILLIONS),
    ("(in millions)", Scale.MILLIONS),
    ("(in thousands, except per share data)", Scale.THOUSANDS),
    ("shares in millions", Scale.MILLIONS),
])
def test_dollar_declaration_wins_over_share_unit(caption, expected):
    assert Scale.detect(caption) == expected
