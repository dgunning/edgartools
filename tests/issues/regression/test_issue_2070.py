"""XBRL.from_directory() skipped a schema saved as .xsd.xml and parsed it as an instance.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2070

parse_directory() globbed only `*.xsd` for schemas, and its instance filter left out only
the four linkbase suffixes, so `tsla-20240630.xsd.xml` was never read as a schema and was
handed to the instance parser instead. Without it there were no role definitions, element
period types or balances, and no target namespace: by_extension() raised, statement titles
fell back to role names ("ConsolidatedBalanceSheetsParenthetical"), and notes were built from
role names, which dropped some.

Ground truth: Tesla's June 2024 10-Q (0001628280-24-032662), whose schema, instance and
linkbases are committed under tests/fixtures/xbrl/tsla and data/xbrl/datafiles/tsla as SEC
serves them. The values below are read from that schema: the parenthetical balance sheet's
role definition, the period type and balance of tsla:FairMarketValueOfIntangibleAssets,
and the 13 notes (roles 0000008-0000020). Global Arena Holding's 10-Q (data/xbrl/datafiles/
gahc) gets all 12 of its filed notes, up from 7.
"""
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.notes import Notes
from edgar.xbrl.parsers import XBRLParser

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[3]
TSLA = ROOT / "tests" / "fixtures" / "xbrl" / "tsla"
DATA = ROOT / "data" / "xbrl" / "datafiles"


def _parsed_files(directory):
    """The files parse_directory() hands to the schema and instance parsers."""
    parser = XBRLParser()
    with patch.object(parser.schema_parser, "parse_schema", wraps=parser.schema_parser.parse_schema) as schema, \
            patch.object(parser.instance_parser, "parse_instance",
                         wraps=parser.instance_parser.parse_instance) as instance:
        parser.parse_directory(directory)
    return ([Path(c.args[0]).name for c in schema.call_args_list],
            [Path(c.args[0]).name for c in instance.call_args_list])


def test_xsd_xml_is_parsed_as_the_schema_not_an_instance():
    assert _parsed_files(TSLA) == (["tsla-20240630.xsd.xml"], ["tsla-20240630_htm.xml"])


def test_a_schema_saved_both_ways_is_parsed_once(tmp_path):
    for path in TSLA.iterdir():
        shutil.copy(path, tmp_path / path.name)
    shutil.copy(TSLA / "tsla-20240630.xsd.xml", tmp_path / "tsla-20240630.xsd")
    assert _parsed_files(tmp_path) == (["tsla-20240630.xsd"], ["tsla-20240630_htm.xml"])


@pytest.fixture(scope="module")
def tesla():
    return XBRL.from_directory(TSLA)


def test_extension_facts_match_loading_the_schema_explicitly(tesla):
    explicit = XBRL.from_files(instance_file=TSLA / "tsla-20240630_htm.xml",
                               schema_file=TSLA / "tsla-20240630.xsd.xml")
    assert len(tesla.query().by_extension().to_dataframe()) == 129
    assert len(explicit.query().by_extension().to_dataframe()) == 129


def test_element_metadata_comes_from_the_schema(tesla):
    element = tesla.parser.element_catalog["tsla_FairMarketValueOfIntangibleAssets"]
    assert (element.period_type, element.balance) == ("instant", "debit")


def test_statement_title_is_the_role_definition(tesla):
    statement = tesla.render_statement("BalanceSheet", parenthetical=True)
    assert statement.title == "Consolidated Balance Sheets (Parenthetical)"


def test_tesla_notes_are_the_filed_notes():
    titles = [note.title for note in Notes.from_xbrl(XBRL.from_directory(DATA / "tsla"))]
    assert titles[:13] == [
        "Overview & Summary of Significant Accounting Policies",
        "Fair Value of Financial Instruments",
        "Inventory",
        "Property, Plant and Equipment, Net",
        "Accrued Liabilities and Other",
        "Other Long-Term Liabilities",
        "Debt",
        "Equity Incentive Plans",
        "Income Taxes",
        "Commitments and Contingencies",
        "Variable Interest Entity Arrangements",
        "Segment Reporting and Information about Geographic Areas",
        "Restructuring and Other",
    ]


def test_global_arena_has_all_twelve_notes_as_disclosures():
    xbrl = XBRL.from_directory(DATA / "gahc")
    assert len(Notes.from_xbrl(xbrl)) == 12
    by_role = {s["role"].rsplit("/", 1)[-1]: s for s in xbrl.get_all_statements()}
    payable = by_role["PromissoryNotesPayable"]
    assert payable["definition"] == "0011 - Disclosure - PROMISSORY NOTES PAYABLE"
    assert payable["category"] == "disclosure"
