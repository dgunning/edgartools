"""Regression tests for loading `.xsd.xml` schema files in `XBRL.from_directory()`.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2070
"""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.notes import Notes
from edgar.xbrl.parsers import XBRLParser

FIXTURES_XBRL = Path(__file__).resolve().parents[2] / "fixtures" / "xbrl"


@pytest.mark.fast
def test_parse_directory_parses_xsd_xml_as_schema_not_instance():
    """`.xsd.xml` schemas must feed `schema_parser` and stay out of `instance_parser`."""
    tsla_dir = FIXTURES_XBRL / "tsla"
    parser = XBRLParser()

    with (
        patch.object(parser.schema_parser, "parse_schema", wraps=parser.schema_parser.parse_schema) as parse_schema,
        patch.object(parser.instance_parser, "parse_instance", wraps=parser.instance_parser.parse_instance) as parse_instance,
    ):
        parser.parse_directory(tsla_dir)

    schema_paths = [Path(call.args[0]).name for call in parse_schema.call_args_list]
    instance_paths = [Path(call.args[0]).name for call in parse_instance.call_args_list]

    assert schema_paths == ["tsla-20240630.xsd.xml"]
    assert instance_paths == ["tsla-20240630_htm.xml"]


@pytest.mark.fast
def test_parse_directory_skips_xsd_xml_when_matching_xsd_exists(tmp_path: Path):
    """When both `name.xsd` and `name.xsd.xml` exist, parse only `name.xsd`."""
    tsla_dir = FIXTURES_XBRL / "tsla"
    for src in tsla_dir.iterdir():
        if src.is_file():
            shutil.copy2(src, tmp_path / src.name)
    shutil.copy2(tsla_dir / "tsla-20240630.xsd.xml", tmp_path / "tsla-20240630.xsd")

    parser = XBRLParser()
    with patch.object(parser.schema_parser, "parse_schema", wraps=parser.schema_parser.parse_schema) as parse_schema:
        parser.parse_directory(tmp_path)

    schema_paths = [Path(call.args[0]).name for call in parse_schema.call_args_list]
    assert schema_paths == ["tsla-20240630.xsd"]


@pytest.mark.fast
def test_from_directory_loads_tsla_filing_schema_values():
    """Tesla Q2 2024 10-Q (`0001628280-24-032662`) exposes schema-backed titles, notes, and extension facts."""
    from_dir = XBRL.from_directory(FIXTURES_XBRL / "tsla")

    paren_bs = from_dir.render_statement("BalanceSheet", parenthetical=True)
    assert paren_bs is not None
    assert paren_bs.title == "Consolidated Balance Sheets (Parenthetical)"

    notes = Notes.from_xbrl(from_dir)
    note_titles = [note.title for note in notes]
    assert len(notes) == 16
    assert "Fair Value of Financial Instruments" in note_titles
    assert "Restructuring and Other" in note_titles

    ext_facts = from_dir.query().by_extension().to_dataframe()
    assert ext_facts.loc[ext_facts["fact_id"] == "f-50", "numeric_value"].item() == 184_000_000


@pytest.mark.fast
@pytest.mark.parametrize(
    ("rel_dir", "instance_name", "schema_name"),
    [
        ("tsla", "tsla-20240630_htm.xml", "tsla-20240630.xsd.xml"),
        ("msft", "msft-20240630_htm.xml", "msft-20240630.xsd.xml"),
        ("gbdc", "gbdc-20250331_htm.xml", "gbdc-20250331.xsd.xml"),
        ("aapl/10k_2022", "aapl-20220924_htm.xml", "aapl-20220924.xsd.xml"),
        ("ibm/10k_2024", "ibm-20241231_htm.xml", "ibm-20241231.xsd.xml"),
    ],
)
def test_from_directory_matches_from_files_extension_facts_for_xsd_xml_fixtures(
    rel_dir: str, instance_name: str, schema_name: str
):
    """`XBRL.from_directory()` must load `.xsd.xml` target namespaces for `by_extension()`."""
    fixture_dir = FIXTURES_XBRL / rel_dir

    from_dir = XBRL.from_directory(fixture_dir)
    from_files = XBRL.from_files(
        instance_file=fixture_dir / instance_name,
        schema_file=fixture_dir / schema_name,
    )

    dir_ext = from_dir.query().by_extension().to_dataframe()
    files_ext = from_files.query().by_extension().to_dataframe()

    assert len(dir_ext) > 0
    assert len(dir_ext) == len(files_ext)
