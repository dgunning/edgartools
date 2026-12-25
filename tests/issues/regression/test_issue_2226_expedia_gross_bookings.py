"""Expedia gross bookings table in IAC's exhibit 99.1 keeps dollars in thousands.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

Source: IAC/InterActiveCorp, Exhibit 99.1 (Expedia supplemental information), accession
0001104659-05-032034. The unit line above the table reads "($ in thousands, shares in
millions, rounding differences may exist)", and the Domestic gross bookings row reads
8,428,719 (dollars in thousands). The share unit in that line must not rescale the dollars.
The fixture is the real markup with only style attributes and empty paragraphs removed.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "html" / "2226" / "iac-ex99-1-gross-bookings.html"


def _gross_bookings_table():
    html = FIXTURE.read_text(encoding="utf-8", errors="replace")
    attachment = SimpleNamespace(content=html, document="ex991.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    release = EarningsRelease(attachment)
    for table in release.tables:
        if table.dataframe is not None and "Domestic" in [str(i) for i in table.dataframe.index]:
            return table
    raise AssertionError("Gross bookings table not found")


def test_expedia_gross_bookings_scale_is_thousands():
    assert _gross_bookings_table().scale == Scale.THOUSANDS


def test_expedia_gross_bookings_domestic_value_is_8428719():
    df = _gross_bookings_table().dataframe
    assert df.loc["Domestic"].iloc[0] == 8428719.0
