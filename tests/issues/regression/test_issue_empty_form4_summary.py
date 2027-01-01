"""Regression tests for TransactionSummary with zero transactions (holdings-only Form 4/5).

``TransactionSummary.has_only_derivatives`` used ``all(t.is_derivative for t in self.transactions)``,
which is vacuously ``True`` when ``transactions`` is empty. Because
``TransactionSummary.primary_activity`` checked ``if self.has_only_derivatives:`` first,
any holdings-only Form 4 or Form 5 with no transactions reported
``has_only_derivatives == True`` and ``primary_activity == "DERIVATIVE TRANSACTION"``
instead of ``"No Transactions"``, leaving the ``"No Transactions"`` branch unreachable.

Ground-truth filing:
  - Consumers Bancorp Inc. /OH/ (CIK 0001006830), Form 5 for period 2026-06-30,
    filed 2026-08-11 by director Laurie L. McClellan, accession
    0001437749-26-027005 (rdgdoc.xml): two non-derivative Common Stock holdings
    (139,197.27 direct; 7,572 indirect via Trustee, Spousal trust) and zero transactions.

Control fixtures already in this repository:
  - data/ownership/VertexForm4.derivative-only.xml (derivative-only Form 4)
  - data/form4.snow.xml (Form 4 with non-derivative and derivative transactions)
  - data/ownership/form5.snow.xml (gift-only Form 5)

GitHub PR: https://github.com/dgunning/edgartools/pull/2330
"""
import io
from pathlib import Path

import pytest
from rich.console import Console

import edgar.ownership.owners as owners_module
from edgar.ownership import Ownership
from edgar.ownership.summary import TransactionSummary
from edgar.ownership.summary_records import TransactionActivity
from edgar.ownership.text_render import ownership_to_context

# Verbatim rdgdoc.xml from SEC Form 5 accession 0001437749-26-027005
# (CONSUMERS BANCORP INC /OH/, Laurie L. McClellan, period 2026-06-30, filed 2026-08-11).
CONSUMERS_BANCORP_FORM5_XML = """<?xml version="1.0"?>
<ownershipDocument>

    <schemaVersion>X0609</schemaVersion>

    <documentType>5</documentType>

    <periodOfReport>2026-06-30</periodOfReport>

    <form3HoldingsReported>0</form3HoldingsReported>

    <form4TransactionsReported>0</form4TransactionsReported>

    <issuer>
        <issuerCik>0001006830</issuerCik>
        <issuerName>CONSUMERS BANCORP INC /OH/</issuerName>
        <issuerTradingSymbol>CBKM</issuerTradingSymbol>
        <issuerForeignTradingSymbol></issuerForeignTradingSymbol>
    </issuer>

    <reportingOwner>
        <reportingOwnerId>
            <rptOwnerCik>0001194374</rptOwnerCik>
            <rptOwnerName>MCCLELLAN LAURIE L</rptOwnerName>
        </reportingOwnerId>
        <reportingOwnerAddress>
            <rptOwnerNonUSAddressFlag>false</rptOwnerNonUSAddressFlag>
            <rptOwnerStreet1>28 TEPEE DR</rptOwnerStreet1>
            <rptOwnerStreet2></rptOwnerStreet2>
            <rptOwnerCity>MINERVA</rptOwnerCity>
            <rptOwnerState>OH</rptOwnerState>
            <rptOwnerZipCode>44644</rptOwnerZipCode>
            <rptOwnerStateDescription></rptOwnerStateDescription>
        </reportingOwnerAddress>
        <reportingOwnerRelationship>
            <isDirector>1</isDirector>
        </reportingOwnerRelationship>
    </reportingOwner>

    <aff10b5One>0</aff10b5One>

    <nonDerivativeTable>
        <nonDerivativeHolding>
            <securityTitle>
                <value>Common Stock</value>
            </securityTitle>
            <transactionCoding>
                <transactionFormType></transactionFormType>
            </transactionCoding>
            <postTransactionAmounts>
                <sharesOwnedFollowingTransaction>
                    <value>139197.27</value>
                    <footnoteId id="F1"/>
                </sharesOwnedFollowingTransaction>
            </postTransactionAmounts>
            <ownershipNature>
                <directOrIndirectOwnership>
                    <value>D</value>
                </directOrIndirectOwnership>
            </ownershipNature>
        </nonDerivativeHolding>
        <nonDerivativeHolding>
            <securityTitle>
                <value>Common Stock</value>
            </securityTitle>
            <transactionCoding>
                <transactionFormType></transactionFormType>
            </transactionCoding>
            <postTransactionAmounts>
                <sharesOwnedFollowingTransaction>
                    <value>7572</value>
                </sharesOwnedFollowingTransaction>
            </postTransactionAmounts>
            <ownershipNature>
                <directOrIndirectOwnership>
                    <value>I</value>
                </directOrIndirectOwnership>
                <natureOfOwnership>
                    <value>Trustee, Spousal trust</value>
                </natureOfOwnership>
            </ownershipNature>
        </nonDerivativeHolding>
    </nonDerivativeTable>

    <footnotes>
        <footnote id="F1">Includes shares acquired through dividend reinvestment plan</footnote>
    </footnotes>

    <ownerSignature>
        <signatureName>/s/Laurie L. McClellan</signatureName>
        <signatureDate>2026-08-11</signatureDate>
    </ownerSignature>
</ownershipDocument>
"""

VERTEX_DERIVATIVE_ONLY = Path("data/ownership/VertexForm4.derivative-only.xml")
SNOWFLAKE_FORM4 = Path("data/form4.snow.xml")
SNOWFLAKE_FORM5 = Path("data/ownership/form5.snow.xml")


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Stub the reporting-owner CIK lookup so parsing runs offline."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


def _render(summary: TransactionSummary) -> str:
    console = Console(width=200, file=io.StringIO())
    console.print(summary)
    return console.file.getvalue()


@pytest.mark.fast
def test_holdings_only_form5_has_no_derivative_only_flag_and_reports_no_transactions():
    """Consumers Bancorp Form 5 (0001437749-26-027005) has two holdings and zero transactions."""
    ownership = Ownership.from_xml(CONSUMERS_BANCORP_FORM5_XML)
    summary = ownership.get_ownership_summary()

    assert isinstance(summary, TransactionSummary)
    assert summary.issuer_name == "CONSUMERS BANCORP INC /OH/"
    assert summary.issuer_ticker == "CBKM"
    assert summary.insider_name == "Laurie L Mcclellan"
    assert summary.position == "Director"
    assert summary.reporting_date == "2026-06-30"
    assert summary.transactions == []
    assert summary.other_holdings == 2
    assert summary.has_derivative_transactions is False
    assert summary.has_non_derivatives is False
    assert summary.has_only_derivatives is False
    assert summary.primary_activity == "No Transactions"

    rendered = _render(summary)
    assert "No Transactions" in rendered
    assert "DERIVATIVE" not in rendered

    ctx = ownership_to_context(ownership, detail="minimal")
    assert "Activity: No Transactions" in ctx
    assert "DERIVATIVE" not in ctx


@pytest.mark.fast
def test_empty_transaction_summary_direct_construction():
    """Directly constructed empty TransactionSummary must not report derivative-only activity."""
    summary = TransactionSummary(
        reporting_date="2026-06-30",
        issuer_name="Example Corp",
        issuer_ticker="EXMP",
        insider_name="Jane Doe",
        position="Director",
        form_type="4",
        transactions=[],
    )

    assert summary.has_only_derivatives is False
    assert summary.has_non_derivatives is False
    assert summary.primary_activity == "No Transactions"
    rendered = _render(summary)
    assert "No Transactions" in rendered
    assert "DERIVATIVE" not in rendered


@pytest.mark.fast
@pytest.mark.parametrize(
    "types, expected_activity",
    [
        (["derivative_purchase"], "DERIVATIVE ACQUISITION"),
        (["derivative_sale"], "DERIVATIVE DISPOSITION"),
        (["derivative_purchase", "derivative_sale"], "DERIVATIVE TRANSACTIONS"),
        (["derivative_exercise"], "DERIVATIVE TRANSACTION"),
    ],
)
def test_derivative_only_summaries_preserve_classification(types, expected_activity):
    """Controls: non-empty derivative-only summaries keep has_only_derivatives=True."""
    summary = TransactionSummary(
        reporting_date="2026-06-30",
        issuer_name="Example Corp",
        issuer_ticker="EXMP",
        insider_name="Jane Doe",
        position="Officer",
        form_type="4",
        transactions=[
            TransactionActivity(
                transaction_type=tx_type,
                code="M",
                shares=100,
                security_type="derivative",
            )
            for tx_type in types
        ],
    )

    assert summary.has_only_derivatives is True
    assert summary.has_non_derivatives is False
    assert summary.primary_activity == expected_activity


@pytest.mark.fast
@pytest.mark.parametrize(
    "fixture_path, expected_only_deriv, expected_activity",
    [
        (VERTEX_DERIVATIVE_ONLY, True, "DERIVATIVE ACQUISITION"),
        (SNOWFLAKE_FORM4, False, "Sale"),
        (SNOWFLAKE_FORM5, False, "Gift"),
    ],
)
def test_existing_ownership_fixtures_unchanged(fixture_path, expected_only_deriv, expected_activity):
    """Controls on committed Form 4/5 XML fixtures."""
    ownership = Ownership.from_xml(fixture_path.read_text())
    summary = ownership.get_ownership_summary()

    assert summary.has_only_derivatives is expected_only_deriv
    assert summary.primary_activity == expected_activity
