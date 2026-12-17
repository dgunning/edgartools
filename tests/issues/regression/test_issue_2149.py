"""
Regression test for GitHub Issue #2149: install EdgarTools without orjson.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2149

orjson was a hard dependency, and PYSEC-2026-4406 (a heap overflow in
orjson.dumps) lists every release up to the newest, 3.13.0, as affected, so
every install failed a dependency scan. EdgarTools only ever called
orjson.loads, so the library now parses JSON with the standard library.

Ground truth: Mastercard (CIK 1141391) FY2024 Revenues of $28,167,000,000,
filed in its 10-K, accession 0001141391-25-000011, read from the SEC
companyfacts fixture at tests/fixtures/entity/ma_facts.json.
"""
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MA_FACTS = ROOT / "tests" / "fixtures" / "entity" / "ma_facts.json"

# Runs in a fresh interpreter with orjson made unimportable, the state of an
# environment that never installed it.
NO_ORJSON_SCRIPT = """
import sys
sys.modules["orjson"] = None

import edgar.headers
import edgar.httprequests
import edgar.reference.company_dataset
import edgar.search.efts
from edgar.entity.entity_facts import CompanyFactsNotFoundError, load_company_facts_from_local

facts = load_company_facts_from_local(1141391)
revenue = next(
    f["val"]
    for f in facts["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    if f["accn"] == "0001141391-25-000011" and f["fp"] == "FY"
    and f["start"] == "2024-01-01" and f["end"] == "2024-12-31"
)
print("revenue", revenue)

try:
    load_company_facts_from_local(999999999)
except CompanyFactsNotFoundError:
    print("missing raises")

assert sys.modules["orjson"] is None
"""


@pytest.mark.fast
def test_orjson_is_not_a_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        declared.extend(extra)
    assert not [spec for spec in declared if spec.lower().startswith("orjson")]


@pytest.mark.fast
def test_library_parses_sec_json_without_orjson(tmp_path):
    facts_dir = tmp_path / "companyfacts"
    facts_dir.mkdir()
    shutil.copy(MA_FACTS, facts_dir / "CIK0001141391.json")

    env = {**os.environ, "EDGAR_LOCAL_DATA_DIR": str(tmp_path)}
    env.setdefault("EDGAR_IDENTITY", "EdgarTools Tests tests@example.com")
    result = subprocess.run(
        [sys.executable, "-c", NO_ORJSON_SCRIPT],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "revenue 28167000000" in result.stdout
    assert "missing raises" in result.stdout
