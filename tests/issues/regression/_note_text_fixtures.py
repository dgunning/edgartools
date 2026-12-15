"""Load a filing's notes offline from tests/fixtures/xbrl_gz: its verbatim XBRL files and
FilingSummary.xml, as the live filing builds them. Shared by the Note.text tests:

GitHub Issue: https://github.com/dgunning/edgartools/issues/2123
GitHub Issue: https://github.com/dgunning/edgartools/issues/2124
GitHub Issue: https://github.com/dgunning/edgartools/issues/2125
"""
import gzip
from pathlib import Path

from edgar.sgml.filing_summary import FilingSummary
from edgar.xbrl import XBRL
from edgar.xbrl.notes import Notes

XBRL_GZ = Path(__file__).parents[2] / "fixtures" / "xbrl_gz"


def load_notes(directory: str, dest: Path) -> Notes:
    for gz in (XBRL_GZ / directory).glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    xbrl = XBRL.from_directory(dest)
    summary = FilingSummary.parse((dest / "FilingSummary.xml").read_text())
    xbrl._apply_filing_summary(summary)
    return Notes.from_xbrl(xbrl, filing_summary=summary)
