"""
Enhanced financial statement that combines hierarchical structure with multi-period display.

This module provides an enhanced statement class that uses learned mappings
to show multiple periods with proper hierarchical organization.

Note: PD011 violations in this file are false positives - .values refers to
Dict[str, Optional[float]] on MultiPeriodItem objects, not pandas DataFrames.
"""
# ruff: noqa: PD011

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd
from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from edgar.core import log
from edgar.dates import calculate_fiscal_year_for_label, fiscal_year_end_month
from edgar.display import SYMBOLS, get_statement_styles
from edgar.entity.mappings_loader import (
    get_all_statements_for_concept,
    get_industry,
    get_primary_statement,
    load_industry_extension,
    load_learned_mappings,
    load_virtual_trees,
)
from edgar.entity.models import FinancialFact
from edgar.entity.utils import is_consolidated_total_over, normalize_period_to_statement
from edgar.richtools import repr_rich
from edgar.ttm.calculator import QUARTER_MAX_DAYS, QUARTER_MIN_DAYS


def _is_statement_abstract(label: str, depth: int) -> bool:
    """Check if an item is a top-level statement abstract header (e.g., 'Income Statement [Abstract]')."""
    return "[Abstract]" in label and depth == 0


def _clean_label(label: str) -> str:
    """Remove XBRL jargon like '[Abstract]' from labels."""
    return label.replace(" [Abstract]", "").replace("[Abstract]", "").strip()


def _calculate_label_width(num_periods: int, console_width: int | None = None) -> int:
    """
    Calculate label column width based on number of periods and available console width.

    Dynamically allocates space: wider labels when fewer periods or wider console,
    narrower labels when more periods or narrower console.

    Args:
        num_periods: Number of period columns in the statement
        console_width: Available console width in characters. If None, uses sensible defaults.

    Returns:
        Width for the label column
    """
    # Constraints
    min_label_width = 30
    max_label_width = 55
    value_column_width = 12  # Space needed per value column (value + padding)
    table_overhead = 10  # Borders, panel padding, etc.

    if console_width is None:
        # Fallback to tier-based defaults when console width unknown
        if num_periods < 4:
            return 50
        elif num_periods < 6:
            return 46
        else:
            return 42

    # Calculate available space for label column
    space_for_values = num_periods * value_column_width
    available_for_label = console_width - space_for_values - table_overhead

    # Clamp to min/max bounds
    return max(min_label_width, min(max_label_width, available_for_label))


# Define which statements accept linked concepts from which source statements
# Key = target statement, Value = set of source statements that can flow into it
# Flow direction: Income/Balance -> CashFlow/Equity/Comprehensive (not reverse)
_ACCEPTS_LINKED_FROM = {
    'CashFlowStatement': {'IncomeStatement', 'BalanceSheet'},
    'StatementOfEquity': {'IncomeStatement', 'BalanceSheet'},
    'ComprehensiveIncome': {'IncomeStatement'},
    # IncomeStatement and BalanceSheet don't accept linked concepts from other statements
    'IncomeStatement': set(),
    'BalanceSheet': set(),
}

# Income statement concept lists for deduplication and promotion
# Revenue concepts (in priority order - first found wins). The filed total,
# us-gaap:Revenues, comes before contract revenue, which can be one component of
# it: GM's face statement tags "Automotive" ($168.0B) as contract revenue and
# "Total net sales and revenue" ($185.0B) as Revenues. Contract revenue can also
# exceed the total (Williams: $14.9B vs $11.95B), so the larger figure is not the
# answer either. Financials.get_revenue() settled the same order in gh #1294;
# this list disagreeing with it is why the two paths reported different revenue
# for the same filing (edgartools-jrqvs).
_REVENUE_CONCEPTS = [
    'Revenues',
    'RevenueFromContractWithCustomerExcludingAssessedTax',
    'SalesRevenueNet',
    'Revenue',
]

# Cost concepts for deduplication (in priority order - first found wins)
_COST_CONCEPTS = [
    'CostOfGoodsAndServicesSold',
    'CostOfRevenue',
]

# EPS concepts (deduplicated together, don't need the abstract parent)
_EPS_CONCEPTS = [
    'EarningsPerShareBasic',
    'EarningsPerShareDiluted'
]

# Profit concepts to promote (no deduplication needed)
_PROFIT_CONCEPTS = [
    'GrossProfit',
    'OperatingIncomeLoss',
    'ProfitLoss',
    'NetIncomeLoss',
]

# Periods a 10-K or 10-Q reports in; DEF 14A pay-versus-performance facts carry none.
_REPORTED_FISCAL_PERIODS = {'FY', 'Q1', 'Q2', 'Q3', 'Q4'}


def _local_name(concept: str) -> str:
    return concept.split(':')[-1]


def _with_profit_loss_fallback(stmt_facts: List['FinancialFact'],
                               facts: List['FinancialFact']) -> List['FinancialFact']:
    """Add ProfitLoss to an income statement for periods it has no net income for.

    Some filers (Mastercard among them) tag the income statement's net income line
    as us-gaap:ProfitLoss, net income including the noncontrolling interest, and
    never as NetIncomeLoss. The learned mappings place ProfitLoss on the cash flow
    statement, which does not feed the income statement, so those facts were
    dropped and the only net income row left was the noncontrolling interest's
    (GH #1823). ProfitLoss is added only for a period the statement already has
    and that has no reported NetIncomeLoss, so a filer that tags both keeps one
    net income row per period.
    """
    def period(fact):
        return fact.period_start, fact.period_end

    statement_periods = {period(f) for f in stmt_facts}
    with_net_income = {
        period(f) for f in stmt_facts
        if _local_name(f.concept) == 'NetIncomeLoss' and f.fiscal_period in _REPORTED_FISCAL_PERIODS
    }
    included = {id(f) for f in stmt_facts}
    fallback = [
        f for f in facts
        if _local_name(f.concept) == 'ProfitLoss'
        and id(f) not in included
        and period(f) in statement_periods
        and period(f) not in with_net_income
    ]
    return stmt_facts + fallback if fallback else stmt_facts


def _fact_belongs_to_statement(fact: 'FinancialFact', target_stmt_type: str) -> bool:
    """
    Check if a fact belongs to a statement type (primary or linked).

    A fact belongs to a statement if:
    1. It's primarily assigned to that statement, OR
    2. The concept appears in that statement via linkages AND the primary
       statement flows into the target (e.g., Income -> CashFlow)

    Args:
        fact: The financial fact to check
        target_stmt_type: Target statement type (e.g., 'IncomeStatement', 'CashFlow')

    Returns:
        True if the fact belongs to the target statement
    """
    # Normalize statement type names
    normalized_target = target_stmt_type
    if target_stmt_type == 'CashFlow':
        normalized_target = 'CashFlowStatement'

    # Check primary assignment - always include
    if fact.statement_type == normalized_target:
        return True
    if target_stmt_type == 'CashFlow' and fact.statement_type == 'CashFlowStatement':
        return True

    # Check if concept appears in this statement via linkages
    concept = fact.concept
    if ':' in concept:
        concept = concept.split(':')[-1]

    all_statements = get_all_statements_for_concept(concept)
    if normalized_target not in all_statements:
        return False

    # Only include if concept's primary statement flows into target
    primary = get_primary_statement(concept)
    accepted_sources = _ACCEPTS_LINKED_FROM.get(normalized_target, set())
    return primary in accepted_sources


@dataclass
class MultiPeriodStatement:
    """
    A financial statement showing multiple periods with hierarchical structure.

    Combines the best of both worlds:
    - Multiple periods side-by-side (like current pivot tables)
    - Hierarchical organization (from StructuredStatement)
    - Learned concept mappings for better coverage
    """

    statement_type: str
    periods: List[str]  # Period labels like ["Q1 2024", "Q2 2024"]

    # Hierarchical items with multi-period values
    items: List['MultiPeriodItem']

    # Metadata
    company_name: Optional[str] = None
    ticker: Optional[str] = None
    cik: Optional[str] = None
    canonical_coverage: float = 0.0

    # Display format control
    concise_format: bool = False  # If True, display as $1.0B, if False display as $1,000,000,000

    def __rich__(self):
        """Create a rich representation with multiple periods."""
        # Get styles from the unified design language
        styles = get_statement_styles()

        # Statement type mapping
        statement_names = {
            'IncomeStatement': 'Income Statement',
            'BalanceSheet': 'Balance Sheet',
            'CashFlow': 'Cash Flow Statement'
        }

        # Build centered header like actual SEC filings:
        # Line 1: Company name (ticker) (bold)
        # Line 2: Statement name (bold)
        # Line 3: Period range (dim)
        statement_display = statement_names.get(self.statement_type, self.statement_type)
        period_range = f"{self.periods[-1]} to {self.periods[0]}" if len(self.periods) > 1 else self.periods[0] if self.periods else ""

        header_lines = []
        if self.company_name:
            company_line = Text(self.company_name.upper(), style=styles["header"]["company_name"])
            if self.ticker:
                company_line.append("  ")
                company_line.append(f" {self.ticker.upper()} ", style=styles["header"]["ticker_badge"])
            header_lines.append(company_line)
        header_lines.append(Text(statement_display.upper(), style=styles["header"]["statement_title"]))
        if period_range:
            header_lines.append(Text(period_range, style="dim"))

        title = Text("\n").join(header_lines)

        # Build footer with source and units note
        footer_parts = [
            ("Source: ", styles["metadata"]["source"]),
            ("EntityFacts", styles["metadata"]["source_entity_facts"]),
            ("  ", ""),
            (SYMBOLS["bullet"], styles["structure"]["separator"]),
            ("  ", ""),
            ("Amounts in USD", styles["metadata"]["units"]),
        ]
        footer = Text.assemble(*footer_parts)

        # Main table with multiple period columns
        stmt_table = Table(
            box=box.SIMPLE,
            show_header=True,
            padding=(0, 1),
        )

        # Add concept column with dynamic width based on terminal size and number of periods
        import shutil
        terminal_width = shutil.get_terminal_size().columns
        label_width = _calculate_label_width(len(self.periods), terminal_width)
        stmt_table.add_column("", style="", width=label_width, no_wrap=False)

        # Add period columns with minimum width for values like "$138.6B"
        for period in self.periods:
            stmt_table.add_column(period, justify="right", style="bold", min_width=10)

        def add_item_to_table(item: 'MultiPeriodItem', depth: int = 0):
            """Add an item row to the table."""
            # Skip top-level statement abstract headers (e.g., "Income Statement [Abstract]")
            skip_render = _is_statement_abstract(item.label, depth)

            if not skip_render:
                indent = "  " * depth
                row = []
                label = _clean_label(item.label)

                # Concept label with semantic styles
                if item.is_abstract:
                    row.append(Text(f"{indent}{label}", style=styles["row"]["abstract"]))
                elif item.is_total:
                    row.append(Text(f"{indent}{label}", style=styles["row"]["total"]))
                else:
                    # Check if this is a key financial item that should always be prominent
                    important_keywords = [
                        'Total Revenue', 'Revenue', 'Net Sales', 'Total Net Sales',
                        'Operating Income', 'Operating Income (Loss)', 'Operating Profit',
                        'Net Income', 'Net Income (Loss)', 'Net Earnings',
                        'Gross Profit', 'Gross Margin',
                        'Cost of Revenue', 'Cost of Goods Sold',
                        'Operating Expenses', 'Total Operating Expenses',
                        'Earnings Per Share', 'EPS'
                    ]

                    is_important = any(kw in label for kw in important_keywords)

                    # Don't mark important items as low confidence even if score is low
                    if is_important:
                        style = styles["row"]["total"]  # Use bold styling for important items
                        confidence_marker = ""
                    else:
                        style = styles["row"]["low_confidence"] if item.confidence < 0.8 else styles["row"]["item"]
                        confidence_marker = f" {SYMBOLS['low_confidence']}" if item.confidence < 0.8 else ""

                    row.append(Text(f"{indent}{label}{confidence_marker}", style=style))

                # Period values with semantic value styles
                # Always use concise format for display (e.g., $416B vs $416,161,000,000)
                for period in self.periods:
                    value_str = item.get_display_value(period, concise_format=True)
                    if value_str and value_str != "-":
                        # Color code values
                        value = item.values.get(period)
                        if value and isinstance(value, (int, float)):
                            value_style = styles["value"]["negative"] if value < 0 else styles["value"]["positive"]
                        else:
                            value_style = styles["value"]["default"]

                        if item.is_total:
                            # Combine total style with value color if present
                            total_style = styles["value"]["total"]
                            if value_style:
                                total_style = f"{total_style} {value_style}"
                            row.append(Text(value_str, style=total_style))
                        else:
                            row.append(Text(value_str, style=value_style))
                    else:
                        row.append(Text("", style=styles["value"]["empty"]))

                stmt_table.add_row(*row)

            # Add children (process even if we skipped rendering this item)
            child_depth = depth if skip_render else depth + 1
            for child in item.children:
                if child_depth < 3:
                    add_item_to_table(child, child_depth)

        # Add all items
        for item in self.items:
            add_item_to_table(item)

        # Combine content with title inside for proper multi-line rendering
        # Header is centered like actual SEC filings
        from rich.align import Align
        content = Group(
            Align.center(title),
            stmt_table
        )

        return Panel(
            content,
            subtitle=footer,
            subtitle_align="left",
            border_style=styles["structure"]["border"],
            box=box.SIMPLE,
            padding=(0, 1),
            expand=False,
        )

    def to_dataframe(self) -> pd.DataFrame:
        """
        Convert the multi-period statement to a DataFrame.

        Returns:
            DataFrame with concepts as rows and periods as columns
        """
        data = []

        def collect_items(item: 'MultiPeriodItem', depth: int = 0):
            """Recursively collect items into flat structure."""
            skip_item = _is_statement_abstract(item.label, depth)

            if not skip_item:
                row = {
                    'concept': item.concept,
                    'label': _clean_label(item.label),
                    'depth': depth,
                    'is_abstract': item.is_abstract,
                    'is_total': item.is_total,
                    'section': item.section,
                    'confidence': item.confidence
                }

                # Add period values
                for period in self.periods:
                    row[period] = item.values.get(period)

                data.append(row)

            # Process children (adjust depth if we skipped the abstract)
            child_depth = depth if skip_item else depth + 1
            for child in item.children:
                collect_items(child, child_depth)

        # Collect all items
        for item in self.items:
            collect_items(item)

        # Create DataFrame
        df = pd.DataFrame(data)

        # Set concept as index
        if not df.empty:
            df = df.set_index('concept')

        return df

    def to_llm_context(self,
                       include_metadata: bool = True,
                       include_hierarchy: bool = False,
                       flatten_values: bool = True) -> Dict[str, Any]:
        """
        Generate structured context optimized for LLM consumption.

        This method creates a clean, structured representation of financial data
        that LLMs can easily parse and reason about, avoiding complex hierarchies
        and focusing on key-value pairs with clear semantics.

        Args:
            include_metadata: Include metadata about data quality and coverage
            include_hierarchy: Include parent-child relationships (default False for simplicity)
            flatten_values: Flatten multi-period values into period-prefixed keys (default True)

        Returns:
            Dictionary with structured financial data for LLM analysis

        Example Output:
            {
                "company": "Apple Inc.",
                "statement_type": "income_statement",
                "periods": ["FY 2024", "FY 2023"],
                "currency": "USD",
                "scale": "actual",
                "data": {
                    "revenue_fy2024": 391035000000,
                    "revenue_fy2023": 383285000000,
                    "net_income_fy2024": 93736000000,
                    ...
                },
                "key_metrics": {
                    "revenue_growth": 0.02,
                    "profit_margin_fy2024": 0.24,
                    ...
                },
                "metadata": {
                    "total_concepts": 173,
                    "coverage_ratio": 0.85,
                    ...
                }
            }
        """
        from datetime import datetime

        context = {
            "company": self.company_name or "Unknown",
            "cik": self.cik or "Unknown",
            "statement_type": self._get_statement_type_name(),
            "periods": self.periods,
            "currency": "USD",  # Default, could be enhanced
            "scale": "actual",  # Values are in actual amounts
            "generated_at": datetime.now().isoformat()
        }

        # Prepare main data section
        data = {}
        hierarchical_data = [] if include_hierarchy else None

        def process_item(item: 'MultiPeriodItem', parent_path: str = ""):
            """Process an item and its children."""
            # Skip abstract items unless they have values
            if item.is_abstract and not any(v is not None for v in item.values.values()):
                # Still process children
                for child in item.children:
                    process_item(child, parent_path)
                return

            # Create a clean concept key (lowercase, underscored)
            concept_key = self._create_llm_key(item.concept)

            if flatten_values:
                # Create period-specific keys
                for period in self.periods:
                    value = item.values.get(period)
                    if value is not None:
                        # Create period suffix
                        period_key = period.lower().replace(' ', '_').replace('-', '_')
                        full_key = f"{concept_key}_{period_key}"
                        data[full_key] = value

                        # Also store with label for better readability
                        label_key = f"{self._create_llm_key(item.label)}_{period_key}"
                        if label_key != full_key and label_key not in data:
                            data[label_key] = value
            else:
                # Store as nested structure
                if any(v is not None for v in item.values.values()):
                    data[concept_key] = {
                        "label": item.label,
                        "values": {p: v for p, v in item.values.items() if v is not None},
                        "is_total": item.is_total
                    }

            # Add to hierarchical data if requested
            if include_hierarchy and hierarchical_data is not None:
                hierarchical_data.append({
                    "concept": item.concept,
                    "label": item.label,
                    "parent": parent_path or None,
                    "depth": item.depth,
                    "is_total": item.is_total,
                    "values": {p: v for p, v in item.values.items() if v is not None}
                })

            # Process children
            current_path = f"{parent_path}/{item.concept}" if parent_path else item.concept
            for child in item.children:
                process_item(child, current_path)

        # Process all top-level items
        for item in self.items:
            process_item(item)

        context["data"] = data

        if include_hierarchy and hierarchical_data:
            context["hierarchy"] = hierarchical_data

        # Calculate key metrics and ratios
        key_metrics = self._calculate_key_metrics(data)
        if key_metrics:
            context["key_metrics"] = key_metrics

        # Add metadata if requested
        if include_metadata:
            metadata = {
                "total_concepts": len([i for i in self._flatten_items() if not i.is_abstract]),
                "total_values": sum(1 for v in data.values() if v is not None),
                "periods_count": len(self.periods),
                "has_comparisons": len(self.periods) > 1,
                "coverage_ratio": self.coverage if hasattr(self, 'coverage') else None
            }

            # Add data quality indicators
            quality_indicators = []
            if metadata["total_concepts"] > 100:
                quality_indicators.append("comprehensive")
            elif metadata["total_concepts"] > 50:
                quality_indicators.append("detailed")
            else:
                quality_indicators.append("basic")

            if metadata["has_comparisons"]:
                quality_indicators.append("comparable")

            metadata["quality_indicators"] = quality_indicators
            context["metadata"] = metadata

        return context

    def _get_statement_type_name(self) -> str:
        """Get clean statement type name for LLM context."""
        type_map = {
            "IncomeStatement": "income_statement",
            "BalanceSheet": "balance_sheet",
            "CashFlow": "cash_flow",
            "CashFlowStatement": "cash_flow"
        }
        return type_map.get(self.statement_type, self.statement_type.lower())

    def _create_llm_key(self, text: str) -> str:
        """Create a clean key from concept or label text."""
        import re
        # Remove special characters and convert to snake_case
        text = re.sub(r'[^\w\s]', '', text)
        text = re.sub(r'\s+', '_', text.strip())
        return text.lower()

    def _flatten_items(self) -> List['MultiPeriodItem']:
        """Flatten all items into a single list."""
        result = []

        def collect(item: 'MultiPeriodItem'):
            result.append(item)
            for child in item.children:
                collect(child)

        for item in self.items:
            collect(item)

        return result

    def _calculate_key_metrics(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Calculate important financial metrics from the data."""
        metrics = {}

        # Try to calculate based on statement type
        if "income" in self.statement_type.lower():
            metrics.update(self._calculate_income_metrics(data))
        elif "balance" in self.statement_type.lower():
            metrics.update(self._calculate_balance_metrics(data))
        elif "cash" in self.statement_type.lower():
            metrics.update(self._calculate_cashflow_metrics(data))

        return metrics

    def _calculate_income_metrics(self, data: Dict[str, Any]) -> Dict[str, float]:
        """Calculate income statement metrics."""
        metrics = {}

        # Find revenue and net income for each period
        for period in self.periods:
            period_key = period.lower().replace(' ', '_').replace('-', '_')

            # Find revenue
            revenue_keys = [k for k in data.keys() if 'revenue' in k.lower() and period_key in k and 'total' in k.lower()]
            if not revenue_keys:
                revenue_keys = [k for k in data.keys() if 'revenue' in k.lower() and period_key in k]

            if revenue_keys:
                revenue = data[revenue_keys[0]]

                # Find net income
                income_keys = [k for k in data.keys() if 'net_income' in k.lower() and period_key in k]
                if income_keys:
                    net_income = data[income_keys[0]]
                    # Calculate profit margin
                    if revenue and revenue != 0:
                        metrics[f"profit_margin_{period_key}"] = round(net_income / revenue, 4)

                # Find operating income
                op_income_keys = [k for k in data.keys() if 'operating_income' in k.lower() and period_key in k]
                if op_income_keys:
                    op_income = data[op_income_keys[0]]
                    if revenue and revenue != 0:
                        metrics[f"operating_margin_{period_key}"] = round(op_income / revenue, 4)

        # Calculate growth rates if we have multiple periods
        if len(self.periods) >= 2:
            # Get the two most recent periods
            recent_period = self.periods[0].lower().replace(' ', '_').replace('-', '_')
            prior_period = self.periods[1].lower().replace(' ', '_').replace('-', '_')

            # Revenue growth
            recent_rev_keys = [k for k in data.keys() if 'revenue' in k.lower() and recent_period in k and 'total' in k.lower()]
            prior_rev_keys = [k for k in data.keys() if 'revenue' in k.lower() and prior_period in k and 'total' in k.lower()]

            if recent_rev_keys and prior_rev_keys:
                recent_rev = data[recent_rev_keys[0]]
                prior_rev = data[prior_rev_keys[0]]
                if prior_rev and prior_rev != 0:
                    metrics["revenue_growth_rate"] = round((recent_rev - prior_rev) / prior_rev, 4)

        return metrics

    def _calculate_balance_metrics(self, data: Dict[str, Any]) -> Dict[str, float]:
        """Calculate balance sheet metrics."""
        metrics = {}

        for period in self.periods:
            period_key = period.lower().replace(' ', '_').replace('-', '_')

            # Find key balance sheet items
            assets_keys = [k for k in data.keys() if 'total_assets' in k.lower() and period_key in k]
            liabilities_keys = [k for k in data.keys() if 'total_liabilities' in k.lower() and period_key in k]
            equity_keys = [k for k in data.keys() if 'stockholders_equity' in k.lower() and period_key in k]

            if assets_keys and liabilities_keys:
                assets = data[assets_keys[0]]
                liabilities = data[liabilities_keys[0]]

                # Debt to assets ratio
                if assets and assets != 0:
                    metrics[f"debt_to_assets_{period_key}"] = round(liabilities / assets, 4)

                # Equity ratio
                if equity_keys:
                    equity = data[equity_keys[0]]
                    if assets and assets != 0:
                        metrics[f"equity_ratio_{period_key}"] = round(equity / assets, 4)

        return metrics

    def _calculate_cashflow_metrics(self, data: Dict[str, Any]) -> Dict[str, float]:
        """Calculate cash flow metrics."""
        metrics = {}

        for period in self.periods:
            period_key = period.lower().replace(' ', '_').replace('-', '_')

            # Find operating cash flow
            ocf_keys = [k for k in data.keys() if 'operating_activities' in k.lower() and 'net_cash' in k.lower() and period_key in k]
            if ocf_keys:
                ocf = data[ocf_keys[0]]

                # Find capital expenditures
                capex_keys = [k for k in data.keys() if 'capital_expenditure' in k.lower() and period_key in k]
                if not capex_keys:
                    capex_keys = [k for k in data.keys() if 'property_plant_equipment' in k.lower() and 'acquire' in k.lower() and period_key in k]

                if capex_keys:
                    capex = abs(data[capex_keys[0]])  # Capex is usually negative
                    # Calculate free cash flow
                    metrics[f"free_cash_flow_{period_key}"] = ocf - capex

        return metrics

    def __iter__(self):
        """
        Iterate over all items in the statement (flat iteration).

        Yields items in display order (depth-first traversal).

        Example:
            for item in statement:
                print(f"{item.label}: {item.values}")
        """
        def traverse(item: 'MultiPeriodItem'):
            yield item
            for child in item.children:
                yield from traverse(child)

        for item in self.items:
            yield from traverse(item)

    def iter_hierarchy(self):
        """
        Iterate over items with hierarchy information.

        Yields tuples of (item, depth, parent) for each item.

        Example:
            for item, depth, parent in statement.iter_hierarchy():
                indent = "  " * depth
                print(f"{indent}{item.label}")
        """
        def traverse(item: 'MultiPeriodItem', depth: int = 0, parent: Optional['MultiPeriodItem'] = None):
            yield (item, depth, parent)
            for child in item.children:
                yield from traverse(child, depth + 1, item)

        for item in self.items:
            yield from traverse(item)

    def iter_with_values(self):
        """
        Iterate over items that have actual values (skip abstract/empty items).

        Yields only items with at least one non-None value.

        Example:
            for item in statement.iter_with_values():
                for period in statement.periods:
                    value = item.values.get(period)
                    if value:
                        print(f"{item.label} ({period}): ${value:,.0f}")
        """
        for item in self:
            if any(v is not None for v in item.values.values()):
                yield item

    def get_items_by_depth(self, max_depth: Optional[int] = None) -> List['MultiPeriodItem']:
        """
        Get all items up to a specified depth level.

        Args:
            max_depth: Maximum depth to include (None for all depths)

        Returns:
            List of items up to the specified depth

        Example:
            # Get only top-level and first-level items
            top_items = statement.get_items_by_depth(1)
        """
        result = []
        for item, depth, _ in self.iter_hierarchy():
            if max_depth is None or depth <= max_depth:
                result.append(item)
        return result

    def find_item(self, concept: Optional[str] = None, label: Optional[str] = None) -> Optional['MultiPeriodItem']:
        """
        Find a specific item by concept name or label.

        Args:
            concept: Concept name to search for (case-insensitive)
            label: Label text to search for (case-insensitive)

        Returns:
            First matching item or None if not found

        Example:
            revenue = statement.find_item(label="Total Revenue")
            if revenue:
                print(revenue.values)
        """
        if not concept and not label:
            return None

        for item in self:
            if concept and item.concept.lower() == concept.lower():
                return item
            if label and item.label.lower() == label.lower():
                return item
        return None

    def to_dict(self, include_empty: bool = False) -> Dict[str, Any]:
        """
        Convert statement to a simple dictionary structure for JSON serialization.

        Args:
            include_empty: Include items with no values

        Returns:
            Dictionary representation suitable for web APIs

        Example:
            data = statement.to_dict()
            json.dumps(data)  # Ready for web API response
        """
        def item_to_dict(item: 'MultiPeriodItem') -> Optional[Dict[str, Any]]:
            # Skip items with no values unless requested
            if not include_empty and not any(v is not None for v in item.values.values()):
                return None

            result = {
                'concept': item.concept,
                'label': item.label,
                'values': item.values,
                'is_abstract': item.is_abstract,
                'is_total': item.is_total,
                'depth': item.depth,
                'confidence': item.confidence
            }

            # Add children if they exist
            if item.children:
                children = []
                for child in item.children:
                    child_dict = item_to_dict(child)
                    if child_dict:
                        children.append(child_dict)
                if children:
                    result['children'] = children

            return result

        items_data = []
        for item in self.items:
            item_dict = item_to_dict(item)
            if item_dict:
                items_data.append(item_dict)

        return {
            'company': self.company_name,
            'cik': self.cik,
            'statement_type': self._get_statement_type_name(),
            'periods': self.periods,
            'items': items_data,
            'metadata': {
                'canonical_coverage': self.canonical_coverage,
                'total_items': len(list(self.iter_with_values())),
                'concise_format': self.concise_format
            }
        }

    def to_flat_list(self) -> List[Dict[str, Any]]:
        """
        Convert statement to a flat list of items for table rendering.

        Returns:
            List of dictionaries, each representing one row

        Example:
            rows = statement.to_flat_list()
            # Perfect for rendering in HTML tables or data grids
            for row in rows:
                print(f"{row['label']}: {row['values']}")
        """
        result = []

        for item, depth, parent in self.iter_hierarchy():
            # Skip empty abstract items
            if item.is_abstract and not any(v is not None for v in item.values.values()):
                continue

            row = {
                'concept': item.concept,
                'label': item.label,
                'depth': depth,
                'parent': parent.concept if parent else None,
                'is_abstract': item.is_abstract,
                'is_total': item.is_total,
                'confidence': item.confidence
            }

            # Add period values
            for period in self.periods:
                row[period] = item.values.get(period)
                # Also add formatted version
                row[f"{period}_formatted"] = item.get_display_value(period, self.concise_format)

            result.append(row)

        return result

    def get_period_comparison(self, period1: str, period2: str) -> List[Dict[str, Any]]:
        """
        Get comparison data between two periods.

        Args:
            period1: First period to compare
            period2: Second period to compare

        Returns:
            List of items with values, changes, and percentages

        Example:
            comparison = statement.get_period_comparison("FY 2024", "FY 2023")
            for item in comparison:
                if item['change_percent']:
                    print(f"{item['label']}: {item['change_percent']:.1%} change")
        """
        period1 = normalize_period_to_statement(period1)  # accept "2023-FY" too
        period2 = normalize_period_to_statement(period2)
        if period1 not in self.periods or period2 not in self.periods:
            raise ValueError(f"Periods must be in {self.periods}")

        result = []

        for item in self.iter_with_values():
            val1 = item.values.get(period1)
            val2 = item.values.get(period2)

            comparison = {
                'concept': item.concept,
                'label': item.label,
                'is_total': item.is_total,
                period1: val1,
                period2: val2,
                f"{period1}_formatted": item.get_display_value(period1, self.concise_format),
                f"{period2}_formatted": item.get_display_value(period2, self.concise_format)
            }

            # Calculate change if both values exist
            if val1 is not None and val2 is not None and val2 != 0:
                change = val1 - val2
                change_percent = change / abs(val2)
                comparison['change'] = change
                comparison['change_percent'] = change_percent
                comparison['change_formatted'] = f"${change:,.0f}" if abs(change) >= 1 else f"{change:.2f}"
            else:
                comparison['change'] = None
                comparison['change_percent'] = None
                comparison['change_formatted'] = None

            result.append(comparison)

        return result

    def _create_table(self, for_llm: bool = False) -> Table:
        """
        Create the statement table without Panel wrapper.

        Args:
            for_llm: If True, use minimal formatting for LLM consumption

        Returns:
            Rich Table object
        """
        # Get styles from unified design language
        styles = get_statement_styles()

        # Choose box style based on context
        box_style = box.MINIMAL if for_llm else box.SIMPLE

        # Main table with multiple period columns
        stmt_table = Table(
            box=box_style,
            show_header=True,
            padding=(0, 1),
            expand=True
        )

        # Add concept column
        stmt_table.add_column("", style="", ratio=2)

        # Add period columns
        for period in self.periods:
            stmt_table.add_column(period, justify="right", style="bold", ratio=1)

        def add_item_to_table(item: 'MultiPeriodItem', depth: int = 0):
            """Add an item row to the table."""
            # Skip top-level statement abstract headers (e.g., "Income Statement [Abstract]")
            skip_render = _is_statement_abstract(item.label, depth)

            if not skip_render:
                indent = "  " * depth
                row = []
                label = _clean_label(item.label)

                # Concept label
                if item.is_abstract:
                    row.append(Text(f"{indent}{label}", style=styles["row"]["abstract"]))
                elif item.is_total:
                    row.append(Text(f"{indent}{label}", style=styles["row"]["total"]))
                else:
                    # Check if this is a key financial item that should always be prominent
                    important_keywords = [
                        'Total Revenue', 'Revenue', 'Net Sales', 'Total Net Sales',
                        'Operating Income', 'Operating Income (Loss)', 'Operating Profit',
                        'Net Income', 'Net Income (Loss)', 'Net Earnings',
                        'Gross Profit', 'Gross Margin',
                        'Cost of Revenue', 'Cost of Goods Sold',
                        'Operating Expenses', 'Total Operating Expenses',
                        'Earnings Per Share', 'EPS'
                    ]

                    is_important = any(kw in label for kw in important_keywords)

                    # Don't mark important items as low confidence even if score is low
                    if is_important:
                        style = styles["row"]["total"]  # Use bold styling for important items
                        confidence_marker = ""
                    else:
                        style = styles["row"]["low_confidence"] if item.confidence < 0.8 else styles["row"]["item"]
                        confidence_marker = f" {SYMBOLS['low_confidence']}" if item.confidence < 0.8 else ""

                    row.append(Text(f"{indent}{label}{confidence_marker}", style=style))

                # Period values
                for period in self.periods:
                    value_str = item.get_display_value(period, concise_format=self.concise_format)
                    if value_str and value_str != "-":
                        # Color code values
                        value = item.values.get(period)
                        if value and isinstance(value, (int, float)):
                            value_style = styles["value"]["negative"] if value < 0 else styles["value"]["positive"]
                        else:
                            value_style = ""

                        if item.is_total:
                            # Combine total style with value color if present
                            total_style = styles["value"]["total"]
                            if value_style:
                                total_style = f"{total_style} {value_style}"
                            row.append(Text(value_str, style=total_style))
                        else:
                            row.append(Text(value_str, style=value_style))
                    else:
                        row.append("")

                stmt_table.add_row(*row)

            # Add children (process even if we skipped rendering this item)
            child_depth = depth if skip_render else depth + 1
            for child in item.children:
                if child_depth < 3:
                    add_item_to_table(child, child_depth)

        # Add all items
        for item in self.items:
            add_item_to_table(item)

        return stmt_table

    def to_llm_string(self) -> str:
        """
        Generate LLM-optimized string representation.

        Uses minimal formatting optimized for LLM consumption:
        - No Panel borders (saves ~200 characters)
        - Minimal table box style (saves ~100 characters per row)
        - No ANSI color codes (plain text)
        - Assumes concise_format is already set for number formatting
        - Omits separator lines after totals

        Returns:
            String representation optimized for LLM token usage
        """
        from io import StringIO

        from rich.console import Console

        buffer = StringIO()
        # Disable color/formatting codes for plain text output
        console = Console(
            file=buffer,
            force_terminal=False,  # No ANSI codes
            no_color=True,         # Plain text only
            width=120,
            legacy_windows=False
        )

        # Create table without Panel wrapper
        table = self._create_table(for_llm=True)
        console.print(table)

        output = buffer.getvalue()
        return output

    def __repr__(self) -> str:
        """String representation using rich formatting."""
        return repr_rich(self.__rich__())


@dataclass
class MultiPeriodItem:
    """An item in a multi-period statement with values for each period."""
    concept: str
    label: str
    values: Dict[str, Optional[float]]  # Period -> Value mapping

    # Hierarchy
    depth: int
    parent_concept: Optional[str]
    children: List['MultiPeriodItem'] = field(default_factory=list)

    # Metadata
    is_abstract: bool = False
    is_total: bool = False
    section: Optional[str] = None
    confidence: float = 1.0

    def get_display_value(self, period: str, concise_format: bool = False) -> str:
        """
        Get formatted value for a specific period.

        Args:
            period: The period to get value for
            concise_format: If True, use concise format ($1.0B), if False use full numbers with commas

        Returns:
            Formatted value string
        """
        period = normalize_period_to_statement(period)  # accept "2023-FY" too
        value = self.values.get(period)

        if value is not None:
            # What this line item IS decides how it formats. Both predicates live in
            # edgar.entity.unit_handling, shared with the TTM renderer -- they were
            # duplicated, and neither copy knew about share counts, so a count of
            # shares took the currency path (bead edgartools-djwu).
            from edgar.entity.unit_handling import (
                format_share_count,
                is_per_share_label,
                is_share_count_label,
            )

            if is_per_share_label(self.concept, self.label):
                # Format per-share amounts with 2 decimal places, no dollar sign
                return f"{value:.2f}"
            elif is_share_count_label(self.concept, self.label):
                # A count of shares is not an amount of money.
                return format_share_count(value)
            elif concise_format:
                # Use concise format ($1.0B, $1.0M, etc.)
                if abs(value) >= 1_000_000_000:
                    return f"${value/1_000_000_000:.1f}B"
                elif abs(value) >= 1_000_000:
                    return f"${value/1_000_000:.1f}M"
                elif abs(value) >= 1_000:
                    return f"${value/1_000:.0f}K"
                else:
                    return f"${value:.0f}"
            else:
                # Use full number format with commas
                # Format as integer if whole number, otherwise with appropriate decimals
                if value == int(value):
                    return f"${int(value):,}"
                else:
                    # Use appropriate decimal places based on magnitude
                    if abs(value) >= 1:
                        return f"${value:,.0f}"
                    else:
                        return f"${value:.2f}"
        elif self.is_abstract:
            return ""
        else:
            return "-"


def validate_fiscal_year_period_end(fiscal_year: int,
                                    period_end: date,
                                    fiscal_year_end_month: int = 12) -> bool:
    """
    Validate that fiscal_year is reasonable given period_end and the company's FYE.

    This handles SEC Facts API data quality issues where comparative periods
    are mislabeled with incorrect fiscal_year values (Issue #452), and where
    forward-looking schedule disclosures (e.g., expected amortization) are
    tagged with future end dates inconsistent with their fiscal_year (Issue #781).

    For non-calendar fiscal year-end companies, the SEC's ``fiscal_year`` is
    forward-looking — Q1/Q2/Q3 of fiscal year N end in calendar year N-1 (Issue #779).
    The validator must therefore know the company's FYE month to compute the
    expected fiscal year correctly. Without this, non-calendar FYE companies
    (e.g., ADSK, WMT, NVDA, MSFT) had their early-quarter facts incorrectly
    rejected as "comparative period" data.

    Args:
        fiscal_year: The fiscal year from the fact
        period_end: The period end date
        fiscal_year_end_month: Company's fiscal year end month (1-12, default 12)

    Returns:
        True if the fiscal_year/period_end combination is valid, False otherwise

    Examples:
        >>> # Calendar-year-end company (default FYE=12)
        >>> validate_fiscal_year_period_end(2023, date(2023, 6, 30))
        True
        >>> validate_fiscal_year_period_end(2025, date(2023, 6, 30))
        False

        >>> # 52/53-week calendar — early January period
        >>> validate_fiscal_year_period_end(2022, date(2023, 1, 1))
        True
        >>> validate_fiscal_year_period_end(2024, date(2023, 1, 1))
        False

        >>> # Late December period — year-end shift tolerance
        >>> validate_fiscal_year_period_end(2023, date(2023, 12, 31))
        True
        >>> validate_fiscal_year_period_end(2024, date(2023, 12, 31))
        True

        >>> # Autodesk (Jan 31 FYE): Q1 FY2026 ends Apr 30, 2025
        >>> validate_fiscal_year_period_end(2026, date(2025, 4, 30), 1)
        True
        >>> # MSFT (Jun 30 FYE): Q1 FY2025 ends Sep 30, 2024
        >>> validate_fiscal_year_period_end(2025, date(2024, 9, 30), 6)
        True
        >>> # AAPL (Sep 30 FYE): Q1 FY2025 ends Dec 28, 2024
        >>> validate_fiscal_year_period_end(2025, date(2024, 12, 28), 9)
        True

        >>> # Schedule fact for Dec FYE company — fy=2021 paired with end=2027 (Issue #781)
        >>> validate_fiscal_year_period_end(2021, date(2027, 6, 30), 12)
        False
    """
    expected_fy = calculate_fiscal_year_for_label(period_end, fiscal_year_end_month)
    year_diff = fiscal_year - expected_fy

    # 52/53-week calendar edge cases: periods ending in early January or late December
    # may belong to either fy=expected or fy=expected+1 (year-end shifts, fiscal week 53)
    if (period_end.month == 1 and period_end.day <= 7) or \
       (period_end.month == 12 and period_end.day >= 25):
        return year_diff in (0, 1)

    return year_diff == 0


def validate_quarterly_period_end(fiscal_period: str,
                                  period_end: date,
                                  fiscal_year_end_month: int = 12) -> bool:
    """
    Validate that period_end matches the expected month for the fiscal_period.

    This filters out comparative period data that's mislabeled with incorrect
    fiscal_period values in the SEC Facts API.

    Args:
        fiscal_period: The fiscal period (Q1, Q2, Q3, Q4, FY)
        period_end: The period end date
        fiscal_year_end_month: Company's fiscal year end month (default: 12)

    Returns:
        True if period_end matches expected month for fiscal_period

    Examples:
        >>> # Apple (fiscal year ends in September, month 9)
        >>> validate_quarterly_period_end('Q3', date(2025, 6, 28), 9)
        True  # Q3 should end in June (3 months before Sept)

        >>> validate_quarterly_period_end('Q3', date(2024, 9, 28), 9)
        False  # This is Q4, not Q3
    """
    if fiscal_period == 'FY':
        # FY should match fiscal year end month
        return period_end.month == fiscal_year_end_month

    # Calculate expected month for each quarter based on fiscal year end
    # Q4 ends in fiscal year end month
    # Q3 ends 3 months before that
    # Q2 ends 6 months before that
    # Q1 ends 9 months before that

    quarter_offsets = {
        'Q1': -9,  # 9 months before fiscal year end
        'Q2': -6,  # 6 months before fiscal year end
        'Q3': -3,  # 3 months before fiscal year end
        'Q4': 0    # Fiscal year end month
    }

    if fiscal_period not in quarter_offsets:
        return False

    # Calculate expected month
    offset = quarter_offsets[fiscal_period]
    expected_month = fiscal_year_end_month + offset

    # Handle month wrapping
    if expected_month <= 0:
        expected_month += 12
    elif expected_month > 12:
        expected_month -= 12

    # Allow ±1 month flexibility for 52/53-week calendars
    month_diff = abs(period_end.month - expected_month)

    # Handle wrap-around (e.g., month 12 vs month 1 is only 1 month apart)
    if month_diff > 6:
        month_diff = 12 - month_diff

    return month_diff <= 1


def detect_fiscal_year_end(facts: List[FinancialFact]) -> int:
    """
    Detect company's fiscal year end month from FY period_end dates.

    Returns:
        Most common month from FY period_end dates (default: 12)
    """
    from collections import Counter

    # Get all FY facts with period_end
    fy_facts = [f for f in facts if f.fiscal_period == 'FY' and f.period_end]

    if not fy_facts:
        return 12  # Default to December

    # Most common year-end month. A year end in the first week of a month is the
    # previous month's 52/53-week year drifting over (DNUT, SFM: 2023-01-01 is a
    # December year), so it counts as that month (GH #1802).
    months = [fiscal_year_end_month(f.period_end.month, f.period_end.day) for f in fy_facts]
    most_common = Counter(months).most_common(1)

    return most_common[0][0] if most_common else 12


@dataclass(frozen=True)
class FiscalYearEnds:
    """A company's fiscal year-end month over time.

    Most companies keep one year end, and then this holds the single month
    `detect_fiscal_year_end` returns. A company that changes its year end has one
    entry per calendar, each with the first day its fiscal years start: L3Harris
    ran June years until 2019 and December years from 2020-01-04 (GH #2107).
    """
    changes: Tuple[Tuple[date, int], ...]  # (first day in force, month), ascending

    @property
    def current(self) -> int:
        """The month in force now."""
        return self.changes[-1][1]

    def month_for(self, period_end: date) -> int:
        """The year-end month of the fiscal year a period ending on `period_end` belongs to."""
        from bisect import bisect_right
        index = bisect_right([start for start, _ in self.changes], period_end) - 1
        return self.changes[max(index, 0)][1]

    def label_year(self, period_end: date) -> int:
        """The fiscal year to label a period ending on `period_end` with."""
        return calculate_fiscal_year_for_label(period_end, self.month_for(period_end))


def detect_fiscal_year_ends(facts: List[FinancialFact]) -> FiscalYearEnds:
    """Detect a company's fiscal year-end month over time from its annual facts.

    Counting the most common year-end month, as `detect_fiscal_year_end` does,
    picks the old month for a company that changed its year end, because its
    older years outnumber the newer ones, and every period on the new calendar is
    then labelled with the wrong fiscal year (GH #2107).

    A change is recognized only from original full-year 10-K periods: 350-380 days
    (52/53-week years included) and filed within 120 days of the year end, so a
    re-filed comparative or a short transition period is not taken as a year.
    The month changes where a year starts with a different month than the one
    before it, and the new month applies from that year's first day. Two annual
    periods that overlap across a change, or a calendar that switches back, are
    not clear evidence of a change, and the single most common month is kept.
    """
    annual_spans = set()
    for fact in facts:
        start, end, filed = fact.period_start, fact.period_end, fact.filing_date
        if fact.form_type != "10-K" or fact.fiscal_period != "FY" or fact.is_dimensioned:
            continue
        if not (start and end and filed):
            continue
        if 350 <= (end - start).days <= 380 and 0 <= (filed - end).days <= 120:
            annual_spans.add((start, end))

    changes: List[Tuple[date, int]] = []
    previous_end = date.min
    for start, end in sorted(annual_spans):
        month = fiscal_year_end_month(end.month, end.day)
        if not changes or month != changes[-1][1]:
            if start <= previous_end or any(month == m for _, m in changes):
                return FiscalYearEnds(((date.min, detect_fiscal_year_end(facts)),))
            changes.append((start, month))
        previous_end = max(previous_end, end)

    if len(changes) < 2:
        return FiscalYearEnds(((date.min, detect_fiscal_year_end(facts)),))
    # Periods before the first full year seen belong to the first calendar
    return FiscalYearEnds(((date.min, changes[0][1]), *changes[1:]))


def _transition_spans(facts: List[FinancialFact],
                      fiscal_year_ends: FiscalYearEnds) -> List[Tuple[date, date]]:
    """Return the transition periods that bridge a company's year-end changes.

    A quarter inside a transition period is a stub, not a regular quarter on
    either calendar (GH #2107). A span counts only when an original 10-KT
    covers the whole gap: it starts the day after an annual 10-K year end and
    ends the day before the new calendar starts. A short fact in a regular
    10-K does not establish a transition period.
    """
    change_starts = {start for start, _ in fiscal_year_ends.changes[1:]}
    if not change_starts:
        return []

    annual_ends = set()
    transition_spans = set()
    for fact in facts:
        start, end, filed = fact.period_start, fact.period_end, fact.filing_date
        if fact.form_type not in ("10-K", "10-KT") or fact.fiscal_period != "FY" or fact.is_dimensioned:
            continue
        if not (start and end and filed) or not 0 <= (filed - end).days <= 120:
            continue
        span_days = (end - start).days
        if fact.form_type == "10-K" and 350 <= span_days <= 380:
            annual_ends.add(end)
        elif fact.form_type == "10-KT" and 0 < span_days < 350:
            transition_spans.add((start, end))

    return sorted(
        (start, end) for start, end in transition_spans
        if end + timedelta(days=1) in change_starts and start - timedelta(days=1) in annual_ends
    )



def is_forward_looking_schedule(fiscal_year: Optional[int],
                               period_end: Optional[date],
                               fiscal_year_end_month: int = 12,
                               filing_date: Optional[date] = None) -> bool:
    """Is this fact a forward-looking schedule disclosure rather than reported data?

    `validate_fiscal_year_period_end` answers "does this fiscal_year label agree
    with this period_end", which two very different populations both fail:

    * **Forward-looking schedules** (Issue #781) -- expected amortization and the
      like, tagged with the filing's fiscal year but a period_end years ahead of
      it. These are not reported results and must not feed quarter derivation.
    * **Comparative re-filings** -- ordinary reported facts that the SEC tags with
      the FILING's fiscal year, so a real 2021 quarter re-filed in a 2023 10-K
      carries fy=2023. These are the same values the original filing reported.

    Only the first should be excluded, and the two are told apart by the direction
    of the disagreement: a schedule's period runs ahead of its label, a
    comparative's label runs ahead of its period. Rejecting both -- which is what
    using the validator as an admission gate does -- discarded 4,093 of the 4,099
    facts it excluded from the Snowflake ledger, including the six-month YTD figure
    that discrete-quarter derivation subtracts from (GH #1180).

    A filer can name the year by its start rather than its end (GH #2316).
    A period already completed when the fact was filed is historical even
    when its calculated year is ahead of the filing's label.
    """
    if fiscal_year is None or period_end is None:
        return False
    if filing_date is not None and period_end <= filing_date:
        return False
    if validate_fiscal_year_period_end(fiscal_year, period_end, fiscal_year_end_month):
        return False
    return fiscal_year < calculate_fiscal_year_for_label(period_end, fiscal_year_end_month)


class EnhancedStatementBuilder:
    """
    Builds multi-period statements with hierarchical structure using learned mappings.
    """

    # Essential concepts that should always be shown if they have data
    ESSENTIAL_CONCEPTS = {
        'BalanceSheet': {
            # Working Capital
            'AccountsReceivable', 'AccountsReceivableNetCurrent',
            'Inventory', 'InventoryNet',
            'AccountsPayable', 'AccountsPayableCurrent',
            # Debt
            'LongTermDebt', 'LongTermDebtNoncurrent', 'LongTermDebtCurrent',
            'ShortTermDebt', 'ShortTermBorrowings',
            # Equity
            'CommonStockSharesOutstanding', 'CommonStockValue',
            'RetainedEarningsAccumulatedDeficit',
            # Other important
            'IntangibleAssetsNetExcludingGoodwill', 'Goodwill',
            'DeferredRevenueCurrent', 'DeferredRevenueNoncurrent',
            'PropertyPlantAndEquipmentNet'
        },
        'IncomeStatement': {
            'CostOfRevenue', 'CostOfGoodsAndServicesSold', 'GrossProfit',
            'ResearchAndDevelopmentExpense', 'SellingGeneralAndAdministrativeExpense',
            'InterestExpense', 'InterestIncome', 'OtherNonoperatingIncomeExpense'
        },
        'CashFlowStatement': {
            # Key adjustments
            'DepreciationDepletionAndAmortization', 'DepreciationAndAmortization',
            # Investment activities
            'CapitalExpendituresIncurredButNotYetPaid', 'PaymentsToAcquirePropertyPlantAndEquipment',
            'PaymentsToAcquireBusinessesNetOfCashAcquired', 'BusinessAcquisitionsNetOfCashAcquired',
            # Financing activities
            'DividendsPaid', 'PaymentsOfDividends', 'PaymentsOfDividendsCommonStock',
            'PaymentsForRepurchaseOfCommonStock', 'PaymentsForRepurchaseOfEquity',
            'ProceedsFromIssuanceOfLongTermDebt', 'RepaymentsOfLongTermDebt',
            # Working capital changes
            'IncreaseDecreaseInAccountsReceivable', 'IncreaseDecreaseInInventories',
            'IncreaseDecreaseInAccountsPayable'
        }
    }

    # Common concept name variations that should be normalized
    CONCEPT_NORMALIZATIONS = {
        # Cost concepts
        'CostOfGoodsAndServicesSold': 'CostOfRevenue',
        'CostOfGoodsSold': 'CostOfRevenue',
        'CostOfSales': 'CostOfRevenue',
        # Receivables
        'AccountsReceivableNetCurrent': 'AccountsReceivable',
        'AccountsReceivableNet': 'AccountsReceivable',
        # Payables
        'AccountsPayableCurrent': 'AccountsPayable',
        # Inventory
        'InventoryNet': 'Inventory',
        # Debt concepts
        'LongTermDebtNoncurrent': 'LongTermDebt',
        'LongTermDebtAndCapitalLeaseObligations': 'LongTermDebt',
        'ShortTermBorrowings': 'ShortTermDebt',
        # Depreciation concepts
        'DepreciationDepletionAndAmortization': 'DepreciationAndAmortization',
        # Some filers tag their primary cash-flow D&A line as
        # OtherDepreciationAndAmortization instead of the common
        # DepreciationDepletionAndAmortization (e.g. MRVL, AMD, WDAY — GH #839).
        # Fold it into the canonical D&A concept so it populates the standard
        # "Depreciation and amortization" line rather than a stray orphan row.
        'OtherDepreciationAndAmortization': 'DepreciationAndAmortization',
        # Capital expenditure concepts
        'PaymentsToAcquirePropertyPlantAndEquipment': 'CapitalExpenditures',
        'CapitalExpendituresIncurredButNotYetPaid': 'CapitalExpenditures',
        # Dividend concepts
        'PaymentsOfDividends': 'DividendsPaid',
        'PaymentsForDividends': 'DividendsPaid',
        'PaymentsOfDividendsCommonStock': 'DividendsPaid',
        # IFRS: cash dividends to the parent's shareholders are the common-stock
        # dividends line; dividends to non-controlling interests keep their own
        # row (GH #1679)
        'DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities': 'DividendsPaid',
        # Share repurchase
        'PaymentsForRepurchaseOfEquity': 'PaymentsForRepurchaseOfCommonStock'
    }

    # Balance-sheet 'Net' concepts that can be reconstructed from component
    # concepts when a filer stops reporting the standard net tag directly. Some
    # filers drop a us-gaap net concept and present the line only under a
    # company-specific extension tag, which the SEC companyfacts API (this path's
    # data source) does not expose — so the standardized statement silently loses
    # the row. Deriving from components the filer still reports restores a
    # standard, cross-company-comparable value. Every listed component (add and
    # subtract) must be present for a period or the derivation is skipped, so we
    # never show e.g. gross PP&E mislabelled as net. (GH #894)
    #
    # GE dropped us-gaap:PropertyPlantAndEquipmentNet after FY2020; Gross minus
    # AccumulatedDepreciation reconstructs its PP&E net. GE additionally folds
    # operating-lease ROU assets into its extension line, but that ROU asset is
    # its own standardized concept (OperatingLeaseRightOfUseAsset) and renders on
    # its own row, so the derived PP&E net stays a pure, comparable figure.
    DERIVED_BALANCE_CONCEPTS = {
        'PropertyPlantAndEquipmentNet': {
            'add': ('PropertyPlantAndEquipmentGross',),
            'subtract': ('AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment',),
        },
    }

    def __init__(self, sic_code: Optional[str] = None, ticker: Optional[str] = None):
        """
        Initialize the statement builder.

        Args:
            sic_code: Optional SIC code for industry-specific extensions.
                     If provided and matches a known industry, industry-specific
                     concepts will be merged into the virtual trees.
            ticker: Optional ticker symbol for industry lookup. Used for industries
                   like payment_networks where SIC codes don't map cleanly.
                   Ticker-based lookup takes priority over SIC-based lookup.
        """
        self.learned_mappings = load_learned_mappings()
        self.virtual_trees = load_virtual_trees()
        self.sic_code = sic_code
        self.ticker = ticker
        self.industry = None
        self.industry_extension = None

        # Load industry extension using ticker (for curated industries) or SIC code
        if ticker or sic_code:
            self.industry = get_industry(sic_code=sic_code, ticker=ticker)
            if self.industry:
                self.industry_extension = load_industry_extension(self.industry)
                if self.industry_extension:
                    log.debug(f"Loaded {self.industry} industry extension")

    def _apply_later_annual_reports(self,
                                    facts_for_period: List[FinancialFact],
                                    period_key: tuple,
                                    period_facts: Dict[tuple, List[FinancialFact]]) -> List[FinancialFact]:
        """Let a later annual filing's value for the same line replace the earlier one.

        The annual builder keeps one period key per fiscal year, normally the one
        whose SEC ``fiscal_year`` matches the year being shown. A later 10-K reports
        the same period as a comparative under its own ``fiscal_year``, so a
        restatement lands under a different key and was never shown (GH #2184).

        A fact from another FY key with the same period_end replaces a shown fact
        when it reports the same concept for the same dates and was filed later.
        Concepts must match exactly: normalized names would let LongTermDebt replace
        LongTermDebtNoncurrent. The one exception is a cost-of-sales line that was
        retagged (Kraft Heinz moved from CostOfGoodsSold to
        CostOfGoodsAndServicesSold), and only when both sides report a single
        cost-of-sales concept. Tesla reports a total and a component under two of
        them, and those must stay apart.

        Lines the later filing does not repeat keep their values, and concepts that
        only appear in the comparative are not added: a comparative often covers
        part of a statement and must not displace a full year.
        """
        _, _, period_end = period_key
        if not period_end or not facts_for_period:
            return facts_for_period

        cost_of_sales = {'CostOfGoodsSold', 'CostOfGoodsAndServicesSold', 'CostOfRevenue'}

        def concept_of(fact: FinancialFact) -> str:
            return fact.concept.split(':', 1)[-1]

        def dates_of(fact: FinancialFact) -> tuple:
            return fact.period_start, fact.period_end

        def filed_after(fact: FinancialFact, other: FinancialFact) -> bool:
            return (fact.filing_date or date.min) > (other.filing_date or date.min)

        # Latest comparative fact for each (concept, dates)
        latest: Dict[tuple, FinancialFact] = {}
        for other_key, other_facts in period_facts.items():
            if other_key == period_key or other_key[1] != 'FY' or other_key[2] != period_end:
                continue
            for fact in other_facts:
                key = (concept_of(fact), dates_of(fact))
                if key not in latest or filed_after(fact, latest[key]):
                    latest[key] = fact

        if not latest:
            return facts_for_period

        shown_costs = defaultdict(set)
        for fact in facts_for_period:
            if concept_of(fact) in cost_of_sales:
                shown_costs[dates_of(fact)].add(concept_of(fact))
        later_costs = defaultdict(list)
        for (concept, dates), fact in latest.items():
            if concept in cost_of_sales:
                later_costs[dates].append(fact)

        merged = []
        for fact in facts_for_period:
            concept, dates = concept_of(fact), dates_of(fact)
            later = latest.get((concept, dates))
            if (later is None and concept in cost_of_sales
                    and len(shown_costs[dates]) == 1 and len(later_costs[dates]) == 1):
                later = later_costs[dates][0]
            merged.append(later if later is not None and filed_after(later, fact) else fact)
        return merged

    def _normalize_concept(self, concept: str) -> str:
        """Normalize concept names for matching."""
        # Remove namespace prefix
        if ':' in concept:
            concept = concept.split(':')[-1]

        # Apply normalization mappings
        return self.CONCEPT_NORMALIZATIONS.get(concept, concept)

    def _inject_derived_balance_facts(self,
                                      facts: List[FinancialFact],
                                      period_facts_by_label: Dict[str, List[FinancialFact]],
                                      selected_period_info: List[Any],
                                      selected_periods: List[str],
                                      statement_type: str) -> None:
        """Synthesize standard 'Net' balance-sheet facts from component concepts.

        Some filers stop reporting a us-gaap 'Net' concept and present the line
        only under a company-specific extension tag, which the SEC companyfacts
        API (this path's data source) does not expose — so the standardized
        statement silently loses the row (GH #894). For each derived concept in
        ``DERIVED_BALANCE_CONCEPTS`` this reconstructs the value from component
        concepts the filer still reports, matching them to each displayed period
        by ``period_end`` (the balance date) rather than by fiscal tags, because
        the components often survive only as prior-year-end comparatives in later
        10-Qs (e.g. GE's PP&E Gross/AccumulatedDepreciation are tagged Q1–Q3 of
        the following fiscal year, never FY). Synthetic facts are appended in
        place to ``period_facts_by_label`` and carry the canonical concept name,
        so they render through the normal tree node. A period already carrying a
        real fact for the concept is left untouched, and every component must be
        present for the period or that period is skipped.
        """
        if statement_type not in ('BalanceSheet', 'balance_sheet'):
            return
        if not self.DERIVED_BALANCE_CONCEPTS:
            return

        def _strip(concept: str) -> str:
            return concept.split(':', 1)[-1] if ':' in concept else concept

        # Index each component concept's value by period_end, preferring the most
        # recently filed fact (consistent with the rest of this path's recency
        # preference, and picks up restated component balances).
        component_names: Set[str] = set()
        for rule in self.DERIVED_BALANCE_CONCEPTS.values():
            component_names.update(rule.get('add', ()))
            component_names.update(rule.get('subtract', ()))

        by_end: Dict[str, Dict[date, FinancialFact]] = {name: {} for name in component_names}
        for fact in facts:
            name = _strip(fact.concept)
            if name not in component_names or fact.period_end is None or fact.numeric_value is None:
                continue
            prior = by_end[name].get(fact.period_end)
            if prior is None or (fact.filing_date or date.min) >= (prior.filing_date or date.min):
                by_end[name][fact.period_end] = fact

        # Map each displayed period label to its period_end (pk[2]).
        label_to_end: Dict[str, date] = {}
        for i, (pk, _info) in enumerate(selected_period_info):
            if i < len(selected_periods) and pk[2] is not None:
                label_to_end[selected_periods[i]] = pk[2]

        for derived_concept, rule in self.DERIVED_BALANCE_CONCEPTS.items():
            for label, period_end in label_to_end.items():
                bucket = period_facts_by_label.get(label)
                if bucket is None:
                    continue
                # Leave periods that already report the concept directly untouched.
                if any(_strip(f.concept) == derived_concept for f in bucket):
                    continue

                total = 0.0
                base_fact: Optional[FinancialFact] = None
                complete = True
                for sign, comps in (('add', rule.get('add', ())), ('subtract', rule.get('subtract', ()))):
                    for comp in comps:
                        comp_fact = by_end.get(comp, {}).get(period_end)
                        if comp_fact is None or comp_fact.numeric_value is None:
                            complete = False
                            break
                        total += comp_fact.numeric_value if sign == 'add' else -comp_fact.numeric_value
                        if base_fact is None:
                            base_fact = comp_fact
                    if not complete:
                        break
                if not complete or base_fact is None:
                    continue

                node_label = self.virtual_trees.get('BalanceSheet', {}).get(
                    'nodes', {}).get(derived_concept, {}).get('label', derived_concept)
                synthetic = replace(
                    base_fact,
                    concept=derived_concept,
                    taxonomy='us-gaap',
                    label=node_label,
                    value=total,
                    numeric_value=total,
                    statement_type='BalanceSheet',
                    is_estimated=True,
                )
                bucket.append(synthetic)

    def _is_essential_concept(self, concept: str, statement_type: str) -> bool:
        """Check if concept is essential for this statement type."""
        essential = self.ESSENTIAL_CONCEPTS.get(statement_type, set())
        normalized = self._normalize_concept(concept)
        return normalized in essential or concept in essential

    def build_multi_period_statement(self,
                                    facts: List[FinancialFact],
                                    statement_type: str,
                                    periods: int = 4,
                                    annual: bool = True) -> MultiPeriodStatement:
        """
        Build a multi-period statement with hierarchical structure.

        Args:
            facts: List of all facts
            statement_type: Type of statement
            periods: Number of periods to include
            annual: Prefer annual periods over quarterly

        Returns:
            MultiPeriodStatement with hierarchical structure and multiple periods
        """
        # Filter facts by statement type (including multi-statement concepts from feeder statements)
        stmt_facts = [f for f in facts if _fact_belongs_to_statement(f, statement_type)]
        if statement_type == 'IncomeStatement':
            stmt_facts = _with_profit_loss_fallback(stmt_facts, facts)

        # Use the same logic as FactQuery.latest_periods for consistency
        # Group facts by unique periods and calculate period info
        # FIX: Use period_end as part of the key to keep all variations
        period_info = {}
        period_facts = defaultdict(list)

        for fact in stmt_facts:
            # Include period_end in the key to avoid losing different period_end variations
            period_key = (fact.fiscal_year, fact.fiscal_period, fact.period_end)
            # Make period label unique by including period_end when there are duplicates
            period_label = f"{fact.fiscal_period} {fact.fiscal_year}"

            # Store period metadata for each unique combination
            if period_key not in period_info:
                period_info[period_key] = {
                    'label': period_label,
                    'end_date': fact.period_end or date.max,
                    'is_annual': fact.fiscal_period == 'FY',
                    'filing_date': fact.filing_date or date.min,
                    'fiscal_year': fact.fiscal_year,
                    'fiscal_period': fact.fiscal_period
                }

            # Store facts by the unique period key instead of label
            period_facts[period_key].append(fact)

        # Create list of periods with their metadata
        period_list = []
        for period_key, info in period_info.items():
            period_list.append((period_key, info))

        # Detect fiscal year end month for label calculation (Issue #460)
        # This needs to be calculated before the annual/quarterly split so it's available for both paths
        fiscal_year_end_month = detect_fiscal_year_end(stmt_facts)

        if annual:
            # When annual=True, filter for TRUE annual periods using duration
            # Some facts are marked as FY but are actually quarterly (90 days vs 363+ days)
            true_annual_periods = []

            for pk, info in period_list:
                if not info['is_annual']:
                    continue

                # pk is now (fiscal_year, fiscal_period, period_end)
                fiscal_year = pk[0]
                period_end_date = pk[2]

                # Validate fiscal_year against period_end to filter out mislabeled comparative data
                # Issue #452: SEC Facts API has inconsistent fiscal_year values for comparatives
                if not period_end_date:
                    continue

                # Use strict validation to reject invalid fiscal_year/period_end combinations
                if not validate_fiscal_year_period_end(fiscal_year, period_end_date):
                    log.debug(
                        f"Skipping invalid fiscal_year={fiscal_year} for period_end={period_end_date} "
                        f"(likely mislabeled comparative data - Issue #452)"
                    )
                    continue  # Skip mislabeled comparative data

                # Get a fact from this period to check duration
                period_fact_list = period_facts.get(pk, [])
                if period_fact_list:
                    # Check if this is truly annual by looking at period duration
                    sample_fact = period_fact_list[0]
                    if sample_fact.period_start and sample_fact.period_end:
                        duration = (sample_fact.period_end - sample_fact.period_start).days
                        # Annual periods are typically 360-370 days, quarterly are ~90 days
                        if duration > 300:  # This is truly annual
                            true_annual_periods.append((pk, info))
                    elif not sample_fact.period_start:
                        # If no period_start, assume it's annual if marked as FY
                        # (this handles instant facts like balance sheet items)
                        true_annual_periods.append((pk, info))

            # Group by period year and select most recent comprehensive filing
            # This approach combines availability (comprehensive data) with recency (latest corrections)
            # Issue #452: When multiple periods exist for same year (e.g., Jan 1 and Dec 31 both in 2023),
            # prefer the period where fiscal_year best matches expected value
            def latest_filed(period: List[FinancialFact]) -> date:
                return max((fact.filing_date or date.min for fact in period), default=date.min)

            annual_by_period_year = {}
            for pk, info in true_annual_periods:
                fiscal_year = pk[0]
                period_end_date = pk[2]
                # Keyed by the fiscal year the period closes, not its calendar year: a
                # 52/53-week filer can close two fiscal years in one calendar year
                # (SFM: 2023-01-01 closes FY2022, 2023-12-31 closes FY2023), and a
                # calendar-year key kept only one of them (GH #1802).
                period_year = (calculate_fiscal_year_for_label(period_end_date, fiscal_year_end_month)
                               if period_end_date else None)

                if period_year:
                    facts_for_period = period_facts.get(pk, [])
                    # The latest filing that carries this period. info['filing_date'] is only the
                    # first fact's: a year-end balance sheet first filed in a 10-K looked older than
                    # the quarters its 10-K/A added, and lost to them (Tyson FY 2020, GH #2230).
                    filing_date = latest_filed(facts_for_period)

                    # Only consider periods with substantial data (≥5 facts) to avoid sparse comparative data
                    if len(facts_for_period) >= 5:
                        should_replace = False

                        if period_year not in annual_by_period_year:
                            should_replace = True
                        else:
                            existing_pk, _ = annual_by_period_year[period_year]
                            existing_fiscal_year = existing_pk[0]
                            existing_period_end = existing_pk[2]
                            existing_filing_date = latest_filed(period_facts[existing_pk])

                            # Prefer the period whose SEC fiscal_year matches the fiscal
                            # year its period_end closes
                            expected_fy = period_year
                            existing_expected_fy = calculate_fiscal_year_for_label(
                                existing_period_end, fiscal_year_end_month)

                            # Score: 0 = matches expected, 1 = doesn't match
                            score = 0 if fiscal_year == expected_fy else 1
                            existing_score = 0 if existing_fiscal_year == existing_expected_fy else 1

                            # Replace if current period has better score, or same score but newer filing.
                            # One 10-K can tag several balance sheets with the same fiscal year and FY:
                            # its restated quarters (Kraft Heinz), or the opening balances of a new
                            # accounting standard, dated the day after year-end (TJX). The year-end one
                            # has the most lines, so it wins; then the later period_end (GH #2219).
                            if score < existing_score:
                                should_replace = True
                            elif score == existing_score:
                                lines = len({f.concept for f in facts_for_period})
                                existing_lines = len({f.concept for f in period_facts[existing_pk]})
                                should_replace = ((filing_date, lines, period_end_date)
                                                  > (existing_filing_date, existing_lines, existing_period_end))

                        if should_replace:
                            annual_by_period_year[period_year] = (pk, info)

            # Sort by period year (descending) and select
            sorted_periods = sorted(annual_by_period_year.items(), key=lambda x: x[0], reverse=True)
            selected_period_info = [period_info for year, period_info in sorted_periods[:periods]]
        else:
            # Prefer the calendar in effect for each quarter when there is clear
            # evidence of a year-end change (GH #2107).
            fiscal_year_ends = detect_fiscal_year_ends(facts)
            year_end_changed = len(fiscal_year_ends.changes) > 1
            transitions = _transition_spans(facts, fiscal_year_ends)
            valid_quarterly_periods = []

            for pk, info in period_list:
                fiscal_period = info['fiscal_period']
                period_end_date = pk[2]  # pk is (fiscal_year, fiscal_period, period_end)

                # Skip if no period_end
                if not period_end_date:
                    continue

                # Skip FY periods - we only want Q1/Q2/Q3/Q4 for quarterly mode
                if fiscal_period == 'FY':
                    continue

                # A stub quarter is not a regular quarter in either calendar.
                # Exclude it before grouping, where its label could collide
                # with (and supply facts to) a different economic period.
                if any(start <= period_end_date <= end for start, end in transitions):
                    continue

                # Validate fiscal_year is consistent with period_end (Issues #781, #779)
                # Catches forward-looking schedule data (e.g., intangible amortization)
                # tagged with real fp values but future end dates (fy=2021, end=2027).
                # Must pass FYE month so non-calendar-FYE companies (ADSK, WMT, MSFT)
                # don't have their forward-fiscal-year quarters incorrectly rejected.
                # Only the forward-looking direction is rejected: a comparative re-filing
                # also fails the plain consistency check, and dropping those loses real
                # reported quarters (GH #1180). See is_forward_looking_schedule.
                fiscal_year = pk[0]
                month = fiscal_year_ends.month_for(period_end_date) if year_end_changed else fiscal_year_end_month
                # A schedule and a later reported result can share the same
                # period key. Check each filing before selecting this quarter.
                period_facts[pk] = [
                    fact for fact in period_facts[pk]
                    if not is_forward_looking_schedule(fiscal_year, period_end_date, month, fact.filing_date)
                ]
                if not period_facts[pk]:
                    log.debug(
                        f"Skipping fiscal_year={fiscal_year} for quarterly period_end={period_end_date} "
                        f"(forward-looking schedule data - Issue #781)"
                    )
                    continue

                # Validate period_end matches expected month for fiscal_period
                if validate_quarterly_period_end(fiscal_period, period_end_date, month):
                    valid_quarterly_periods.append((pk, info, month))
                else:
                    log.debug(
                        f"Skipping invalid period_end={period_end_date} for fiscal_period={fiscal_period} "
                        f"(likely comparative data)"
                    )

            # Group by fiscal period label and keep most recent
            # FIX for Issue #460: Calculate fiscal_year from period_end for quarterly labels
            quarterly_by_period = {}
            quarterly_pks_by_label: Dict[str, List[tuple]] = {}
            for pk, info, month in valid_quarterly_periods:
                fiscal_period = pk[1]
                period_end_date = pk[2]

                # Calculate correct fiscal year for label based on period_end
                # This fixes Issue #460 where SEC's forward-looking fiscal_year caused
                # quarterly labels to show 1 year ahead (Q3 2025 instead of Q3 2024)
                calculated_fiscal_year = calculate_fiscal_year_for_label(period_end_date, month)
                period_label = f"{fiscal_period} {calculated_fiscal_year}"

                # Store the calculated fiscal year in info for later use
                info_with_calculated_fy = info.copy()
                info_with_calculated_fy['calculated_fiscal_year'] = calculated_fiscal_year

                # Every key that maps to this label describes the SAME economic period --
                # they differ only in the fiscal_year the SEC stamped on them. The winner
                # below decides the column's metadata; the facts are unioned across all of
                # them, because a discrete quarter derived from a comparative filing lives
                # under a different fiscal_year than the YTD figure it should replace and
                # would otherwise be discarded with its key (GH #1180).
                quarterly_pks_by_label.setdefault(period_label, []).append(pk)

                if period_label not in quarterly_by_period:
                    quarterly_by_period[period_label] = (pk, info_with_calculated_fy)
                else:
                    # DEDUPLICATION LOGIC: Prefer PRIMARY data over COMPARATIVE disclosures
                    #
                    # Background: SEC filings include comparative data from prior periods.
                    # When Apple files their FY2025 10-K, it includes:
                    #   - FY2025 data (primary, tagged fiscal_year=2025)
                    #   - FY2024 comparatives (tagged fiscal_year=2025, period_end=2024-xx-xx)
                    #
                    # The SEC Facts API captures both, creating collisions where two entries
                    # have the same period_end but different fiscal_years. Both calculate to
                    # the same period label (e.g., "Q3 2024").
                    #
                    # Key insight: Comparative disclosures typically contain only a subset of
                    # concepts (e.g., StockholdersEquity in equity reconciliation tables),
                    # while primary data contains the complete set (~21 concepts vs 1).
                    #
                    # Primary data: fact's fiscal_year matches the calculated label year
                    #   - From the original filing (e.g., Q3 2024 10-Q filed Aug 2024)
                    #   - Contains complete set of balance sheet concepts
                    #
                    # Comparative data: fact's fiscal_year is ahead of calculated label year
                    #   - From a later filing's comparative disclosures (e.g., FY2025 10-K)
                    #   - Contains only concepts that appear in comparative tables
                    #
                    # Issue #1kzb: The previous logic preferred the most recent filing_date,
                    # which caused comparative data (sparse) to overwrite primary data (complete).
                    #
                    # Note on restatements: True restatements would also come from later filings,
                    # but they typically have similar fact counts (full period restated) and are
                    # filed as amendments (10-K/A, 10-Q/A). The sparse comparative data we see
                    # (1 fact vs 21) is clearly not a restatement - it's just concepts that
                    # happen to appear in multi-year comparative tables.
                    #
                    existing_pk, existing_info = quarterly_by_period[period_label]

                    # Check if fiscal_year matches calculated year (primary data indicator)
                    fact_fiscal_year = pk[0]
                    existing_fiscal_year = existing_pk[0]

                    current_is_primary = (fact_fiscal_year == calculated_fiscal_year)
                    existing_is_primary = (existing_fiscal_year == existing_info['calculated_fiscal_year'])

                    # Prefer primary data over comparative
                    if current_is_primary and not existing_is_primary:
                        quarterly_by_period[period_label] = (pk, info_with_calculated_fy)
                    elif not current_is_primary and existing_is_primary:
                        pass  # Keep existing (it's primary)
                    else:
                        # Both are primary or both are comparative - prefer most recent filing
                        # This handles cases like corrections within the same fiscal year
                        if info['filing_date'] > existing_info['filing_date']:
                            quarterly_by_period[period_label] = (pk, info_with_calculated_fy)

            # Sort by period end date (newest first) and select requested number
            sorted_periods = sorted(
                quarterly_by_period.values(),
                key=lambda x: x[1]['end_date'],
                reverse=True
            )
            selected_period_info = sorted_periods[:periods]

        # Extract period labels and build a mapping for the selected periods
        # For annual periods: use period_end.year for Dec FYE, fiscal_year for others
        # For quarterly periods, calculate fiscal year from period_end (Issue #460)
        selected_periods = []
        for pk, info in selected_period_info:
            if annual and info.get('is_annual') and pk[2]:  # pk[2] is period_end
                period_end = pk[2]

                # FIX for Issue edgartools-t3tr: For December fiscal year end companies,
                # use period_end.year for the label instead of SEC's fiscal_year.
                # This fixes duplicate labels for comparative data where SEC tags all
                # periods with the filing's fiscal_year (e.g., BLK's 2023 data tagged as FY 2024).
                #
                # For non-December FYE companies (e.g., DLTR with Feb FYE), trust SEC's
                # fiscal_year since their FY doesn't align with calendar year.
                if fiscal_year_end_month == 12:
                    # December FYE: fiscal year = calendar year, use period_end.year
                    # Handle early January edge case (52/53-week calendars)
                    if period_end.month == 1 and period_end.day <= 7:
                        label = f"FY {period_end.year - 1}"
                    else:
                        label = f"FY {period_end.year}"
                elif 'fiscal_year' in info and info['fiscal_year']:
                    # Non-December FYE: trust SEC's fiscal_year tag
                    label = f"FY {info['fiscal_year']}"
                else:
                    # Fallback: use period_end.year with early January adjustment
                    if period_end.month == 1 and period_end.day <= 7:
                        label = f"FY {period_end.year - 1}"
                    else:
                        label = f"FY {period_end.year}"
            elif not annual and pk[2]:
                # FIX for Issue #460: For quarterly periods, use the calculated fiscal year
                # that was stored during grouping (avoids recalculation)
                fiscal_period = pk[1]
                period_end = pk[2]
                calculated_fiscal_year = info.get('calculated_fiscal_year')
                if calculated_fiscal_year is not None:
                    label = f"{fiscal_period} {calculated_fiscal_year}"
                else:
                    # Fallback: calculate if not found (shouldn't happen for quarterly)
                    calculated_fiscal_year = calculate_fiscal_year_for_label(
                        period_end,
                        fiscal_year_end_month
                    )
                    label = f"{fiscal_period} {calculated_fiscal_year}"
            else:
                label = info['label']
            selected_periods.append(label)

        # Create a new period_facts dict with labels as keys for the selected periods
        # CRITICAL: For annual periods, filter facts to only include those with duration > 300 days
        period_facts_by_label = defaultdict(list)
        for i, (period_key, info) in enumerate(selected_period_info):
            label = selected_periods[i]  # Use the corrected label
            facts_for_period = period_facts.get(period_key, [])

            # If this is an annual period, filter to only include annual facts
            if annual and info.get('is_annual'):
                filtered_facts = []
                for fact in facts_for_period:
                    # Keep facts with annual duration (>300 days) or instant facts (no period_start)
                    if fact.period_start and fact.period_end:
                        duration = (fact.period_end - fact.period_start).days
                        if duration > 300:
                            filtered_facts.append(fact)
                    else:
                        # Instant facts (balance sheet items) don't have duration
                        filtered_facts.append(fact)
                period_facts_by_label[label] = self._apply_later_annual_reports(
                    filtered_facts, period_key, period_facts)
            elif not annual:
                for sibling_pk in quarterly_pks_by_label.get(label, []):
                    if sibling_pk != period_key:
                        facts_for_period = facts_for_period + period_facts.get(sibling_pk, [])
                # The mirror of the annual filter above, and its absence was GH #1180.
                # A quarterly column can collect both a discrete quarter and the YTD
                # figure ending on the same date -- in a Q3 10-Q the cash-flow lines are
                # year-to-date, and the SEC labels them fp=Q3 either way. Without a
                # duration filter the 273-day YTD sits in the Q3 column: Snowflake's
                # "Purchases of investments" read $3.04B against a true quarter of
                # $1.05B. Instants (balance-sheet lines) carry no duration and pass.
                quarter_facts = []
                for fact in facts_for_period:
                    if fact.period_start and fact.period_end:
                        duration = (fact.period_end - fact.period_start).days
                        if QUARTER_MIN_DAYS <= duration <= QUARTER_MAX_DAYS:
                            quarter_facts.append(fact)
                    else:
                        quarter_facts.append(fact)
                # Falling back rather than emptying the column: a concept a filer only
                # ever reports cumulatively has no discrete quarter to show, and showing
                # the YTD figure is the pre-existing behaviour for it.
                period_facts_by_label[label] = quarter_facts or facts_for_period
            else:
                period_facts_by_label[label] = facts_for_period

        # Reconstruct standard 'Net' balance-sheet lines a filer no longer reports
        # under a us-gaap concept (e.g. GE's PP&E) from component facts, matched to
        # each displayed period by period_end. (GH #894)
        self._inject_derived_balance_facts(
            facts, period_facts_by_label, selected_period_info, selected_periods, statement_type
        )

        # Build hierarchical structure using canonical template
        # Handle statement type naming inconsistencies
        # Map fact statement types to virtual tree keys
        statement_type_mapping = {
            'CashFlow': 'CashFlowStatement',
            'IncomeStatement': 'IncomeStatement',
            'BalanceSheet': 'BalanceSheet',
            'ComprehensiveIncome': 'ComprehensiveIncome',
            'StatementOfEquity': 'StatementOfEquity'
        }

        virtual_tree_key = statement_type_mapping.get(statement_type, statement_type)

        # Also try the exact statement type if mapping doesn't exist
        if virtual_tree_key not in self.virtual_trees and statement_type in self.virtual_trees:
            virtual_tree_key = statement_type

        if virtual_tree_key in self.virtual_trees:
            items = self._build_with_canonical(period_facts_by_label, selected_periods, virtual_tree_key)
            canonical_coverage = self._calculate_coverage(stmt_facts, virtual_tree_key)
        else:
            items = self._build_from_facts(period_facts_by_label, selected_periods)
            canonical_coverage = 0.0

        return MultiPeriodStatement(
            statement_type=statement_type,
            periods=selected_periods,
            items=items,
            canonical_coverage=canonical_coverage
        )


    def _get_merged_virtual_tree(self, virtual_tree_key: str) -> Dict[str, Any]:
        """
        Get virtual tree with industry extensions merged if available.

        Args:
            virtual_tree_key: Statement type key (e.g., 'BalanceSheet')

        Returns:
            Virtual tree dict, potentially merged with industry extension
        """
        import copy

        base_tree = self.virtual_trees.get(virtual_tree_key, {})

        # If no industry extension, return base tree
        if not self.industry_extension:
            return base_tree

        # Get industry extension for this statement type
        industry_stmt = self.industry_extension.get(virtual_tree_key, {})
        industry_nodes = industry_stmt.get('nodes', {})

        if not industry_nodes:
            return base_tree

        # Merge industry nodes into base tree
        merged = copy.deepcopy(base_tree)
        merged_nodes = merged.get('nodes', {})

        for concept, node_info in industry_nodes.items():
            if concept not in merged_nodes:
                # Add industry-specific concept
                merged_nodes[concept] = node_info

                # Add to parent's children list if parent exists
                parent = node_info.get('parent')
                if parent and parent in merged_nodes:
                    parent_children = merged_nodes[parent].get('children', [])
                    if concept not in parent_children:
                        parent_children.append(concept)
                        merged_nodes[parent]['children'] = parent_children

        merged['nodes'] = merged_nodes
        log.debug(
            f"Merged {len(industry_nodes)} {self.industry} concepts into {virtual_tree_key}"
        )

        return merged

    def _build_with_canonical(self,
                             period_facts: Dict[str, List[FinancialFact]],
                             periods: List[str],
                             virtual_tree_key: str) -> List[MultiPeriodItem]:
        """Build items using canonical structure."""
        # Get virtual tree with industry extensions merged
        virtual_tree = self._get_merged_virtual_tree(virtual_tree_key)
        items = []

        # Create fact maps for each period
        period_maps = {}
        alias_keys: Set[str] = set()
        for period in periods:
            fact_map, period_alias_keys = self._create_fact_map(period_facts.get(period, []))
            period_maps[period] = fact_map
            alias_keys |= period_alias_keys

        # For Income Statement, promote essential concepts to top level for visibility
        if virtual_tree_key == 'IncomeStatement':
            items = self._build_with_promoted_concepts(
                virtual_tree, period_maps, periods, virtual_tree_key
            )
        else:
            # Process root nodes normally for other statements
            tree_concepts = self._reachable_concepts(virtual_tree)
            for root_concept in virtual_tree.get('roots', []):
                item = self._build_canonical_item(
                    root_concept,
                    virtual_tree['nodes'],
                    period_maps,
                    periods,
                    depth=0,
                    statement_type=virtual_tree_key,
                    tree_concepts=tree_concepts
                )
                if item:
                    items.append(item)
            self._merge_split_series(items, periods)

        # Collect both labels and concepts already present in the tree so the
        # orphan dedup at line ~2456 catches matches by either. Tracking only
        # labels missed cases where a promoted item carried the canonical
        # display label ("Total Revenue") while the orphan candidate fact's
        # label was the raw concept name ("Revenue") — the orphan check
        # `(label or concept) in existing_labels` then failed to match.
        # See test_income_statement_deduplication for the exact scenario.
        existing_labels = set()
        def _collect_labels(item_list):
            for it in item_list:
                if not it.is_abstract:
                    if it.label:
                        existing_labels.add(it.label)
                    if it.concept:
                        existing_labels.add(it.concept)
                if it.children:
                    _collect_labels(it.children)
        _collect_labels(items)

        # Collect the raw concept of every fact actually rendered in the canonical
        # tree. An orphan whose fact was folded into a canonical row (e.g. a filer
        # whose only D&A line is OtherDepreciationAndAmortization, surfaced on the
        # canonical "Depreciation and amortization" row) is then suppressed, while
        # a filer reporting that concept *in addition* to the canonical one keeps
        # it as a distinct line — because the canonical row rendered a different
        # fact. (GH #839)
        rendered_concepts: Set[str] = set()
        def _collect_rendered(item_list):
            for it in item_list:
                if not it.is_abstract and it.concept:
                    for p in periods:
                        fact = period_maps[p].get(it.concept)
                        if fact is None:
                            fact = period_maps[p].get(self._normalize_concept(it.concept))
                        if fact is not None:
                            raw = fact.concept.split(':', 1)[-1] if ':' in fact.concept else fact.concept
                            rendered_concepts.add(raw)
                if it.children:
                    _collect_rendered(it.children)
        _collect_rendered(items)

        # Add orphan facts that have values but aren't in the virtual tree
        orphan_section = self._add_orphan_facts(
            period_maps,
            virtual_tree.get('nodes', {}),
            periods,
            virtual_tree_key,
            alias_keys=alias_keys,
            rendered_concepts=rendered_concepts,
            existing_labels=existing_labels
        )
        if orphan_section:
            items.append(orphan_section)

        # Add calculated metrics for Income Statement
        if virtual_tree_key == 'IncomeStatement':
            calculated_items = self._add_calculated_metrics(period_maps, periods, items)
            if calculated_items:
                items.extend(calculated_items)

        # Apply smart aggregation to parent nodes
        for item in items:
            self._apply_smart_aggregation(item)

        # Remove redundant table duplicates for cleaner presentation
        items = self._deduplicate_table_items(items)

        # Filter out empty items and sections for cleaner display
        items = self._filter_empty_items(items)

        # Reorder Income Statement for logical flow
        if virtual_tree_key == 'IncomeStatement':
            items = self._reorder_income_statement(items)

        return items

    def _build_with_promoted_concepts(self,
                                     virtual_tree: Dict,
                                     period_maps: Dict[str, Dict[str, FinancialFact]],
                                     periods: List[str],
                                     statement_type: str) -> List[MultiPeriodItem]:
        """Build Income Statement with essential concepts promoted to top level."""
        items = []
        nodes = virtual_tree['nodes']
        promoted_added = set()
        abstract_root = None

        # First, add the abstract root for structure
        for root_concept in virtual_tree.get('roots', []):
            if 'Abstract' in root_concept:
                item = self._build_canonical_item(
                    root_concept,
                    nodes,
                    period_maps,
                    periods,
                    depth=0,
                    statement_type=statement_type
                )
                if item:
                    abstract_root = root_concept
                    # Clear children to rebuild with promoted concepts
                    item.children = []

                    # Track what we've added to prevent duplicates
                    promoted_added = set()

                    # Handle revenue deduplication (pick first available)
                    revenue_item = self._create_deduplicated_revenue_item(
                        _REVENUE_CONCEPTS, nodes, period_maps, periods, statement_type
                    )
                    if revenue_item:
                        item.children.append(revenue_item)
                        # Mark all revenue concepts as processed (including synonyms)
                        promoted_added.update(_REVENUE_CONCEPTS)

                    # Handle cost deduplication (pick first available, display as "Cost of Revenue")
                    cost_item = self._create_deduplicated_concept_item(
                        _COST_CONCEPTS, nodes, period_maps, periods, statement_type,
                        display_label='Cost of Revenue'
                    )
                    if cost_item:
                        item.children.append(cost_item)
                        promoted_added.update(_COST_CONCEPTS)

                    # Add profit concepts
                    for concept in _PROFIT_CONCEPTS:
                        # ProfitLoss has no income statement node (the learned tree
                        # places it on the cash flow statement), but when it is
                        # the filer's net income it belongs here, not among the
                        # orphans at the end (GH #1823).
                        if concept in nodes or concept == 'ProfitLoss':
                            has_values = any(concept in period_maps[p] for p in periods)
                            if has_values:
                                profit_item = self._build_canonical_item(
                                    concept, nodes, period_maps, periods,
                                    depth=1, statement_type=statement_type
                                )
                                if profit_item:
                                    profit_item.children = []  # Don't show deep hierarchy
                                    item.children.append(profit_item)
                                    promoted_added.add(concept)

                    # Add EPS concepts individually (skip abstract parent)
                    for concept in _EPS_CONCEPTS:
                        if concept in nodes:
                            has_values = any(concept in period_maps[p] for p in periods)
                            if has_values:
                                eps_item = self._build_canonical_item(
                                    concept, nodes, period_maps, periods,
                                    depth=1, statement_type=statement_type
                                )
                                if eps_item:
                                    eps_item.children = []
                                    item.children.append(eps_item)
                                    promoted_added.add(concept)
                    # Mark EPS abstract as processed to prevent duplicate section
                    promoted_added.add('EarningsPerShareAbstract')

                    # Then add other concepts from canonical tree that weren't promoted
                    for child_concept in nodes.get(root_concept, {}).get('children', []):
                        if child_concept not in promoted_added:
                            # Skip abstract parents if all their children were already promoted
                            if 'Abstract' in child_concept:
                                child_children = nodes.get(child_concept, {}).get('children', [])
                                if all(c in promoted_added for c in child_children):
                                    promoted_added.add(child_concept)
                                    continue

                            child_item = self._build_canonical_item(
                                child_concept, nodes, period_maps, periods,
                                depth=1, statement_type=statement_type
                            )
                            if child_item:
                                # Filter out any promoted concepts from children (recursive dedup)
                                child_item.children = [
                                    c for c in child_item.children
                                    if c.concept not in promoted_added
                                ]
                                item.children.append(child_item)

                    items.append(item)
                    break

        # Keep additional root concepts that are not children of the abstract root.
        # This preserves valid top-level concepts like weighted-average shares
        # that may be rooted outside IncomeStatementAbstract in learned trees.
        if items:
            def _collect_concepts(item: MultiPeriodItem, seen: set):
                if item.concept:
                    seen.add(item.concept)
                for child in item.children:
                    _collect_concepts(child, seen)

            # Track all concepts already represented in the promoted tree,
            # not just top-level roots. This prevents duplicate branches like
            # RevenuesAbstract -> Revenues from being re-added as extra roots.
            existing_concepts = set()
            for existing_item in items:
                _collect_concepts(existing_item, existing_concepts)

            def _prune_duplicate_subtree(item: MultiPeriodItem) -> Optional[MultiPeriodItem]:
                pruned_children = []
                for child in item.children:
                    pruned_child = _prune_duplicate_subtree(child)
                    if pruned_child:
                        pruned_children.append(pruned_child)
                item.children = pruned_children

                if item.concept in existing_concepts or item.concept in promoted_added:
                    # Keep abstract containers only when they still expose
                    # unique descendants after duplicate pruning.
                    if item.is_abstract and item.children:
                        return item
                    return None

                return item

            for root_concept in virtual_tree.get('roots', []):
                if root_concept == abstract_root:
                    continue
                if root_concept in promoted_added:
                    continue
                if root_concept in existing_concepts:
                    continue

                root_item = self._build_canonical_item(
                    root_concept,
                    nodes,
                    period_maps,
                    periods,
                    depth=0,
                    statement_type=statement_type
                )
                if root_item:
                    root_item = _prune_duplicate_subtree(root_item)

                if root_item:
                    items.append(root_item)
                    _collect_concepts(root_item, existing_concepts)

        # If no abstract root, just build normally
        if not items:
            for root_concept in virtual_tree.get('roots', []):
                item = self._build_canonical_item(
                    root_concept,
                    nodes,
                    period_maps,
                    periods,
                    depth=0,
                    statement_type=statement_type
                )
                if item:
                    items.append(item)

        return items

    def _create_deduplicated_concept_item(self,
                                         concepts: List[str],
                                         nodes: Dict[str, Any],
                                         period_maps: Dict[str, Dict[str, FinancialFact]],
                                         periods: List[str],
                                         statement_type: str,
                                         display_label: Optional[str] = None) -> Optional[MultiPeriodItem]:
        """
        Create a single item from multiple synonym concepts, picking first available.

        Args:
            concepts: List of concept names in priority order
            nodes: Virtual tree nodes
            period_maps: Period to fact mapping
            periods: List of periods
            statement_type: Statement type
            display_label: Optional label to use for display (overrides concept label)

        Returns:
            MultiPeriodItem for the first concept with values, or None
        """
        for concept in concepts:
            if concept not in nodes:
                continue
            has_values = any(concept in period_maps[p] for p in periods)
            if has_values:
                item = self._build_canonical_item(
                    concept, nodes, period_maps, periods,
                    depth=1, statement_type=statement_type
                )
                if item:
                    if display_label:
                        item.label = display_label
                    item.children = []  # Don't show deep hierarchy
                    return item
        return None

    def _create_deduplicated_revenue_item(self,
                                        revenue_concepts: List[str],
                                        nodes: Dict[str, Any],
                                        period_maps: Dict[str, Dict[str, FinancialFact]],
                                        periods: List[str],
                                        statement_type: str) -> Optional[MultiPeriodItem]:
        """
        Create a single deduplicated revenue item by combining multiple revenue concepts.

        This method implements revenue deduplication for the Facts API path, similar to
        what was done for XBRL processing. It combines revenue from different concepts
        across periods to show comprehensive revenue data. When no explicit revenue
        concepts exist, it attempts to calculate revenue from GrossProfit + CostOfRevenue.

        Args:
            revenue_concepts: List of revenue concepts in priority order
            nodes: Virtual tree nodes
            period_maps: Period-mapped fact data
            periods: List of periods
            statement_type: Statement type

        Returns:
            Single MultiPeriodItem with deduplicated revenue data or None if no revenue found
        """
        # Collect all revenue values across all concepts and periods
        consolidated_values = {}
        best_label = "Total Revenue"  # Default label
        has_any_revenue = False

        # Track which concept provides data for each period (for debugging/transparency)
        source_tracking = {}

        for period in periods:
            period_value = None
            source_concept = None

            # Try explicit revenue concepts in priority order for this period
            for concept in revenue_concepts:
                if concept in period_maps[period]:
                    fact = period_maps[period][concept]
                    if fact.numeric_value is not None:
                        period_value = fact.numeric_value
                        source_concept = concept
                        has_any_revenue = True

                        # Use the label from the first concept we find
                        if period_value is not None and not source_tracking:
                            best_label = fact.label if fact.label else "Total Revenue"

                        break  # Found value for this period, use highest priority

            # A same-period concept that dwarfs the ranked pick is the
            # consolidated total the pick is a slice of, not a rival name for
            # it. Priority alone reported $2.4B of MetLife revenue above $6.1B
            # of operating income, and disagreed with get_revenue() for the same
            # company and year (edgartools-fdye).
            if period_value is not None:
                for concept in revenue_concepts:
                    if concept == source_concept or concept not in period_maps[period]:
                        continue
                    candidate = period_maps[period][concept]
                    if is_consolidated_total_over(candidate.numeric_value, period_value):
                        period_value = candidate.numeric_value
                        source_concept = concept

            # If no explicit revenue found, try to calculate from GrossProfit + CostOfRevenue
            if period_value is None:
                gross_profit = None
                cost_of_revenue = None

                # Look for GrossProfit
                if 'GrossProfit' in period_maps[period]:
                    gross_profit_fact = period_maps[period]['GrossProfit']
                    gross_profit = gross_profit_fact.numeric_value

                # Look for CostOfRevenue
                if 'CostOfRevenue' in period_maps[period]:
                    cost_fact = period_maps[period]['CostOfRevenue']
                    cost_of_revenue = cost_fact.numeric_value

                # Calculate revenue if both components are available
                if gross_profit is not None and cost_of_revenue is not None:
                    period_value = gross_profit + cost_of_revenue
                    source_concept = 'Calculated_Revenue'
                    has_any_revenue = True
                    # Debug output (disabled)
                    # print(f"DEBUG: Calculated revenue for {period}: ${period_value:,} (GP: ${gross_profit:,} + CoR: ${cost_of_revenue:,})")

            consolidated_values[period] = period_value
            if source_concept:
                source_tracking[period] = source_concept

        if not has_any_revenue:
            return None

        # Override label to be more descriptive
        best_label = "Total Revenue"

        # Name the row after a concept the values actually came from. Taking the
        # highest-priority concept merely *present* would attribute the figure
        # to a tag that lost the selection -- labelling MetLife's consolidated
        # Revenues value as ASC-606 contract revenue.
        used_concepts = {c for c in source_tracking.values()
                         if c and c != 'Calculated_Revenue'}
        primary_concept = None
        for concept in revenue_concepts:
            if concept in used_concepts:
                primary_concept = concept
                break

        if not primary_concept:
            for concept in revenue_concepts:
                if any(concept in period_maps[p] for p in periods):
                    primary_concept = concept
                    break

        # If no explicit revenue concepts, use a calculated concept identifier
        if not primary_concept:
            primary_concept = 'TotalRevenue_Consolidated'

        # Create the deduplicated revenue item
        revenue_item = MultiPeriodItem(
            concept=primary_concept,  # Use the highest priority concept as the base
            label=best_label,
            values=consolidated_values,
            depth=1,
            parent_concept=None,
            is_abstract=False,
            is_total=True,  # Revenue is typically a total
            section=None,
            confidence=0.95,  # High confidence for deduplicated revenue
            children=[]
        )

        return revenue_item

    def _merge_split_series(self, items: List[MultiPeriodItem], periods: List[str]) -> None:
        """Join rows of one normalized concept whose periods do not overlap.

        A filer that moves from PaymentsOfDividendsCommonStock to
        PaymentsOfDividends fills each tree node for some years only, so one
        dividends series showed as two half rows. The first row in tree order
        takes the other's periods and the other, when it has no children, is
        dropped (GH #1674).
        """
        groups: Dict[str, List[Tuple[List[MultiPeriodItem], MultiPeriodItem]]] = {}

        def walk(siblings):
            for it in siblings:
                if not it.is_abstract and it.concept:
                    groups.setdefault(self._normalize_concept(it.concept), []).append((siblings, it))
                walk(it.children)
        walk(items)

        for members in groups.values():
            if len(members) < 2:
                continue
            _, keeper = members[0]
            for siblings, other in members[1:]:
                if other.children:
                    continue
                filled = {p for p in periods if keeper.values.get(p) is not None}
                theirs = {p for p in periods if other.values.get(p) is not None}
                if not theirs or not filled or filled & theirs:
                    continue
                for p in theirs:
                    keeper.values[p] = other.values[p]
                siblings.remove(other)

    @staticmethod
    def _reachable_concepts(virtual_tree: Dict[str, Any]) -> Set[str]:
        """The concepts reached from the tree's roots, i.e. those built as rows."""
        nodes = virtual_tree.get('nodes', {})
        reached: Set[str] = set()
        stack = list(virtual_tree.get('roots', []))
        while stack:
            concept = stack.pop()
            if concept in reached:
                continue
            reached.add(concept)
            stack.extend(nodes.get(concept, {}).get('children', []))
        return reached

    def _build_canonical_item(self,
                             concept: str,
                             nodes: Dict[str, Any],
                             period_maps: Dict[str, Dict[str, FinancialFact]],
                             periods: List[str],
                             depth: int = 0,
                             statement_type: Optional[str] = None,
                             tree_concepts: Optional[Set[str]] = None) -> Optional[MultiPeriodItem]:
        """Build a single canonical item with multi-period values.

        tree_concepts: concepts the tree renders as their own rows. A node whose
        concept has no fact borrows the fact of a concept normalized to the same
        name, unless that concept has its own row: JPM's dividends showed twice,
        once on the PaymentsOfDividendsCommonStock row through the shared
        DividendsPaid normalization and once on its own PaymentsOfDividends
        row (GH #1674).
        """
        node = nodes.get(concept, {})
        tree_concepts = tree_concepts or set()

        values, has_any_value = self._canonical_values(concept, period_maps, periods, tree_concepts)
        label = self._canonical_label(concept, node, period_maps, periods)

        # Process children first to see if any have values
        children_items = []
        for child_concept in node.get('children', []):
            child_item = self._build_canonical_item(
                child_concept,
                nodes,
                period_maps,
                periods,
                depth + 1,
                statement_type=statement_type,
                tree_concepts=tree_concepts
            )
            if child_item:
                children_items.append(child_item)

        # Determine if we should include this node
        # Include if ANY of these are true:
        # 1. It has values
        # 2. It's abstract (structural node)
        # 3. It has children with values
        # 4. It's an essential concept for investors
        # 5. It has reasonable occurrence rate (>= 0.3)

        is_essential = statement_type and self._is_essential_concept(concept, statement_type)

        if not has_any_value and not node.get('is_abstract'):
            # Skip only if ALL of these are true:
            # - Not essential
            # - Low occurrence rate
            # - No children with values
            if not is_essential and node.get('occurrence_rate', 0) < 0.3 and not children_items:
                return None

        item = MultiPeriodItem(
            concept=concept,
            label=label,
            values=values,
            depth=depth,
            parent_concept=None,
            is_abstract=node.get('is_abstract', False),
            is_total=node.get('is_total', False),
            section=node.get('section'),
            confidence=node.get('occurrence_rate', 1.0),
            children=children_items
        )

        return item

    def _canonical_values(self,
                          concept: str,
                          period_maps: Dict[str, Dict[str, FinancialFact]],
                          periods: List[str],
                          tree_concepts: Set[str]) -> Tuple[Dict[str, Any], bool]:
        """A canonical item's value per period, and whether any period has one."""
        # Get values for each period
        # Check both original concept and normalized version
        values = {}
        has_any_value = False
        for period in periods:
            # Try original concept first
            fact = period_maps[period].get(concept)
            # If not found, try normalized version
            if not fact:
                normalized = self._normalize_concept(concept)
                fact = period_maps[period].get(normalized)
                if fact is not None:
                    raw = fact.concept.split(':', 1)[-1]
                    if raw != concept and raw in tree_concepts:
                        fact = None

            if fact:
                values[period] = fact.numeric_value
                has_any_value = True
            else:
                values[period] = None
        return values, has_any_value

    @staticmethod
    def _canonical_label(concept: str,
                         node: Dict[str, Any],
                         period_maps: Dict[str, Dict[str, FinancialFact]],
                         periods: List[str]) -> str:
        """A canonical item's label: the first fact's, else the node's."""
        # Get label from first fact or node
        label = None
        for period in periods:
            fact = period_maps[period].get(concept)
            if fact:
                label = fact.label
                break
        if not label:
            label = node.get('label', concept)
        return label

    def _add_orphan_facts(self,
                         period_maps: Dict[str, Dict[str, FinancialFact]],
                         virtual_tree_nodes: Dict[str, Any],
                         periods: List[str],
                         statement_type: str,
                         existing_labels: Optional[set] = None,
                         alias_keys: Optional[Set[str]] = None,
                         rendered_concepts: Optional[Set[str]] = None) -> Optional[MultiPeriodItem]:
        """Add valuable facts not in virtual tree as 'Additional Items' section."""

        alias_keys = alias_keys or set()
        rendered_concepts = rendered_concepts or set()

        # Find all concepts that have values but aren't in the virtual tree
        orphan_concepts = set()
        for period_map in period_maps.values():
            for concept in period_map.keys():
                # Skip if already in virtual tree, or if it's a synthetic
                # normalization-alias key (the real fact is iterated under its raw
                # concept name; the alias would only duplicate it - GH #839).
                if concept in virtual_tree_nodes or concept in alias_keys:
                    continue
                # Check if this is an essential or important concept
                if self._is_important_orphan(concept, statement_type):
                    orphan_concepts.add(concept)

        if not orphan_concepts:
            return None

        # Create orphan section
        orphan_section = MultiPeriodItem(
            concept='AdditionalItems',
            label='Additional Financial Items',
            values={},
            depth=0,
            parent_concept=None,
            is_abstract=True,
            is_total=False,
            section='Additional',
            confidence=1.0
        )

        # Add each orphan concept as a child
        for concept in sorted(orphan_concepts):
            # Get values for each period
            values = {}
            label = None
            has_values = False

            for period in periods:
                fact = period_maps[period].get(concept)
                if fact:
                    values[period] = fact.numeric_value
                    has_values = True
                    if not label:
                        label = fact.label
                else:
                    values[period] = None

            if has_values:
                # Skip orphan if its label already exists in the main tree (concept rename duplicate)
                if existing_labels and (label or concept) in existing_labels:
                    continue
                # Skip orphan if its fact was already rendered in a canonical row
                # via concept normalization (e.g. OtherDepreciationAndAmortization
                # folded into the canonical "Depreciation and amortization" line).
                # A filer reporting this concept *in addition* to the canonical one
                # is unaffected: the canonical row rendered a different fact, so this
                # concept is absent from rendered_concepts and stays a distinct line. (GH #839)
                if concept in rendered_concepts:
                    continue
                orphan_item = MultiPeriodItem(
                    concept=concept,
                    label=label or concept,
                    values=values,
                    depth=1,
                    parent_concept='AdditionalItems',
                    is_abstract=False,
                    is_total=self._is_total_concept(concept, label),
                    section='Additional',
                    confidence=0.5  # Lower confidence for orphan facts
                )
                orphan_section.children.append(orphan_item)

        # Only return if we have actual orphan items
        return orphan_section if orphan_section.children else None

    def _is_important_orphan(self, concept: str, statement_type: str) -> bool:
        """Determine if an orphan concept is important enough to display."""

        # Check if it's an essential concept
        if self._is_essential_concept(concept, statement_type):
            return True

        # Check if it's a normalized version of an essential concept
        normalized = self._normalize_concept(concept)
        if normalized != concept and self._is_essential_concept(normalized, statement_type):
            return True

        # Additional important concepts not in essential list but valuable
        important_keywords = [
            # Balance Sheet
            'Debt', 'Receivable', 'Payable', 'Inventory', 'Investment',
            'Deferred', 'Accrued', 'Prepaid', 'Goodwill', 'Intangible',
            # Income Statement
            'Revenue', 'Sales', 'Cost', 'Expense', 'Income', 'Profit', 'Loss',
            'Research', 'Marketing', 'Administrative', 'Interest', 'Tax',
            # Cash Flow
            'Depreciation', 'Amortization', 'Capital', 'Dividend', 'Acquisition',
            'Repurchase', 'Proceeds', 'Payments', 'Working'
        ]

        concept_lower = concept.lower()
        return any(keyword.lower() in concept_lower for keyword in important_keywords)

    def _is_total_concept(self, concept: str, label: Optional[str] = None) -> bool:
        """Determine if a concept represents a total."""
        indicators = ['total', 'net', 'gross', 'subtotal', 'aggregate']
        concept_lower = concept.lower()
        label_lower = (label or '').lower()
        return any(ind in concept_lower or ind in label_lower for ind in indicators)

    def _add_calculated_metrics(self,
                               period_maps: Dict[str, Dict[str, FinancialFact]],
                               periods: List[str],
                               existing_items: List[MultiPeriodItem]) -> List[MultiPeriodItem]:
        """Add calculated metrics like Gross Profit if not already present."""
        calculated_items = []

        # Check if GrossProfit exists in items
        has_gross_profit = any(
            self._find_item_by_concept(item, 'GrossProfit')
            for item in existing_items
        )

        if not has_gross_profit:
            # Try to calculate Gross Profit = Revenue - Cost of Revenue
            gross_profit_values = {}
            has_values = False

            for period in periods:
                period_map = period_maps[period]

                # Find revenue (try various concepts)
                revenue = None
                revenue_concepts = [
                    'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
                    'Revenue', 'SalesRevenueNet', 'TotalRevenues'
                ]
                for concept in revenue_concepts:
                    if concept in period_map:
                        revenue = period_map[concept].numeric_value
                        break

                # Find cost of revenue
                cost = None
                cost_concepts = [
                    'CostOfRevenue', 'CostOfGoodsAndServicesSold',
                    'CostOfGoodsSold', 'CostOfSales'
                ]
                for concept in cost_concepts:
                    if concept in period_map:
                        cost = period_map[concept].numeric_value
                        break

                # Calculate if both available
                if revenue is not None and cost is not None:
                    gross_profit_values[period] = revenue - cost
                    has_values = True
                else:
                    gross_profit_values[period] = None

            if has_values:
                gross_profit_item = MultiPeriodItem(
                    concept='GrossProfit_Calculated',
                    label='Gross Profit (Calculated)',
                    values=gross_profit_values,
                    depth=0,
                    parent_concept=None,
                    is_abstract=False,
                    is_total=True,
                    section='Calculated',
                    confidence=0.8
                )
                calculated_items.append(gross_profit_item)

        return calculated_items

    def _find_item_by_concept(self, item: MultiPeriodItem, concept: str) -> Optional[MultiPeriodItem]:
        """Recursively find an item by concept name."""
        if item.concept == concept:
            return item
        for child in item.children:
            found = self._find_item_by_concept(child, concept)
            if found:
                return found
        return None

    def _apply_smart_aggregation(self, item: MultiPeriodItem):
        """Apply smart aggregation to calculate parent values from children."""
        # Recursively process children first
        for child in item.children:
            self._apply_smart_aggregation(child)

        # Only aggregate if:
        # 1. Parent has no values
        # 2. Parent is not abstract (or is a total)
        # 3. Has children with values

        has_any_value = any(v is not None for v in item.values.values())

        if not has_any_value and item.children:
            # Check if this should be aggregated
            should_aggregate = (
                item.is_total or
                'total' in item.label.lower() or
                (not item.is_abstract and self._should_aggregate_children(item))
            )

            if should_aggregate:
                # Aggregate values from children
                for period in item.values.keys():
                    child_sum = 0
                    has_child_values = False

                    for child in item.children:
                        child_value = child.values.get(period)
                        if child_value is not None:
                            # Skip if child is also abstract (unless it's a calculated total)
                            if not child.is_abstract or child.is_total:
                                child_sum += child_value
                                has_child_values = True

                    if has_child_values:
                        item.values[period] = child_sum
                        # Mark as aggregated
                        if not item.label.endswith(' (Aggregated)'):
                            item.label = item.label + ' (Aggregated)'

    def _deduplicate_table_items(self, items: List[MultiPeriodItem]) -> List[MultiPeriodItem]:
        """
        Remove redundant items from Statement [Table] structures when they duplicate primary items.

        This handles the XBRL quirk where the same concepts appear both:
        1. At the top level (primary context)
        2. Under Statement [Table] -> Statement [Line Items] (dimensional context)

        When there are no actual dimensions, these are pure duplicates.
        """
        # First, collect all concepts and their values from non-table contexts
        primary_concepts = {}

        def collect_primary_concepts(item: MultiPeriodItem, in_table: bool = False):
            """Collect concepts that are not in table structures."""
            # Check if we're entering a table
            if 'Table' in item.label and 'Statement' in item.label:
                in_table = True

            if not in_table and item.concept and item.values:
                # Store the concept and its values
                if any(v is not None for v in item.values.values()):
                    primary_concepts[item.concept] = item.values

            # Recurse through children
            for child in item.children:
                collect_primary_concepts(child, in_table)

        # Collect all primary (non-table) concepts
        for item in items:
            collect_primary_concepts(item)

        def remove_duplicate_table_items(item: MultiPeriodItem, in_table: bool = False) -> Optional[MultiPeriodItem]:
            """Remove items from table structures that duplicate primary items."""
            # Check if we're entering a table
            if 'Table' in item.label and 'Statement' in item.label:
                in_table = True

                # For table structures, check if ALL children are duplicates
                # If so, we might want to skip the entire table
                cleaned_children = []
                total_children = 0
                duplicate_children = 0

                for child in item.children:
                    total_children += 1
                    cleaned_child = remove_duplicate_table_items(child, in_table)
                    if cleaned_child:
                        cleaned_children.append(cleaned_child)
                    else:
                        duplicate_children += 1

                # If most children are duplicates and we have few remaining items,
                # consider removing the table entirely
                if cleaned_children and len(cleaned_children) > 2:
                    # Keep the table if it has meaningful content
                    item.children = cleaned_children
                    return item
                elif not cleaned_children:
                    # Table is entirely duplicates, remove it
                    return None
                else:
                    # Table has very little unique content, remove it
                    return None

            # For items within tables, check if they're duplicates
            if in_table and item.concept in primary_concepts:
                # Check if values match
                if item.values == primary_concepts[item.concept]:
                    # This is a duplicate, remove it (but keep exploring children
                    # in case they have unique dimensional breakdowns)
                    has_unique_children = False
                    cleaned_children = []

                    for child in item.children:
                        cleaned_child = remove_duplicate_table_items(child, in_table)
                        if cleaned_child:
                            cleaned_children.append(cleaned_child)
                            # Check if child has different values
                            if cleaned_child.concept not in primary_concepts or \
                               cleaned_child.values != primary_concepts.get(cleaned_child.concept):
                                has_unique_children = True

                    if has_unique_children:
                        # Keep this item as a container for unique children
                        item.children = cleaned_children
                        return item
                    else:
                        # Pure duplicate with no unique children
                        return None

            # For non-duplicate items, clean their children
            cleaned_children = []
            for child in item.children:
                cleaned_child = remove_duplicate_table_items(child, in_table)
                if cleaned_child:
                    cleaned_children.append(cleaned_child)

            item.children = cleaned_children
            return item

        # Process all top-level items
        cleaned_items = []
        for item in items:
            cleaned_item = remove_duplicate_table_items(item)
            if cleaned_item:
                cleaned_items.append(cleaned_item)

        return cleaned_items

    def _filter_empty_items(self, items: List[MultiPeriodItem]) -> List[MultiPeriodItem]:
        """
        Filter out items with no values and empty abstract sections.

        This removes:
        - Non-abstract items where all period values are None
        - Abstract sections where all children have been filtered out
        """
        def item_has_values(item: MultiPeriodItem) -> bool:
            """Check if item has any non-None values."""
            return any(v is not None for v in item.values.values())

        def filter_item(item: MultiPeriodItem) -> Optional[MultiPeriodItem]:
            """Recursively filter an item and its children."""
            # First, filter children
            filtered_children = []
            for child in item.children:
                filtered_child = filter_item(child)
                if filtered_child:
                    filtered_children.append(filtered_child)

            item.children = filtered_children

            # For abstract items, keep only if they have children with values
            if item.is_abstract:
                if filtered_children:
                    return item
                else:
                    return None

            # For data items, keep if they have values OR children with values
            if item_has_values(item) or filtered_children:
                return item

            return None

        # Filter all top-level items
        filtered_items = []
        for item in items:
            filtered_item = filter_item(item)
            if filtered_item:
                filtered_items.append(filtered_item)

        return filtered_items

    def _reorder_income_statement(self, items: List[MultiPeriodItem]) -> List[MultiPeriodItem]:
        """
        Reorder Income Statement items for logical flow.

        Desired order:
        1. Revenue
        2. Cost of Revenue
        3. Gross Profit (if present/calculated)
        4. Operating Expenses
        5. Operating Income
        6. Other Income/Expense
        7. Income Before Tax
        8. Tax
        9. Net Income
        10. EPS
        """
        # Find the main abstract container
        main_container = None
        other_items = []

        for item in items:
            if item.is_abstract and 'Statement' in item.label and 'Abstract' in item.label:
                main_container = item
            else:
                other_items.append(item)

        if not main_container:
            return items

        # Define the preferred order of concepts
        concept_order = [
            # Revenue first
            'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet', 'TotalRevenue',
            # Cost of Revenue
            'CostOfGoodsAndServicesSold', 'CostOfRevenue',
            # Gross Profit (calculated or actual)
            'GrossProfit', 'GrossProfit_Calculated',
            # Operating Expenses section
            'OperatingExpensesAbstract', 'OperatingExpenses',
            # Key expense items
            'ResearchAndDevelopmentExpense', 'SellingGeneralAndAdministrativeExpense',
            # Operating Income
            'OperatingIncomeLoss',
            # Other income/expense
            'OtherNonoperatingIncomeExpense', 'NonoperatingIncomeExpense',
            # Income before tax
            'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
            # Tax
            'IncomeTaxExpenseBenefit',
            # Net income including the noncontrolling interest, then the interest
            'ProfitLoss',
            'NetIncomeLossAttributableToNoncontrollingInterest',
            # Net Income
            'NetIncomeLoss', 'NetIncomeLossAvailableToCommonStockholdersBasic',
            # EPS
            'EarningsPerShareBasic', 'EarningsPerShareDiluted',
        ]

        def get_sort_key(item: MultiPeriodItem) -> int:
            """Get sort key for an item based on concept order."""
            concept = item.concept or ''
            try:
                return concept_order.index(concept)
            except ValueError:
                # Unknown concepts go at the end, but before calculated items
                if 'Calculated' in concept:
                    return 900
                return 800

        # Sort children of main container
        main_container.children.sort(key=get_sort_key)

        # Move Gross Profit (Calculated) into main container if it's in other_items
        new_other_items = []
        for item in other_items:
            if item.concept == 'GrossProfit_Calculated':
                # Insert after Cost of Revenue in main container children
                insert_idx = 0
                for i, child in enumerate(main_container.children):
                    if child.concept in ['CostOfGoodsAndServicesSold', 'CostOfRevenue']:
                        insert_idx = i + 1
                        break
                main_container.children.insert(insert_idx, item)
            else:
                new_other_items.append(item)

        return [main_container] + new_other_items

    def _should_aggregate_children(self, item: MultiPeriodItem) -> bool:
        """Determine if children should be aggregated for this parent."""
        # Don't aggregate if children are heterogeneous (mix of assets/liabilities etc)
        # This is a simplified check - could be more sophisticated

        aggregatable_parents = [
            'CurrentAssets', 'NonCurrentAssets', 'TotalAssets',
            'CurrentLiabilities', 'NonCurrentLiabilities', 'TotalLiabilities',
            'OperatingExpenses', 'TotalExpenses', 'TotalRevenue'
        ]

        return any(parent in item.concept for parent in aggregatable_parents)

    def _build_from_facts(self,
                         period_facts: Dict[str, List[FinancialFact]],
                         periods: List[str]) -> List[MultiPeriodItem]:
        """Build items directly from facts without canonical structure."""
        # Simple approach - just list all unique concepts
        all_concepts = set()
        concept_labels = {}

        for period_facts_list in period_facts.values():
            for fact in period_facts_list:
                concept = fact.concept.split(':', 1)[-1] if ':' in fact.concept else fact.concept
                all_concepts.add(concept)
                concept_labels[concept] = fact.label

        items = []
        for concept in sorted(all_concepts):
            values = {}
            for period in periods:
                # Find fact for this concept in this period
                for fact in period_facts.get(period, []):
                    fact_concept = fact.concept.split(':', 1)[-1] if ':' in fact.concept else fact.concept
                    if fact_concept == concept:
                        values[period] = fact.numeric_value
                        break
                else:
                    values[period] = None

            item = MultiPeriodItem(
                concept=concept,
                label=concept_labels.get(concept, concept),
                values=values,
                depth=0,
                parent_concept=None
            )
            items.append(item)

        return items

    def _create_fact_map(self, facts: List[FinancialFact]) -> Tuple[Dict[str, FinancialFact], Set[str]]:
        """Create concept -> fact mapping with normalization.

        Each fact is stored under its raw concept name and, when normalization
        applies (e.g. OtherDepreciationAndAmortization -> DepreciationAndAmortization),
        under its normalized name as well, so the canonical-item builder can fall
        back to the normalized key when a node's own concept is absent.

        Returns ``(fact_map, alias_keys)`` where ``alias_keys`` are the keys that
        exist *only* as normalization targets — i.e. no fact reported them under
        their raw concept name. The orphan collector excludes these synthetic
        keys so a folded concept isn't also rendered as a stray duplicate row
        (GH #839).
        """
        fact_map = {}
        raw_concepts = set()
        for fact in facts:
            # Get clean concept name without namespace
            concept = fact.concept.split(':', 1)[-1] if ':' in fact.concept else fact.concept
            raw_concepts.add(concept)

            # Last fact in the list wins for the raw concept (unchanged behaviour).
            fact_map[concept] = fact

            # Also expose the fact under its normalized name for canonical lookup.
            normalized = self._normalize_concept(concept)
            if normalized != concept:
                fact_map[normalized] = fact

        # Keys present only as normalization targets, never reported directly.
        alias_keys = set(fact_map) - raw_concepts
        return fact_map, alias_keys

    def _calculate_coverage(self, facts: List[FinancialFact], virtual_tree_key: str) -> float:
        """Calculate canonical coverage."""
        if virtual_tree_key not in self.virtual_trees:
            return 0.0

        canonical_concepts = set(self.virtual_trees[virtual_tree_key].get('nodes', {}).keys())
        if not canonical_concepts:
            return 0.0

        fact_concepts = set()
        for fact in facts:
            concept = fact.concept.split(':', 1)[-1] if ':' in fact.concept else fact.concept
            fact_concepts.add(concept)

        matched = len(fact_concepts & canonical_concepts)
        return matched / len(canonical_concepts)
