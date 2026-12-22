"""freeze_time() after `import edgar` crashed the interpreter or failed to build a pydantic model.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2160

freezegun swaps in a fake ``datetime`` and then reads every attribute ``dir()`` lists on
every loaded module. ``edgar``'s lazy top-level names import their module on first
access, so that scan imported most of edgar, pandas included, under the fake
``datetime``. In a fresh interpreter pandas' C extension segfaulted; with pandas already
loaded, ``edgar.funds.reports`` failed with PydanticSchemaGenerationError for
``FakeDatetime`` on pydantic 2.14 (the reported ``test_is_start_of_quarter`` failure).

The lazy loader now raises AttributeError, which freezegun skips, when the lookup comes
from that scan, so freezing time imports nothing.
"""
import subprocess
import sys
from datetime import date

import pytest

pytestmark = pytest.mark.fast

_SCRIPT = """
import sys
import edgar
from freezegun import freeze_time

before = {m for m in sys.modules if m.startswith(("edgar", "pandas"))}
with freeze_time("2024-01-01"):
    import datetime
    assert datetime.date.today() == datetime.date(2024, 1, 1)
after = {m for m in sys.modules if m.startswith(("edgar", "pandas"))}
print("imported by the scan:", sorted(after - before))
print("Company:", edgar.Company.__name__)
"""


def test_freeze_time_after_import_edgar_does_not_import_or_crash():
    result = subprocess.run([sys.executable, "-c", _SCRIPT], capture_output=True, text=True, timeout=120)  # noqa: S603
    assert result.returncode == 0, result.stderr[-2000:]
    # Nothing the scan touched was imported: before the fix this listed pandas and edgar.funds
    assert "imported by the scan: []" in result.stdout
    # Lazy names still resolve once the scan is over
    assert "Company: Company" in result.stdout


def test_a_lazy_name_still_resolves_and_is_listed():
    import edgar

    assert "Company" in dir(edgar)
    assert edgar.Company.__name__ == "Company"


def test_freeze_time_still_freezes_edgar_dates():
    freezegun = pytest.importorskip("freezegun")
    from edgar.dates import is_start_of_quarter

    with freezegun.freeze_time("2024-01-03 00:00:01"):
        assert date.today() == date(2024, 1, 3)
        assert is_start_of_quarter() is False
