"""Form 3/4/5 constructors must not unpack an already constructed form.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2310
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from edgar import Filing, Form3, Form4, Form5
from edgar.ownership import Ownership


@pytest.fixture(autouse=True)
def offline_owner():
    # Only the name formatting lookup needs the network.
    with patch("edgar.ownership.owners.Entity") as entity:
        entity.return_value.data.is_company = False
        yield


def test_form4_from_xml_preserves_aar_sale():
    xml = Filing.from_sgml("data/sgml/0001127602-25-001055.txt").xml()
    form = Form4.from_xml(xml)
    assert isinstance(form, Form4)
    trades = form.to_dataframe()
    assert list(trades.Code) == ["S"]
    assert list(trades.Shares) == [1500]


@pytest.mark.parametrize("cls, path, number", [
    (Form3, "data/form3.snow.nonderiv.xml", "3"),
    (Form5, "data/ownership/form5.snow.xml", "5"),
])
def test_snowflake_forms_from_xml(cls, path, number):
    form = cls.from_xml(Path(path).read_text())
    assert isinstance(form, cls)
    assert form.form == number
    assert form.issuer.ticker == "SNOW"


def test_base_constructor_still_reads_fields_and_rejects_invalid_xml():
    xml = Path("data/form4.snow.xml").read_text()
    assert Ownership.from_xml(xml).form == "4"
    with pytest.raises(ValueError, match="ownershipDocument"):
        Form4.from_xml("<other/>")
