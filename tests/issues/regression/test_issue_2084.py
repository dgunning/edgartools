"""Regression test for GH #2084: XBRL.from_directory() only parses XBRL instance XML files.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2084

Previously, ``XBRLParser.parse_directory()`` fed every ``*.xml`` file that did
not end in ``.xsd.xml`` or a linkbase suffix (``_lab``, ``_pre``, ``_cal``,
``_def``) into ``instance_parser.parse_instance()``, so non-XBRL XML files
such as ``FilingSummary.xml``, ``ix.xml``, or stray ``notes.xml`` files caused
directory loading to fail or waste work. Directories without any XBRL instance
document should also raise an explicit ``XBRLProcessingError``.
"""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.models import XBRLProcessingError
from edgar.xbrl.parsers.coordinator import XBRLParser, _is_xbrl_instance

pytestmark = pytest.mark.fast

COST_10K_2021 = Path("tests/fixtures/xbrl/cost/10k_2021")
IBM_10K_2024 = Path("tests/fixtures/xbrl/ibm/10k_2024")
UNP_2012 = Path("tests/fixtures/xbrl/unp")


def test_cost_directory_skips_filing_summary():
    """COST 10-K fixture contains FilingSummary.xml alongside cost-20210829_htm.xml."""
    parser = XBRLParser()
    called_with = []

    with patch.object(
        parser.instance_parser,
        "parse_instance",
        wraps=parser.instance_parser.parse_instance,
    ) as mock_parse:
        parser.parse_directory(COST_10K_2021)
        called_with = [Path(call.args[0]).name for call in mock_parse.call_args_list]

    assert called_with == ["cost-20210829_htm.xml"]

    # Skipping FilingSummary.xml leaves the load unchanged: Costco's FY2021 10-K
    # (0000909832-21-000014) gives the same counts it did before the filter.
    xbrl = XBRL.from_directory(COST_10K_2021)
    assert len(xbrl.facts) == 1026
    assert len(xbrl.contexts) == 193
    assert len(xbrl.get_all_statements()) == 58


def test_ibm_directory_skips_non_instance_xml():
    """IBM 10-K fixture contains ix.xml alongside ibm-20241231_htm.xml."""
    parser = XBRLParser()

    with patch.object(
        parser.instance_parser,
        "parse_instance",
        wraps=parser.instance_parser.parse_instance,
    ) as mock_parse:
        parser.parse_directory(IBM_10K_2024)
        called_with = [Path(call.args[0]).name for call in mock_parse.call_args_list]

    assert called_with == ["ibm-20241231_htm.xml"]


def test_stray_malformed_and_decoy_xml_files_are_skipped(tmp_path):
    """Stray malformed or non-XBRL XML files do not abort loading a valid XBRL directory."""
    for src in COST_10K_2021.iterdir():
        if src.is_file():
            shutil.copy2(src, tmp_path / src.name)

    (tmp_path / "notes.xml").write_text("not xml at all <<<\n", encoding="utf-8")
    (tmp_path / "comment_decoy.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!-- <xbrl> inside a comment -->\n'
        "<FilingSummary><Report/></FilingSummary>\n",
        encoding="utf-8",
    )
    (tmp_path / "prefix_decoy.xml").write_text(
        '<xbrlSummary xmlns="http://example.com"/>\n',
        encoding="utf-8",
    )

    parser = XBRLParser()
    with patch.object(
        parser.instance_parser,
        "parse_instance",
        wraps=parser.instance_parser.parse_instance,
    ) as mock_parse:
        parser.parse_directory(tmp_path)
        called_with = [Path(call.args[0]).name for call in mock_parse.call_args_list]

    assert called_with == ["cost-20210829_htm.xml"]

    baseline = XBRL.from_directory(COST_10K_2021)
    loaded = XBRL.from_directory(tmp_path)
    assert len(loaded.facts) == len(baseline.facts)
    assert len(loaded.contexts) == len(baseline.contexts)


def test_namespaced_xbrli_instance_and_leading_comments_accepted(tmp_path):
    """Prefixed <xbrli:xbrl> instances (and BOM/comment prologues) are recognized."""
    parser = XBRLParser()
    with patch.object(
        parser.instance_parser,
        "parse_instance",
        wraps=parser.instance_parser.parse_instance,
    ) as mock_parse:
        parser.parse_directory(UNP_2012)
        called_with = [Path(call.args[0]).name for call in mock_parse.call_args_list]

    assert called_with == ["unp-20121231.xml"]

    bom_xbrli = tmp_path / "bom_xbrli.xml"
    bom_xbrli.write_text(
        '\ufeff<?xml version="1.0" encoding="utf-8"?>\n'
        "<!-- SEC filing instance -->\n"
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"/>\n',
        encoding="utf-8",
    )
    assert _is_xbrl_instance(bom_xbrli) is True


def test_directory_without_xbrl_instance_raises_error(tmp_path):
    """Empty directories or folders with only non-XBRL XML files raise XBRLProcessingError."""
    with pytest.raises(XBRLProcessingError, match="No XBRL instance document found"):
        XBRL.from_directory(tmp_path)

    (tmp_path / "FilingSummary.xml").write_text("<FilingSummary/>", encoding="utf-8")
    (tmp_path / "notes.xml").write_text("malformed <<<", encoding="utf-8")

    with pytest.raises(XBRLProcessingError, match="No XBRL instance document found"):
        XBRL.from_directory(tmp_path)
