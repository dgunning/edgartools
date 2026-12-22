"""calculate_ratios() left out quick_ratio when a filer tags inventory with a specific concept.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2187

The quick ratio looked for inventory only under ``InventoryNet`` or
``InventoryGross``. Many filers report the face-statement line under a more
specific us-gaap concept, so the ratio was silently dropped even though
current assets, current liabilities and inventory were all on the balance sheet:

  Nike FY2026 10-K       "Inventories" tagged InventoryFinishedGoodsNetOfReserves
  American Airlines 2025 "Aircraft fuel, spare parts and supplies, net" tagged
                         AirlineRelatedInventoryNet
  ExxonMobil FY2022 10-K two lines and no total: EnergyRelatedInventory and
                         InventoryPartsAndComponentsNetOfReserves

With no InventoryNet total present, those face-statement lines are now summed.
Dimensional rows (Nike's inventories by operating segment) are breakdowns of
the line and are not added again.

Ground truth is read from each filed balance sheet.
"""
from pathlib import Path

import pytest

from edgar.xbrl import XBRL

pytestmark = pytest.mark.fast


def _quick_ratio(fixture):
    return XBRL.from_directory(Path(fixture)).statements.balance_sheet().calculate_ratios()


def test_nike_inventories_tagged_as_finished_goods():
    # NIKE, Inc. 10-K for FY ending 2026-05-31, accession 0000320187-26-000088:
    # total current assets 24,603; inventories 7,501; total current liabilities 12,547 ($M).
    ratios = _quick_ratio("tests/fixtures/xbrl/nke/10k_2026")

    assert ratios["current_ratio"] == pytest.approx(24_603 / 12_547)
    assert ratios["quick_ratio"] == pytest.approx((24_603 - 7_501) / 12_547)


def test_american_airlines_airline_related_inventory():
    # American Airlines Group 10-K for 2025, accession 0000006201-26-000014:
    # total current assets 12,205; aircraft fuel, spare parts and supplies 2,792;
    # total current liabilities 24,492 ($M).
    ratios = _quick_ratio("tests/fixtures/xbrl/aal/10k_2025")

    assert ratios["quick_ratio"] == pytest.approx((12_205 - 2_792) / 24_492)


def test_exxon_inventory_lines_without_a_total_are_summed():
    # Exxon Mobil 10-K for 2022, accession 0000034088-23-000020: crude oil, products
    # and merchandise 20,434 plus materials and supplies 4,001; total current assets
    # 97,631; total current liabilities 69,045 ($M).
    ratios = _quick_ratio("tests/fixtures/xbrl/xom/10k_2023")

    assert ratios["quick_ratio"] == pytest.approx((97_631 - 20_434 - 4_001) / 69_045)


def test_an_inventory_total_still_wins_over_its_lines():
    # Apple FY2023 10-K: InventoryNet 6,331 is the line; nothing else is added.
    ratios = _quick_ratio("tests/fixtures/xbrl/aapl/10k_2023")

    assert ratios["quick_ratio"] == pytest.approx((143_566 - 6_331) / 145_308)


def test_no_inventory_line_still_means_no_quick_ratio():
    # Netflix reports no inventory, so there is nothing to compute a quick ratio from.
    ratios = _quick_ratio("tests/fixtures/xbrl/nflx/10k_2024")

    assert "current_ratio" in ratios
    assert "quick_ratio" not in ratios
