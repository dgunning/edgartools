"""Regression for GH #2073: the cash line maps to the cash element, not the cash-equivalents component.

Fixes the first-tag order for "Cash and Cash Equivalents" in concept_mappings.json, which
`_label_to_concept()` in edgar/earnings.py uses when it sets the `concept` of earnings facts.
"""
from edgar.earnings import _label_to_concept


def test_cash_and_cash_equivalents_label_maps_to_cash_element():
    assert _label_to_concept("Cash and cash equivalents") == "us-gaap:CashAndCashEquivalentsAtCarryingValue"
