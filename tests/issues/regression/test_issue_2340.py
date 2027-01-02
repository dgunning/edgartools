"""On Windows, XBRL.from_directory() read the XBRL files as cp1252 instead of UTF-8.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2340

The six file parsers in edgar/xbrl/parsers called ``Path(file_path).read_text()`` with no
encoding, so on Windows Python decoded each file with the ANSI code page. GraniteShares Gold
Trust's instance has a closing quote (UTF-8 ``e2 80 9d``), and cp1252 has no character for
``0x9d``: the 10-K did not load at all. DiamondRock Hospitality's label "Total stockholders’
equity" loaded as "Total stockholdersâ€™ equity". The parsers' ``*_content()`` methods already
encode the text back as UTF-8 for lxml, so the files are now read as UTF-8.

CI runs on Linux, where the default encoding is UTF-8 and these files load without the fix, so
the tests read them with cp1252 as the default, as Windows does.

Ground truth: GraniteShares Gold Trust 10-K 0001493152-26-037707 (Net Assets of $1,333,806
thousand at June 30, 2026 on its R2 page) and DiamondRock Hospitality 10-Q 0001298946-24-000052,
committed under tests/fixtures/statement-fidelity (the XBRL elements serialized unchanged).
"""
from pathlib import Path

import pytest

from edgar.xbrl import XBRL

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "statement-fidelity"


@pytest.fixture
def windows_default_encoding(monkeypatch):
    """Read text files with no encoding as Windows does, with the cp1252 code page."""
    read_text = Path.read_text

    def read_text_as_windows(self, encoding=None, errors=None, **kwargs):
        return read_text(self, encoding=encoding or "cp1252", errors=errors, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text_as_windows)


def test_instance_with_a_closing_quote_loads(windows_default_encoding):
    xbrl = XBRL.from_directory(FIXTURES / "0001493152-26-037707" / "xbrl")

    net_assets = [fact for fact in xbrl._facts.values()
                  if fact.element_id == "us-gaap:AssetsNet" and fact.context_ref == "AsOf2026-06-30"]
    assert {fact.numeric_value for fact in net_assets} == {1_333_806_000}


def test_labels_keep_their_apostrophe(windows_default_encoding):
    xbrl = XBRL.from_directory(FIXTURES / "0001298946-24-000052" / "xbrl")

    labels = {label for element in xbrl.element_catalog.values() for label in element.labels.values()}
    assert "Total stockholders’ equity" in labels
    assert not any("â€" in label for label in labels)
