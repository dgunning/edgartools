"""Regression tests for loading `.xsd.xml` schema files in `XBRL.from_directory()` (GH #2070)."""

from pathlib import Path
from unittest.mock import patch

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.parsers import XBRLParser

FIXTURES_XBRL = Path(__file__).resolve().parents[2] / "fixtures" / "xbrl"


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
