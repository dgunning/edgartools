"""
Tests for the XBRL statement resolver.
"""
import re
from pathlib import Path

import pytest
from edgar.exceptions import StatementNotFoundError
from edgar.xbrl.xbrl import XBRL
from edgar.xbrl.statement_resolver import StatementResolver, statement_registry, _ENUM_TO_REGISTRY


@pytest.fixture
def tsla_xbrl():
    # Quarterly statements
    data_dir = Path("data/xbrl/datafiles/tsla")
    return XBRL.from_directory(data_dir)


@pytest.fixture
def aapl_xbrl():
    data_dir = Path("data/xbrl/datafiles/aapl")
    return XBRL.from_directory(data_dir)

@pytest.fixture
def unp_xbrl():
    data_dir = Path("data/xbrl/datafiles/unp")
    return XBRL.from_directory(data_dir)


@pytest.fixture
def simple_resolver(tsla_xbrl):
    return StatementResolver(tsla_xbrl)


def test_registry_initialization():
    """Test that the statement registry is properly initialized."""
    # Verify balance sheet entry
    bs_entry = statement_registry["BalanceSheet"]
    assert bs_entry.name == "BalanceSheet"
    assert "us-gaap_StatementOfFinancialPositionAbstract" in bs_entry.primary_concepts
    assert r".*_BalanceSheetAbstract$" in bs_entry.concept_patterns
    assert bs_entry.supports_parenthetical is True
    
    # Verify income statement entry
    is_entry = statement_registry["IncomeStatement"]
    assert is_entry.name == "IncomeStatement"
    assert "us-gaap_IncomeStatementAbstract" in is_entry.primary_concepts
    assert r".*_CondensedConsolidatedStatementsOfIncomeUnauditedAbstract$" in is_entry.concept_patterns
    assert is_entry.supports_parenthetical is True


def test_resolver_initialization(simple_resolver):
    """Test that the resolver initializes properly and builds indices."""
    assert simple_resolver is not None
    assert simple_resolver.xbrl is not None
    
    # Verify indices are built
    assert len(simple_resolver._statement_by_role_uri) > 0
    assert len(simple_resolver._statement_by_type) > 0


def test_match_by_primary_concept(simple_resolver):
    """Test matching statements by primary concept."""
    # Try to match "BalanceSheet"
    statements, role, confidence = simple_resolver._match_by_primary_concept("BalanceSheet")
    assert statements
    assert role is not None
    assert confidence > 0.8  # High confidence
    
    # Try a non-existent statement type
    statements, role, confidence = simple_resolver._match_by_primary_concept("NonExistentStatement")
    assert not statements
    assert role is None
    assert confidence == 0.0


def test_match_by_concept_pattern(simple_resolver):
    """Test matching statements using concept patterns."""
    # Create a custom concept pattern entry
    for pattern in statement_registry["BalanceSheet"].concept_patterns:
        if re.match(pattern, "custom_StatementOfFinancialPositionAbstract"):
            # If we find a balance sheet pattern that would match a custom namespace
            statements, role, confidence = simple_resolver._match_by_concept_pattern("BalanceSheet")
            # If we have any statements, the test will pass
            if statements:  # Some test files might not have custom namespaces
                assert confidence > 0.8
                return
    
    # Skip if no matching pattern (test is inconclusive but not failed)
    pytest.skip("No custom namespace patterns to test against in the sample data")


def test_find_statement_by_type(tsla_xbrl):
    """Test finding statements by standard type."""
    # Try to find "BalanceSheet"
    matching_statements, found_role, actual_type = tsla_xbrl.find_statement("BalanceSheet")
    assert matching_statements
    assert found_role is not None
    assert actual_type == "BalanceSheet"
    
    # Try to find by role name
    role_name = None
    for stmt in tsla_xbrl.get_all_statements():
        if stmt['type'] == 'BalanceSheet':
            role_name = stmt['role_name']
            break
            
    if role_name:
        matching_statements, found_role, actual_type = tsla_xbrl.find_statement(role_name)
        assert matching_statements
        assert found_role is not None
        assert actual_type == "BalanceSheet"
    else:
        pytest.skip("No role name found for BalanceSheet in the sample data")


def test_render_statement_with_parenthetical(tsla_xbrl):
    """Render this fixture's filed parenthetical role and its share facts."""
    regular_stmt = tsla_xbrl.render_statement("BalanceSheet", parenthetical=False)
    paren_stmt = tsla_xbrl.render_statement("BalanceSheet", parenthetical=True)

    assert regular_stmt is not None
    assert paren_stmt is not None
    # The title is the schema's role definition, read since GH #2070
    assert paren_stmt.title == "Consolidated Balance Sheets (Parenthetical)"
    assert paren_stmt.statement_type == "BalanceSheetParenthetical"
    assert [period.key for period in paren_stmt.periods] == [
        "instant_2024-06-30", "instant_2023-12-31"
    ]
    expected = {
        "us-gaap_PreferredStockParOrStatedValuePerShare": [0.001, 0.001],
        "us-gaap_PreferredStockSharesAuthorized": [100_000_000, 100_000_000],
        "us-gaap_PreferredStockSharesIssued": [0, 0],
        "us-gaap_PreferredStockSharesOutstanding": [0, 0],
        "us-gaap_CommonStockParOrStatedValuePerShare": [0.001, 0.001],
        "us-gaap_CommonStockSharesAuthorized": [6_000_000_000, 6_000_000_000],
        "us-gaap_CommonStockSharesIssued": [3_194_000_000, 3_185_000_000],
        "us-gaap_CommonStockSharesOutstanding": [3_194_000_000, 3_185_000_000],
    }
    assert [row.metadata["concept"] for row in paren_stmt.rows] == list(expected)
    for row in paren_stmt.rows:
        assert [cell.value for cell in row.cells] == expected[row.metadata["concept"]]
    assert regular_stmt.title != paren_stmt.title


def test_custom_namespace_detection(simple_resolver):
    """Test custom namespace detection in statement finding."""
    # Create a fake statement with a custom namespace to test pattern matching
    fake_concept = "unp_CondensedConsolidatedStatementsOfIncomeUnauditedAbstract"
    
    # Check if the pattern matches our fake concept
    matched = any(re.match(pattern, fake_concept)
                   for pattern in statement_registry["IncomeStatement"].concept_patterns)
    assert matched, f"No pattern matched the custom namespace concept: {fake_concept}"

class TestStatementTypeEnumCompatibility:
    """Test that StatementType enum snake_case values resolve correctly (issue edgartools-6ujh)."""

    @pytest.mark.fast
    def test_enum_to_registry_mapping_complete(self):
        """All enum mappings point to valid registry keys."""
        for snake_case, pascal_case in _ENUM_TO_REGISTRY.items():
            assert pascal_case in statement_registry, (
                f"Mapping {snake_case!r} -> {pascal_case!r} not in statement_registry"
            )

    @pytest.mark.fast
    def test_find_statement_with_snake_case(self, tsla_xbrl):
        """find_statement accepts snake_case enum values and resolves them."""
        from edgar.enums import StatementType as EnumStatementType

        # Income statement via enum value
        matching, role, actual_type = tsla_xbrl.find_statement(EnumStatementType.INCOME_STATEMENT)
        assert matching
        assert role is not None
        assert actual_type == "IncomeStatement"

    @pytest.mark.fast
    def test_find_statement_with_all_primary_enums(self, aapl_xbrl):
        """All primary enum values find the right statement."""
        from edgar.enums import StatementType as EnumStatementType

        cases = [
            (EnumStatementType.BALANCE_SHEET, "BalanceSheet"),
            (EnumStatementType.INCOME_STATEMENT, "IncomeStatement"),
            (EnumStatementType.CASH_FLOW, "CashFlowStatement"),
        ]
        for enum_val, expected_type in cases:
            matching, role, actual_type = aapl_xbrl.find_statement(enum_val)
            assert matching, f"No match for {enum_val}"
            assert actual_type == expected_type, f"Expected {expected_type}, got {actual_type}"

    @pytest.mark.fast
    def test_get_statement_with_enum(self, aapl_xbrl):
        """get_statement works end-to-end with enum values."""
        from edgar.enums import StatementType as EnumStatementType

        data = aapl_xbrl.get_statement(EnumStatementType.BALANCE_SHEET)
        assert data
        assert len(data) > 0

        # Verify we got balance sheet data (should contain Assets)
        concepts = [item.get('concept', '') for item in data]
        assert any('Assets' in c for c in concepts)

    @pytest.mark.fast
    def test_pascal_case_still_works(self, tsla_xbrl):
        """PascalCase strings continue to work as before."""
        matching, role, actual_type = tsla_xbrl.find_statement("BalanceSheet")
        assert matching
        assert actual_type == "BalanceSheet"

    @pytest.mark.fast
    def test_unknown_string_passes_through(self, tsla_xbrl):
        """Unknown strings are not mangled by the normalization."""
        with pytest.raises(StatementNotFoundError):
            tsla_xbrl.find_statement("SomethingUnknown")


def test_detection_of_financial_statements(unp_xbrl):
    income_statement = unp_xbrl.render_statement("IncomeStatement")
    print(income_statement)
    assert income_statement
    print(unp_xbrl.statements)

    # GH #1221: this filing declares no parenthetical cash flow role. The call
    # used to print the ORDINARY cash flow statement -- a silently unhonoured
    # request -- and this line asserted nothing about it. Asking for a statement
    # the filing does not contain now raises, as it already did for any other
    # absent statement.
    with pytest.raises(StatementNotFoundError):
        unp_xbrl.find_statement("CashFlow", is_parenthetical=True)

    # The parenthetical balance sheet, which this filing DOES declare, resolves
    # to the parenthetical role and not to the face statement.
    _, paren_role, _ = unp_xbrl.find_statement("BalanceSheet", is_parenthetical=True)
    _, main_role, _ = unp_xbrl.find_statement("BalanceSheet")
    assert paren_role != main_role
    assert "arenthetical" in paren_role