"""
8-K Earnings Release Table Parser

Extracts financial tables from 8-K EX-99.1 press release exhibits.

Note: 8-K filings typically contain only DEI (Document and Entity Information)
XBRL metadata, not full financial statements in XBRL format. Actual financial
data is in HTML tables within EX-99.1 exhibits.

This module uses the edgartools Document parser to handle complex HTML table
structures with colspan/rowspan patterns common in SEC filings.

Features:
- Automatic statement classification (Income Statement, Balance Sheet, etc.)
- Smart column collapsing (removes spacer cells)
- Currency symbol merging ($13,674 instead of $ | 13674)
- Multi-level header preservation
- Rich terminal display
"""

import logging
import re
from calendar import monthrange
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from functools import cached_property
from html import escape as html_escape
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple, Union

import pandas as pd

from edgar.documents import HTMLParser
from edgar.documents import parse_html as parse_html
from edgar.documents.strategies.table_processing import TableProcessor
from edgar.documents.types import NodeType

logger = logging.getLogger(__name__)

# Pre-compiled regex patterns for performance
_QUARTER_PATTERN = re.compile(r'(Dec|Sep|Jun|Mar)\w*\s*\d+,?\s*(\d{4})')
_YEAR_PATTERN = re.compile(r'\b(19|20)\d{2}\b')
_CHANGE_COLUMN = re.compile(r'%|\bchange\b|\bchg\b|\bpercent\b|\bvs\b\.?|\binc\s*/\s*\(?\s*dec\s*\)?',
                            re.IGNORECASE)


def _is_change_column(label: str) -> bool:
    """A percent or change column ("% Change", "2025 vs 2024", "... - 2025 - %"), from any part
    of its header path. A year in the label does not make it a period (GH #1780)."""
    return any(_CHANGE_COLUMN.search(part) for part in str(label).split(' - '))
_SCALE_BILLIONS = re.compile(r'\b(in\s+)?billions?\b', re.IGNORECASE)
_SCALE_MILLIONS = re.compile(r'\b(in\s+)?millions?\b', re.IGNORECASE)
_SCALE_THOUSANDS = re.compile(r'\b(in\s+)?thousands?\b', re.IGNORECASE)

if TYPE_CHECKING:
    from edgar.attachments import Attachment, Attachments
    from edgar._filings import Filing

__all__ = [
    'EarningsRelease',
    'FinancialTable',
    'RowType',
    'Scale',
    'StatementType',
    'get_earnings_tables',
    'find_earnings_exhibit',
]


class Scale(Enum):
    """Financial statement scale factors."""
    UNITS = 1
    THOUSANDS = 1_000
    MILLIONS = 1_000_000
    BILLIONS = 1_000_000_000

    @classmethod
    def detect(cls, text: str) -> 'Scale':
        """
        Detect scale from text like 'in thousands' or 'in millions'.

        Uses word boundary matching to avoid false positives.
        Prioritizes larger units (billions > millions > thousands).
        """
        if _SCALE_BILLIONS.search(text):
            return cls.BILLIONS
        elif _SCALE_MILLIONS.search(text):
            return cls.MILLIONS
        elif _SCALE_THOUSANDS.search(text):
            return cls.THOUSANDS
        return cls.UNITS

    def __str__(self) -> str:
        return self.name.lower()


class StatementType(Enum):
    """Classification of financial statement tables."""
    INCOME_STATEMENT = "income_statement"
    BALANCE_SHEET = "balance_sheet"
    CASH_FLOW = "cash_flow"
    SEGMENT_DATA = "segment_data"
    EPS_RECONCILIATION = "eps_reconciliation"
    GAAP_RECONCILIATION = "gaap_reconciliation"
    KEY_METRICS = "key_metrics"
    GUIDANCE = "guidance"
    DEFINITIONS = "definitions"
    UNKNOWN = "unknown"


class RowType(Enum):
    """Classification of individual rows in a financial table."""
    AMOUNT = "amount"           # Dollar amounts (revenue, expenses, income)
    PER_SHARE = "per_share"     # Per-share values (EPS, dividends per share)
    SHARES = "shares"           # Share counts (outstanding, weighted average)
    PERCENTAGE = "percentage"   # Ratios and percentages (margins, rates)
    OTHER = "other"             # Labels, headers, or unclassifiable rows


# Keywords for statement classification
# "Strong" keywords score 2 (single match is sufficient for classification).
# Regular keywords score 1 (need 2+ matches). Total score >= 2 triggers match.
_STRONG_KEYWORDS = {
    StatementType.INCOME_STATEMENT: [
        'gross profit', 'operating income', 'operating loss',
        'income before taxes', 'income before provision',
        'income from operations', 'loss from operations',
        'provision for income taxes', 'income tax expense',
        'diluted earnings per share', 'diluted loss per share',
    ],
    StatementType.BALANCE_SHEET: [
        'total assets', 'total liabilities',
        "stockholders' equity", "shareholders' equity",
    ],
    StatementType.CASH_FLOW: [
        'cash flows from operating', 'cash flows from investing',
        'cash flows from financing',
        'net cash provided by operating', 'net cash used in operating',
        'net cash provided by investing', 'net cash used in investing',
        'net cash provided by financing', 'net cash used in financing',
        'net cash provided by (used in)',
    ],
}

_STATEMENT_KEYWORDS = {
    StatementType.INCOME_STATEMENT: [
        'net revenue', 'gross profit', 'operating income', 'cost of sales',
        'operating expenses', 'income before taxes', 'provision for taxes',
        'net sales', 'total revenues', 'total revenue', 'cost of revenue',
        'cost of goods sold', 'income from operations', 'net income',
        'net interest income', 'total interest income', 'income tax expense',
        'selling, general', 'revenue', 'net loss', 'operating loss',
        'diluted earnings', 'basic earnings', 'earnings per share',
        'loss per share', 'interest expense', 'noninterest income',
        'noninterest expense', 'loss from operations', 'loss before',
        'pretax income', 'pre-tax income', 'income before provision',
        'provision for credit', 'provision for income',
        'net earnings', 'diluted eps', 'basic eps',
        'eps (diluted)', 'eps (basic)', 'reported sales',
        'cost of products sold', 'sales to customers',
    ],
    StatementType.BALANCE_SHEET: [
        'total assets', 'total liabilities', 'stockholders', 'current assets',
        'current liabilities', 'property, plant', 'accounts receivable',
        'accounts payable', 'long-term debt', 'total equity',
        "shareholders' equity",
    ],
    StatementType.CASH_FLOW: [
        'cash flows', 'operating activities', 'investing activities',
        'financing activities', 'cash and cash equivalents, beginning',
        'cash and cash equivalents, end', 'depreciation and amortization',
        'capital expenditures', 'net cash provided by', 'net cash used in',
        'cash at beginning', 'cash at end of period',
    ],
    StatementType.SEGMENT_DATA: [
        'client computing', 'data center', 'foundry', 'segment revenue',
        'business unit', 'operating segment'
    ],
    StatementType.EPS_RECONCILIATION: [
        'gaap earnings per share', 'non-gaap earnings per share',
        'earnings (loss) per share attributable', 'diluted eps'
    ],
    StatementType.GAAP_RECONCILIATION: [
        'gaap to non-gaap', 'reconciliation', 'non-gaap adjustment'
    ],
    StatementType.GUIDANCE: [
        'outlook', 'guidance', 'q1 2026', 'q2 2026', 'q3 2026', 'q4 2026',
        'first quarter', 'next quarter'
    ],
    StatementType.DEFINITIONS: [
        'definition', 'usefulness to management', 'non-gaap adjustment or measure'
    ],
}

# Title/header patterns for high-confidence classification
_TITLE_PATTERNS = {
    StatementType.INCOME_STATEMENT: [
        'statement of operations', 'statement of income', 'statement of earnings',
        'results of operations', 'statements of operations', 'statements of income',
        'statements of earnings', 'income statement', 'profit and loss',
        'consolidated results', 'summary of operations', 'operating results',
    ],
    StatementType.BALANCE_SHEET: [
        'balance sheet', 'financial position', 'financial condition',
    ],
    StatementType.CASH_FLOW: [
        'cash flow', 'cash flows',
    ],
}

_ROW_TYPE_PATTERNS = {
    RowType.PER_SHARE: [
        'per share', 'per common share', 'per diluted share', 'per basic share',
        'earnings per share', 'loss per share', 'income per share',
        'per ads', 'per ordinary share', 'per adr',
    ],
    RowType.SHARES: [
        'shares outstanding', 'shares used', 'weighted average',
        'weighted-average', 'share count', 'number of shares',
        'diluted shares', 'basic shares', 'common shares',
    ],
    RowType.PERCENTAGE: [
        'margin', 'as a percentage', 'as a % of', 'effective tax rate',
        'growth rate', 'yield',
    ],
}


# A row that goes into a per-share figure and is not one: "Shares used to compute basic net
# income per share", "Net income for diluted earnings per share calculation"
_PER_SHARE_INPUT = re.compile(
    r'\bused\s+(?:in|to|for)\b.*(?:\bper\b.*\bshare\b|\beps\b|\bper\s+ads\b)'
    r'|\bfor\b.*(?:\bper\b.*\bshare\b|\beps\b).*\b(?:calculation|computation)\b'
    r'|\b(?:numerator|denominator)\b', re.IGNORECASE)
# The same without "calculation": "Net income available for basic earnings per share"
_FOR_PER_SHARE = re.compile(r'\bfor\s+(?:basic|diluted)\b.*(?:\bper\b.*\bshare\b|\beps\b)', re.IGNORECASE)
_PER_SHARE = re.compile(r'\bper\b.*\bshare\b|\beps\b|\bper\s+ads\b', re.IGNORECASE)
_SHARES_WORD = re.compile(r'\bshares\b|\badss?\b|\bweighted[\s-]average\b|\bdenominator\b|\bdilutive\s+securities\b',
                          re.IGNORECASE)
# An income line, and a heading over the working of a per-share figure
_INCOME_LINE = re.compile(r'^(?:(?:adjusted|non-gaap|gaap)\s+)*(?:net\s+)?\(?(?:income|earnings|loss)\b', re.IGNORECASE)
_PER_SHARE_WORKING = re.compile(r'\b(?:calculation|computation)\b.*\bper\b.*\bshare\b'
                                r'|\bper\b.*\bshare\b.*\b(?:calculation|computation)\b', re.IGNORECASE)


def _per_share_input(label: str, parent_context: str) -> Optional[RowType]:
    """SHARES or AMOUNT for a row that is an input of a per-share figure, else None.

    The label holds "per share", so it was typed as one: Adobe's 459 million shares came out
    as 459 USD/shares.
    """
    if len(label) > 200 or len(parent_context or '') > 200:
        return None  # not a caption, and the patterns backtrack over long text
    m = _PER_SHARE_INPUT.search(label)
    # Other ratios have one too: Palomar's "Denominator: Net earned premiums" is an amount
    if m and m.group(0).lower() in ('numerator', 'denominator') and not (
            _PER_SHARE.search(label) or _PER_SHARE.search(parent_context or '')
            or _SHARES_WORD.search(label[:m.start()] + label[m.end():])):
        m = None
    if m:
        what = label[:m.start()] or m.group(0)
        # "Net cash provided by (used in) operating activities per share" is a per-share figure
        if not _PER_SHARE.search(what) and not re.search(r'\bcash\b', what, re.IGNORECASE):
            return RowType.SHARES if _SHARES_WORD.search(what) else RowType.AMOUNT
    m = _FOR_PER_SHARE.search(label)
    if m and not _PER_SHARE.search(label[:m.start()]):
        if _SHARES_WORD.search(label[:m.start()]):
            return RowType.SHARES
        if _INCOME_LINE.match(label):
            return RowType.AMOUNT
    # Accenture lists net income under "CALCULATION OF EARNINGS PER SHARE:"
    if _PER_SHARE_WORKING.search(parent_context or '') and _INCOME_LINE.match(label) and not _PER_SHARE.search(label):
        return RowType.AMOUNT
    return None


def _classify_row_type(label: str, parent_context: str = '') -> RowType:
    """Classify a row's type based on its label text and optional parent context.

    When HTML tables have hierarchical labels like:
        Earnings per share:
          Basic          $2.85
          Diluted        $2.84
    the parent "Earnings per share:" is passed as parent_context for "Basic"/"Diluted".
    """
    label_lower = label.lower()
    per_share_input = _per_share_input(' '.join(label.split()), parent_context)
    if per_share_input is not None:
        return per_share_input
    # Check the label itself first
    for row_type, patterns in _ROW_TYPE_PATTERNS.items():
        for pattern in patterns:
            if pattern in label_lower:
                return _type_of_average(label, row_type)
    if re.search(r'\beps\b', label_lower):
        return RowType.PER_SHARE
    # If no match but we have parent context, classify using parent
    # Check SHARES before PER_SHARE to handle parents like
    # "Shares used in computing earnings per share:" (contains both patterns)
    if parent_context:
        parent_lower = parent_context.lower()
        # Priority order: SHARES, then PER_SHARE, then others
        priority_order = [RowType.SHARES, RowType.PER_SHARE, RowType.PERCENTAGE]
        for row_type in priority_order:
            patterns = _ROW_TYPE_PATTERNS.get(row_type, [])
            for pattern in patterns:
                if pattern in parent_lower:
                    return _type_of_average(parent_context, row_type)
    return RowType.AMOUNT


_AVERAGE_OF = re.compile(r'\bweighted[\s-]average\b[^.;]{0,80}?\b(price|rate)\b', re.IGNORECASE)


def _type_of_average(text: str, row_type: RowType) -> RowType:
    """``row_type``, unless a "weighted average" typed as shares is of a price or a rate.

    "Weighted average repurchase price" and "Weighted average effective interest rate" count
    no shares, so they must not take the unit the shares are stated in.
    """
    m = _AVERAGE_OF.search(text) if row_type == RowType.SHARES else None
    if not m:
        return row_type
    return RowType.PER_SHARE if m[1].lower() == 'price' else RowType.PERCENTAGE


# A thousands separator ("45,043"): a percentage never prints one
_THOUSANDS_GROUP = re.compile(r'\d,\d{3}(?!\d)')
_CURRENCY_SYMBOLS = ('$', '€', '£', '¥')


def _row_marks(cells: List[str]) -> Optional[str]:
    """What a row's value cells say about its unit, beside the label (GH #2079).

    "percent" when every number carries a "%" and none a currency symbol (Nike's "% of
    revenues" 32.4%); "amount" when no cell carries either and a number has a thousands
    separator (Microsoft's "Gross margin" 45,043); otherwise None, and the label decides.
    """
    numbers = [c for c in cells if isinstance(_parse_numeric(c), float)]
    if not numbers:
        return None
    percent = ['%' in c for c in numbers]
    currency = any(sym in c for c in numbers for sym in _CURRENCY_SYMBOLS)
    if all(percent) and not currency:
        return "percent"
    if not any(percent) and not currency and any(_THOUSANDS_GROUP.search(c) for c in numbers):
        return "amount"
    return None


def _row_type_from_cells(row_type: RowType, marks: Optional[str]) -> RowType:
    """Correct a label-based row type with the row's cell marks.

    The label alone cannot settle "Gross margin", a dollar line at Apple and a percentage at
    Nike, and "% of revenues" matched no percentage pattern, so it was scaled as dollars.
    """
    if marks == "percent":
        return RowType.PERCENTAGE
    if marks == "amount" and row_type == RowType.PERCENTAGE:
        return RowType.AMOUNT
    return row_type


_PERCENTAGE_COLUMN = re.compile(
    r'\bpercentage\b'
    r'|\b(?:effective\s+)?tax\s+rate\b'
    r'|\b(?:gross|operating|profit|net|ebitda|pretax|pre-tax|contribution)\s+(?:profit\s+|income\s+)?margin\b',
    re.IGNORECASE,
)
_CURRENCY_OR_SCALE_COLUMN = re.compile(
    r'\$|€|£|¥|\busd\b|\beur\b|\bgbp\b|\bjpy\b|\bdollars?\b|\byen\b|\beuros?\b'
    r'|\bin\s+(?:millions|billions|thousands)\b',
    re.IGNORECASE,
)
_AMOUNT_OR_CURRENCY_COLUMN = re.compile(
    r'\$|€|£|¥|\bamount\b|\busd\b|\beur\b|\bgbp\b|\bjpy\b|\bcad\b|\bchf\b'
    r'|\bdollars?\b|\byen\b|\beuros?\b|\bpounds?\b',
    re.IGNORECASE,
)
_SHARES_COLUMN = re.compile(
    r'\b(?:weighted[\s-]average\s+(?:diluted\s+|basic\s+)?shares'
    r'|(?:basic|diluted|common|diluted\s+common)\s+shares'
    r'|share\s+count)\b',
    re.IGNORECASE,
)


_EXCEPT_CLAUSE = re.compile(r'\bexcept\b[^,;)]*', re.IGNORECASE)


def _column_unit_type(header: str) -> Optional[RowType]:
    """Explicit unit-based RowType when a column header names a unit, else None (GH #2178).

    Columns such as "Effective Tax Rate", "Operating Profit Margin", "Profit per Share",
    "Earnings per share - diluted", or "Diluted Shares" declare the unit of their values.
    Change columns ("% Change", "Inc/(Dec)") return None because they are already excluded.
    Headers with exception clauses such as "($ billions, except EPS)" or
    "(in millions, except per share data)" do not declare a unit.
    """
    if _is_change_column(header):
        return None
    text = _EXCEPT_CLAUSE.sub(' ', ' '.join(str(header).split()))
    per_share_input = _per_share_input(text, '')
    if per_share_input is not None:
        return per_share_input
    if _classify_row_type(text) == RowType.PER_SHARE:
        return RowType.PER_SHARE
    if _SHARES_COLUMN.search(text) and not _AMOUNT_OR_CURRENCY_COLUMN.search(text):
        return RowType.SHARES
    if _PERCENTAGE_COLUMN.search(text) and not _CURRENCY_OR_SCALE_COLUMN.search(text):
        return RowType.PERCENTAGE
    return None


# ── Period header parsing ──────────────────────────────────────────────────

# A month written out or cut short, the full names first so "June" is not read as "Jun"
_MONTH_NAME = (
    r'(?:January|February|March|April|May|June|July|August|September|October|November|December'
    r'|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)'
)

# A period-end date: "June 30, 2025", "Dec 27, 2025" or "11/30/2024"
_DATE = (
    r'(?:(?P<month>[A-Za-z]+)\.?\s+(?P<day>\d{1,2}),?\s*(?P<year>\d{4})'
    r'|(?P<mm>\d{1,2})/(?P<dd>\d{1,2})/(?P<yyyy>\d{4}))'
)

# Regex for "Three Months Ended June 30, 2025" style headers. Plurals ("Quarters Ended",
# "Years Ended"), "Fiscal Year Ended" and week counts ("12 Weeks Ended") are written too (GH #2076).
_DURATION_HEADER = re.compile(
    r'(?:(?P<word>Three|Six|Nine|Twelve)\s+Months|(?P<n>\d+)\s+Months|(?P<weeks>\d+)\s+Weeks|'
    r'(?P<qy>Quarters?|(?:Fiscal\s+)?Years?))\s+'
    r'Ended\s*[-–—]?\s*' + _DATE,
    re.IGNORECASE,
)

# Regex for bare date headers like "December 31, 2024", "Oct 3, 2026" or "11/30/2024"
_BARE_DATE = re.compile(
    r'^(?:(?P<month>' + _MONTH_NAME + r')\.?\s+(?P<day>\d{1,2}),?\s*(?P<year>\d{4})'
    r'|(?P<mm>\d{1,2})/(?P<dd>\d{1,2})/(?P<yyyy>\d{4}))$',
    re.IGNORECASE,
)

# A footnote marker between the words of a header: "Three Months Ended (1) - February 2, 2025"
_FOOTNOTE_MARKER = re.compile(r'\s*\(\d{1,2}\)')
# Footnote marks as printed: "1", "a", "(1)", "(a)", "(1)(2)", "1, 2". Not the "st" of "31st"
_FOOTNOTE_MARKS = re.compile(r'\(?(?:\d{1,2}|[a-zA-Z])\)?(?:(?:\s*,\s*|\s+|(?<=\))(?=\())\(?(?:\d{1,2}|[a-zA-Z])\)?)*')
_FOOTNOTE_LETTER = re.compile(r'[a-zA-Z]')

# Headers that name a fiscal quarter or year without a date: "Q4 - 2024", "4Q24", "Q4 FY25",
# "Fourth-Quarter - 2024", "Full Year - 2024", "Fiscal 2025 - Q2" (GH #2076), "FY24" (GH #2082).
# The whole header must match, so "4Q23 - O/(U) %" or "Q4 - % Change" stays unparsed.
_ORDINAL_QUARTERS = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4,
                     '1st': 1, '2nd': 2, '3rd': 3, '4th': 4}
_FISCAL_LABELS = [
    re.compile(r'^Q(?P<q>[1-4])\s*-?\s*(?:FY\s*)?(?P<y>\d{4}|\d{2})$', re.IGNORECASE),
    re.compile(r'^(?P<q>[1-4])Q\s*-?\s*(?P<y>\d{4}|\d{2})$', re.IGNORECASE),
    re.compile(r'^(?P<ordinal>First|Second|Third|Fourth|1st|2nd|3rd|4th)[\s-]+Quarter\s*-?\s*'
               r'(?:Fiscal\s+|FY\s*)?(?P<y>\d{4}|\d{2})$', re.IGNORECASE),
    re.compile(r'^Fiscal\s+(?P<y>\d{4})\s*-\s*Q(?P<q>[1-4])$', re.IGNORECASE),
    re.compile(r'^(?:Full[\s-]+Year|Fiscal\s+Year)\s*-?\s*(?P<y>\d{4})$', re.IGNORECASE),
    re.compile(r'^FY\s*-?\s*(?P<y>\d{4}|\d{2})$', re.IGNORECASE),
]

# The word under the quarter where each period has an amount and a change column, with its
# footnote letter: TSMC's "3Q26" over "Amount" and a raised "a" reads "3Q26 Amounta".
_AMOUNT_SUBHEADER = re.compile(r'\s+(?:-\s+)?Amounts?[a-z]?$')

_MONTH_NUMBERS = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4,
    'may': 5, 'june': 6, 'july': 7, 'august': 8,
    'september': 9, 'october': 10, 'november': 11, 'december': 12,
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4,
    'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'sept': 9,
    'oct': 10, 'nov': 11, 'dec': 12,
}

_WORD_TO_MONTHS = {
    'three': 3, 'six': 6, 'nine': 9, 'twelve': 12,
}


def _match_date(m) -> Optional[date]:
    """The period-end date a _DURATION_HEADER or _BARE_DATE match names, or None."""
    try:
        if m.group('mm'):
            return date(int(m.group('yyyy')), int(m.group('mm')), int(m.group('dd')))
        month_num = _MONTH_NUMBERS.get(m.group('month').lower())
        if month_num is None:
            return None
        return date(int(m.group('year')), month_num, int(m.group('day')))
    except ValueError:
        return None


def _weeks_to_months(weeks: int) -> int:
    """The quarter count a week-based period stands for: 12-16 weeks is a quarter, 52-53 a year."""
    for limit, months in ((17, 3), (28, 6), (41, 9), (54, 12)):
        if weeks <= limit:
            return months
    return round(weeks / 4.345)


def _parse_fiscal_label(header: str) -> Optional[Dict[str, object]]:
    """A header that names a fiscal period without dates: fiscal year and period, no dates.

    Turning "Q4 - 2024" into dates needs the company's fiscal calendar (GH #2074), so
    period_start and period_end stay None.
    """
    header = _AMOUNT_SUBHEADER.sub('', header)
    for pattern in _FISCAL_LABELS:
        m = pattern.match(header)
        if not m:
            continue
        year = int(m.group('y'))
        if year < 100:
            year += 2000
        groups = m.groupdict()
        if groups.get('ordinal'):
            # A case-insensitive match can lower to a word not in the table ("FİRST")
            quarter = _ORDINAL_QUARTERS.get(groups['ordinal'].lower())
            if quarter is None:
                continue
        elif groups.get('q'):
            quarter = int(groups['q'])
        else:
            quarter = None
        return {
            'period_type': 'duration',
            'period_start': None,
            'period_end': None,
            'fiscal_year': year,
            'fiscal_period': f'Q{quarter}' if quarter else 'FY',
            'duration_months': 3 if quarter else 12,
        }
    return None


def _align_duration_start(header: str, period_info: Dict[str, object],
                          instant_dates: Tuple[date, ...]) -> Dict[str, object]:
    """Correct the start of a 52/53-week period whose header gives no week count.

    "Three Months Ended December 28, 2024" is not a calendar quarter: it began the day after
    the prior period end, September 28, 2024, not on October 1. The release's own balance-sheet
    columns carry that prior period end, so the start is the day after the single instant date
    whose gap to the period end fits the duration. No such date means no start (None), rather
    than a calendar-month guess.
    """
    period_end = period_info['period_end']
    # A start the header's own week count gave is exact; so is one a caller already aligned
    if (period_info['period_type'] != 'duration' or period_end is None
            or period_info.get('start_from_weeks')):
        return period_info
    months = period_info['duration_months']
    lo, hi = 28 * months, 31 * months + 7
    prior = {d for d in instant_dates if d < period_end and lo <= (period_end - d).days <= hi}
    if len(prior) == 1:
        return {**period_info, 'period_start': min(prior) + timedelta(days=1)}
    if (period_end + timedelta(days=1)).day == 1:
        return period_info  # a month-end period with no single anchor: first-of-month is exact
    return {**period_info, 'period_start': None}


# Statements whose amounts cover a period, so a date alone does not say what they cover
_FLOW_STATEMENTS = (StatementType.INCOME_STATEMENT, StatementType.CASH_FLOW)


def _parse_period_header(header: str) -> Dict[str, object]:
    """Parse a column header into period components.

    Returns dict with keys: period_type, period_start, period_end,
    fiscal_year, fiscal_period, duration_months.
    All values are None if the header cannot be parsed.
    """
    empty = {
        'period_type': None, 'period_start': None, 'period_end': None,
        'fiscal_year': None, 'fiscal_period': None, 'duration_months': None,
    }

    header = header.strip()
    if not header or header.startswith('Col_'):
        return empty
    header = _FOOTNOTE_MARKER.sub('', header)
    header = re.sub(r'\s+', ' ', header).strip()
    # A header built from stacked rows joins them with " - ": "September 30, - 2025"
    # (the day must start a word, or "Q4 - 2024" would read as "Q4, 2024")
    header = re.sub(r'\b(\d{1,2}),?\s*-\s*((?:19|20)\d{2})\b', r'\1, \2', header)
    # A banner over the date row ("(Unaudited)", "As of") is joined the same way and says
    # nothing about the period: "(Unaudited) - October 4, 2026" is October 4, 2026 (GH #2195)
    header = re.sub(r'^(?:\(\s*unaudited\s*\)|unaudited|as of)\s*-\s*', '', header, flags=re.IGNORECASE)

    # Try duration pattern first
    m = _DURATION_HEADER.search(header)
    if m:
        period_end = _match_date(m)
        if period_end is None:
            return empty
        month_num = period_end.month
        year = period_end.year

        # Determine duration in months
        word = (m.group('word') or '').lower()
        qy = (m.group('qy') or '').lower()
        n_str = m.group('n')
        # A count of 0, or one too long to be a period, is not read ("0 Months Ended", or
        # "200000 Weeks Ended", which would overflow the date arithmetic below)
        count = n_str or m.group('weeks')
        if count is not None and (len(count) > 6 or int(count) == 0):
            return empty
        weeks = int(m.group('weeks')) if m.group('weeks') else None
        if word in _WORD_TO_MONTHS:
            duration_months = _WORD_TO_MONTHS[word]
        elif n_str:
            duration_months = int(n_str)
        elif weeks:
            duration_months = _weeks_to_months(weeks)
        elif qy.startswith('quarter'):
            duration_months = 3
        elif qy:
            duration_months = 12
        else:
            duration_months = 3  # default

        try:
            if weeks:
                # A week count is exact: 12 weeks ended February 16, 2025 began November 25, 2024
                period_start = period_end - timedelta(days=7 * weeks - 1)
            else:
                # Go back duration_months, day 1: 3 months ended June 30 → start April 1
                start_year, start_month = divmod(year * 12 + month_num - duration_months, 12)
                period_start = date(start_year, start_month + 1, 1)
        except (ValueError, OverflowError):
            return empty  # a start before year 1

        fiscal_year = period_end.year
        fiscal_period = _duration_to_fiscal_period(duration_months, month_num)

        return {
            'period_type': 'duration',
            'period_start': period_start,
            'period_end': period_end,
            'fiscal_year': fiscal_year,
            'fiscal_period': fiscal_period,
            'duration_months': duration_months,
            # True when the week count in the header itself gave period_start (GH #2166)
            'start_from_weeks': bool(weeks),
        }

    # Try bare date (instant / balance sheet)
    m = _BARE_DATE.match(header)
    if m:
        period_end = _match_date(m)
        if period_end is None:
            return empty
        return {
            'period_type': 'instant',
            'period_start': None,
            'period_end': period_end,
            'fiscal_year': period_end.year,
            'fiscal_period': None,
            'duration_months': None,
        }

    return _parse_fiscal_label(header) or empty


def _duration_to_fiscal_period(duration_months: int, end_month: int) -> str:
    """Map duration and ending month to fiscal period label."""
    if duration_months >= 12:
        return 'FY'
    if duration_months == 3:
        q_map = {3: 'Q1', 6: 'Q2', 9: 'Q3', 12: 'Q4'}
        return q_map.get(end_month, f'Q{(end_month - 1) // 3 + 1}')
    if duration_months == 6:
        return 'H1' if end_month <= 6 else 'H2'
    if duration_months == 9:
        return '9M'
    return f'{duration_months}M'


_FISCAL_YEAR_END = re.compile(r'(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])')

# A 52/53-week year closes on the weekday nearest its nominal end, so it can close up to a
# week after the month-day in the filing header: Costco's "0831" year closed on 2023-09-03.
_YEAR_END_DRIFT = timedelta(days=7)
_DAYS_PER_QUARTER = 365.25 / 4


def _validate_fiscal_year_end(fiscal_year_end: Optional[str]) -> Optional[str]:
    """The fiscal year end as "MMDD" (Microsoft: "0630"), or None; anything else raises."""
    if fiscal_year_end is None:
        return None
    if not isinstance(fiscal_year_end, str) or not _FISCAL_YEAR_END.fullmatch(fiscal_year_end):
        from edgar.exceptions import ValidationError
        raise ValidationError(f"fiscal_year_end must be a 'MMDD' string such as '0630', got {fiscal_year_end!r}",
                              parameter='fiscal_year_end', invalid_value=fiscal_year_end,
                              suggestions=["'0630' (June 30)", "'1231' (December 31)"])
    return fiscal_year_end


def _nominal_year_end(year: int, fiscal_year_end: str) -> date:
    """The fiscal year end's month-day in ``year`` ("0229" is February 28 outside leap years)."""
    month, day = int(fiscal_year_end[:2]), int(fiscal_year_end[2:])
    return date(year, month, min(day, monthrange(year, month)[1]))


def _fiscal_labels(period_end: Optional[date], duration_months: Optional[int],
                   fiscal_year_end: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """fiscal_year and fiscal_period of a period by the company's fiscal calendar (GH #2074).

    The fiscal year is named by the calendar year it ends in, as in
    ``edgar.dates.calculate_fiscal_year_for_label``: Oracle's quarter ended 2024-11-30
    (year end "0531") is FY2025 Q2. The quarter comes from the days since the prior year
    end, not from the end month, so a 52/53-week quarter that closes a few days from a
    month end still counts. A period that doesn't line up with the fiscal calendar (a
    trailing twelve months ending mid-year) keeps its fiscal year but no fiscal period.
    Without a fiscal year end both are None: a calendar guess is not a fiscal label.
    """
    if period_end is None or fiscal_year_end is None:
        return None, None
    year_end = next(end for end in (_nominal_year_end(y, fiscal_year_end)
                                    for y in (period_end.year - 1, period_end.year, period_end.year + 1))
                    if period_end <= end + _YEAR_END_DRIFT)
    prior_end = _nominal_year_end(year_end.year - 1, fiscal_year_end)
    quarters = (period_end - prior_end).days / _DAYS_PER_QUARTER
    quarter = round(quarters)
    # 0.3 of a quarter (27 days) admits Costco's 12-12-12-16-week quarters
    if abs(quarters - quarter) > 0.3 or not 1 <= quarter <= 4:
        return year_end.year, None
    if duration_months is None:
        return year_end.year, None
    periods = {3: f'Q{quarter}', 6: {2: 'H1', 4: 'H2'}.get(quarter), 9: '9M' if quarter == 3 else None,
               12: 'FY' if quarter == 4 else None}
    if duration_months in periods:
        return year_end.year, periods[duration_months]
    return year_end.year, f'{duration_months}M'


# ── Label-to-concept mapping ──────────────────────────────────────────────

_LABEL_CONCEPTS: Dict[str, str] = {
    # Press-release caption (matched case-insensitively) -> us-gaap element (GH #2073).
    #
    # Every value is a non-abstract element in the current us-gaap taxonomy. Where a
    # caption has more than one sound element, the choice is the one most filers use for
    # it (company_count in xbrl/standardization/gaap_mappings.json). An element missing
    # from that file has no count, so its absence is not evidence it is rare
    # (CommonStockValue is the usual "Common stock" element). Two rules come before the
    # count. A caption that names one component maps to that component's element, not
    # to a total that contains it ("Selling expense" is SellingExpense, not
    # SellingAndMarketingExpense), so two rows of one release never overlap. And a bare
    # "Revenue" is the total, Revenues, though the contract-revenue component (its own
    # "Contract revenue" caption) has more filers. A caption with no sound single element
    # is left out and falls back to its PascalCase form with no prefix: "Deferred revenue"
    # (releases show it under both current and non current liabilities, and one element
    # for both would give the two rows the same concept and date), "Operating expenses"
    # (NoninterestExpense fits banks only), "Cost of sales"
    # (filers split between CostOfRevenue and CostOfGoodsAndServicesSold), "Product
    # revenue", "Earnings per share" (basic or diluted) and "Shares outstanding"
    # (basic, diluted or period end).
    #
    # concept_mappings.json is a list of candidate tags per display label, read by
    # MappingStore and the Financials label lists. Its first tag is not a preferred tag,
    # so this table does not read it.

    # Income statement
    'revenue': 'Revenues',
    'contract revenue': 'RevenueFromContractWithCustomerExcludingAssessedTax',
    'operating lease revenue': 'OperatingLeaseLeaseIncome',
    'cost of revenue': 'CostOfRevenue',
    'total cost of revenue': 'CostOfRevenue',
    'cost of goods sold': 'CostOfGoodsAndServicesSold',
    'cost of goods and services sold': 'CostOfGoodsAndServicesSold',
    'cost of goods and services excluding depreciation':
        'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization',
    'direct operating costs': 'DirectOperatingCosts',
    'costs and expenses': 'CostsAndExpenses',
    'gross profit': 'GrossProfit',
    'total operating expenses': 'OperatingExpenses',
    'research and development expense': 'ResearchAndDevelopmentExpense',
    'selling, general and administrative expense': 'SellingGeneralAndAdministrativeExpense',
    'general and administrative expense': 'GeneralAndAdministrativeExpense',
    'selling expense': 'SellingExpense',
    'marketing expense': 'MarketingExpense',
    'operating income': 'OperatingIncomeLoss',
    'nonoperating income/expense': 'NonoperatingIncomeExpense',
    'interest expense': 'InterestExpense',
    'interest expense (operating)': 'InterestExpenseOperating',
    'interest expense (non-operating)': 'InterestExpenseNonoperating',
    'income before tax': 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
    'income before tax from continuing operations':
        'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
    'income tax expense': 'IncomeTaxExpenseBenefit',
    'net income': 'NetIncomeLoss',
    'net income from continuing operations': 'IncomeLossFromContinuingOperations',
    'profit or loss': 'ProfitLoss',
    'net income attributable to noncontrolling interest': 'NetIncomeLossAttributableToNoncontrollingInterest',
    'basic net income available to common shareholders': 'NetIncomeLossAvailableToCommonStockholdersBasic',
    'diluted net income available to common shareholders': 'NetIncomeLossAvailableToCommonStockholdersDiluted',
    'earnings per share (basic)': 'EarningsPerShareBasic',
    'earnings per share (diluted)': 'EarningsPerShareDiluted',
    'shares outstanding (basic)': 'WeightedAverageNumberOfSharesOutstandingBasic',
    'shares outstanding (diluted)': 'WeightedAverageNumberOfDilutedSharesOutstanding',
    'depreciation and amortization': 'DepreciationDepletionAndAmortization',

    # Balance sheet
    'cash and cash equivalents': 'CashAndCashEquivalentsAtCarryingValue',
    'accounts receivable': 'AccountsReceivableNetCurrent',
    'inventory': 'InventoryNet',
    'prepaid expenses': 'PrepaidExpenseCurrent',
    'current marketable securities': 'MarketableSecuritiesCurrent',
    'non current marketable securities': 'MarketableSecuritiesNoncurrent',
    'other current assets': 'OtherAssetsCurrent',
    'total current assets': 'AssetsCurrent',
    'property, plant and equipment': 'PropertyPlantAndEquipmentNet',
    'goodwill': 'Goodwill',
    'intangible assets': 'IntangibleAssetsNetExcludingGoodwill',
    'long-term investments': 'LongTermInvestments',
    'deferred tax assets': 'DeferredIncomeTaxAssetsNet',
    'other assets': 'OtherAssets',
    'other non current assets': 'OtherAssetsNoncurrent',
    'total non current assets': 'AssetsNoncurrent',
    'total assets': 'Assets',
    'accounts payable': 'AccountsPayableCurrent',
    'accrued liabilities': 'AccruedLiabilitiesCurrent',
    'short term debt': 'ShortTermBorrowings',
    'notes payable, current': 'NotesPayableCurrent',
    'other current liabilities': 'OtherLiabilitiesCurrent',
    'total current liabilities': 'LiabilitiesCurrent',
    'long term debt': 'LongTermDebtNoncurrent',
    'notes payable, non current': 'LongTermNotesPayable',
    'other liabilities': 'OtherLiabilities',
    'other non current liabilities': 'OtherLiabilitiesNoncurrent',
    'total non current liabilities': 'LiabilitiesNoncurrent',
    'total liabilities': 'Liabilities',
    'common stock shares outstanding': 'CommonStockSharesOutstanding',
    'common stock shares issued': 'CommonStockSharesIssued',
    'common stock': 'CommonStockValue',
    'preferred stock': 'PreferredStockValue',
    'treasury stock common value': 'TreasuryStockCommonValue',
    'retained earnings': 'RetainedEarningsAccumulatedDeficit',
    'accumulated other comprehensive income/loss': 'AccumulatedOtherComprehensiveIncomeLossNetOfTax',
    'minority interest': 'MinorityInterest',
    "total stockholders' equity": 'StockholdersEquity',
    "total liabilities and stockholders' equity": 'LiabilitiesAndStockholdersEquity',

    # Cash flow statement
    'net cash from operating activities': 'NetCashProvidedByUsedInOperatingActivities',
    'net cash from investing activities': 'NetCashProvidedByUsedInInvestingActivities',
    'net cash from financing activities': 'NetCashProvidedByUsedInFinancingActivities',
    'net change in cash':
        'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect',
    'payments for property, plant and equipment': 'PaymentsToAcquirePropertyPlantAndEquipment',
    'payments of dividends': 'PaymentsOfDividends',
    'tax withholding for share-based compensation': 'PaymentsRelatedToTaxWithholdingForShareBasedCompensation',
    'payments to acquire businesses': 'PaymentsToAcquireBusinessesNetOfCashAcquired',
    'proceeds from issuance of common stock': 'ProceedsFromIssuanceOfCommonStock',
    'proceeds from issuance of long-term debt': 'ProceedsFromIssuanceOfLongTermDebt',
    'proceeds from maturities, prepayments and calls of securities':
        'ProceedsFromMaturitiesPrepaymentsAndCallsOfAvailableForSaleSecurities',
    'proceeds from sale and maturity of other investments': 'ProceedsFromSaleAndMaturityOfOtherInvestments',
    'proceeds from sale of debt securities': 'ProceedsFromSaleOfAvailableForSaleSecuritiesDebt',
    'proceeds from (repayments of) commercial paper': 'ProceedsFromRepaymentsOfCommercialPaper',
}


def _label_to_concept(label: str) -> str:
    """Map a row label to an XBRL concept name.

    A caption in ``_LABEL_CONCEPTS`` (case-insensitive) maps to its us-gaap element,
    e.g. "Cash and cash equivalents" -> "us-gaap:CashAndCashEquivalentsAtCarryingValue".
    Any other label gets a PascalCase form with no prefix ("Adj. EBITDA" -> "AdjEbitda"),
    so a name that is not a us-gaap element never carries the us-gaap prefix.
    """
    element = _LABEL_CONCEPTS.get(label.strip().lower())
    if element is not None:
        return f'us-gaap:{element}'

    return _pascal_case_name(label)


def _pascal_case_name(label: str) -> str:
    """A label's PascalCase form, with no prefix: "Net sales" → "NetSales", "Adj. EBITDA" → "AdjEbitda"."""
    words = re.sub(r'[^a-zA-Z0-9\s]', '', label).split()
    return ''.join(w.capitalize() for w in words) if words else label


# The heading over a cash flow statement's working-capital lines: "Changes in operating assets
# and liabilities:", "Changes in working capital items", "(Increase) decrease in:". One that only
# mentions a change does not count ("Non-cash investing and financing changes:").
_CHANGES_HEADING = re.compile(
    r'\b(?:changes?|increases?|decreases?)\b.*\b(?:assets?|liabilit(?:y|ies)|working[\s-]+capital'
    r'|operating\s+(?:accounts|items|balances))\b'
    r'|^\W*(?:changes?|increases?|decreases?)(?:\W+(?:increases?|decreases?))?\W+in\W*$', re.IGNORECASE)

# The rows that close those lines: "Net cash from operations", "Net increase (decrease) in cash"
_CASH_TOTAL = re.compile(
    r'\bcash\b.*\b(?:operations|operating|investing|financing)\b'
    r'|\b(?:change|increase|decrease)\b.*\bin\s+cash\b', re.IGNORECASE)


def _working_capital_rows(labels, headings) -> List[bool]:
    """For each row of a cash flow statement, whether it is one of the working-capital changes.

    A heading stays in force until the next one, so the block also ends at the first cash
    total: a closing cash balance printed after it is not a change, though its column covers
    the same quarter or year.
    """
    rows, previous, closed = [], None, False
    for i, label in enumerate(labels):
        heading = headings[i] if i < len(headings) else ''
        if heading != previous:
            previous, closed = heading, False
        closed = closed or bool(_CASH_TOTAL.search(str(label)))
        rows.append(not closed and bool(_CHANGES_HEADING.search(heading or '')))
    return rows


def _change_concept(label: str) -> str:
    """The concept for a working-capital change on a cash flow statement (GH #2145).

    The statement repeats balance-sheet captions ("Accounts receivable") for the change in that
    balance, but the caption's concept is an instant balance (``us-gaap:AccountsReceivableNet``).
    The change is named ``ChangeInAccountsReceivable`` instead. The plain PascalCase name would
    not do: a bare name is read as us-gaap, where ``AccountsPayable`` is an instant too. The
    duration elements (``IncreaseDecreaseInAccountsReceivable``) are not used because their
    sign follows the balance, the opposite of the cash-flow figure for an asset, and values are
    kept as printed.
    """
    concept = _label_to_concept(label)
    return f'ChangeIn{_pascal_case_name(label)}' if _is_instant_element(concept) else concept


def _is_instant_element(concept: str) -> bool:
    """Whether the standard taxonomy declares this concept an instant (a balance). A bare name
    is looked up as us-gaap, as ``get_standard_declaration`` reads it."""
    from edgar.xbrl.parsers.concepts import get_standard_declaration
    declaration = get_standard_declaration(concept)
    return declaration is not None and declaration.get('period_type') == 'instant'


# ── Unit mapping from RowType ─────────────────────────────────────────────

_CURRENCIES = {
    'TWD': r'NT\$|\bTWD\b|New Taiwan [Dd]ollars',
    'USD': r'US\$|\bUSD\b|U\.?S\.? [Dd]ollars',
    'EUR': r'€|\bEUR\b|\beuros?\b',
    'CNY': r'\bRMB\b|\bCNY\b|[Rr]enminbi',
    'HKD': r'HK\$|\bHKD\b|Hong Kong [Dd]ollars',
    'JPY': r'\bJPY\b|\byen\b|¥',
}

# A currency the table above does not map. A declaration naming one is reported
# as unknown (None), never as the legacy USD default. Case-sensitive on purpose:
# 'Canadian dollars' and 'GBP' are currencies, 'of dollars' and 'EPS' are not.
_OTHER_CURRENCY = re.compile(
    r'[£₩₹₣₽]|\b[A-Z]{1,2}\$|'
    r'\b(?i:pounds?|sterling|francs?|won|rupees?|pesos?|reais|yuan|rand|zloty|lira|kron[aeo]r?)\b|'
    r'\b(?!US\b)[A-Z][a-z]+ (?i:dollars?)\b|'
    # ISO 4217 codes, listed rather than any three capitals: US notes name
    # metrics like DAU, ARR or FTE in "except per share and DAU data".
    r'\b(?:GBP|CAD|AUD|NZD|CHF|SGD|INR|KRW|BRL|MXN|ZAR|SEK|NOK|DKK|PLN|'
    r'CZK|HUF|TRY|ILS|RUB|ARS|CLP|COP|PEN|IDR|MYR|THB|PHP|VND|SAR|AED)\b'
)

# '(in millions ...', '(Amounts in thousands ...', '(€ in millions ...', '(Unit: NT$ million ...'
# The 'units:' branch starts at '(' or a word boundary, never inside a whitespace run:
# an optional '(' followed by '\s*' made every space a start position, which is
# quadratic on long runs (8,000 spaces took 218 ms).
_UNIT_DECLARATION = re.compile(
    r'(?:(?:\(\s*)?\bunits?\s*:\s*|\(\s*(?:(?P<lead>[^\s()]{1,8})\s+)?in\s+)[^)\n]+', re.I
)


def _currency(text):
    matches = [code for code, pattern in _CURRENCIES.items() if re.search(pattern, text, re.I)]
    return matches[0] if len(matches) == 1 else None


def _names_currency(text):
    return any(re.search(pattern, text, re.I) for pattern in _CURRENCIES.values())


def _declared_currency(declaration, scale):
    """Currency a unit declaration names: a code, None for unknown, USD when it names only a scale."""
    if _names_currency(declaration):
        return _currency(declaration)  # None when it names more than one
    if scale is None or _OTHER_CURRENCY.search(declaration):
        return None
    return 'USD'  # Legacy default when only the scale is named.


def _table_unit_cells(table_node):
    """Short unit cells in a table's caption, header and first rows, e.g. 'Yen in millions'."""
    texts = [getattr(table_node, 'caption', None) or '']
    for row in getattr(table_node, 'headers', None) or []:
        texts.extend(getattr(cell, 'content', '') for cell in row)
    for row in (getattr(table_node, 'rows', None) or [])[:3]:
        texts.extend(getattr(cell, 'content', '') for cell in getattr(row, 'cells', []))
    return [t for t in texts
            if isinstance(t, str) and 0 < len(t) <= 60 and Scale.detect(t) != Scale.UNITS]


def _currency_unit_cell(table_node) -> Optional[str]:
    """The first of a table's own unit cells that names a currency ("(euros in thousands)")."""
    return next((text for text in _table_unit_cells(table_node)
                 if _names_currency(text) or _OTHER_CURRENCY.search(text)), None)


def _table_currency(table_node, context):
    """Currency of one table: its own unit cells first, then the nearest declaration, else USD."""
    unit_cell = _currency_unit_cell(table_node)
    if unit_cell is not None:
        return _currency(unit_cell)
    units = _declared_table_units(context)
    return units[1] if units else 'USD'


def _table_context(table_node, title=None):
    """Read adjacent declarations/notes without assuming a text-only DOM node."""
    node, parent = table_node, getattr(table_node, 'parent', None)
    while (parent is not None and len(getattr(parent, 'children', None) or []) == 1
           and getattr(parent, 'parent', None) is not None):
        node, parent = parent, parent.parent
    siblings = getattr(parent, 'children', None) or []
    position = next((i for i, sibling in enumerate(siblings) if sibling is node), None)
    if position is None:
        return [title or ''], []

    def text(sibling):
        content = getattr(sibling, 'content', None)
        if not isinstance(content, str) or not content.strip():
            getter = getattr(sibling, 'text', None)
            content = getter() if callable(getter) else ''
        return content.strip() if isinstance(content, str) else ''

    # The three blocks above the table. Empty spacer paragraphs among them don't use up the
    # window: it reaches further up for the blocks they displaced, as far as the previous
    # table, whose unit line is its own (GH #2250).
    start = max(0, position - 3)
    before = [text(s) for s in siblings[start:position]]
    if not any(_contains_table(s) for s in siblings[start:position]):
        while start > 0 and sum(bool(b) for b in before) < 3:
            start -= 1
            if _contains_table(siblings[start]):
                break
            before.insert(0, text(siblings[start]))
    after = [text(s) for s in siblings[position + 1:position + 5]]
    return [title or '', *before], [s for s in after if s]


def _declared_table_units(context):
    """Nearest unit declaration, with currency and scale detected independently."""
    for text in reversed(context):
        for match in _UNIT_DECLARATION.finditer(text):
            declaration, lead = match[0], match['lead']
            if lead and not (re.fullmatch(r'amounts?|dollars?', lead, re.I)
                             or lead == '$' or _names_currency(lead) or _OTHER_CURRENCY.search(lead)):
                continue  # '(Shares in thousands)', '(Decrease in ...)' declare no amount unit.
            scale = _amount_scale(declaration)
            scale = scale if scale != Scale.UNITS else None
            if not _names_currency(declaration) and scale is None and not match[0].lstrip('( ').lower().startswith('unit'):
                continue  # E.g. '(in constant currency)' is not an amount unit declaration.
            return declaration, _declared_currency(declaration, scale), scale
    return None


_SHARE_UNIT = re.compile(r'\bshares\s+in\s+(billions|millions|thousands)\b', re.I)
_UNIT_WITHOUT_SHARES = re.compile(r'\bin\s+(billions|millions|thousands)\b', re.I)
_AMOUNT_WORD = re.compile(r'\$|\bdollars?\b|\bamounts?\b', re.I)


def _states_only_share_unit(text):
    """A line like "(unaudited, shares in millions)": a share unit and no amount unit beside it."""
    if not _SHARE_UNIT.search(text):
        return False
    rest = _SHARE_UNIT.sub('', text)
    return not (_UNIT_WITHOUT_SHARES.search(rest) or _AMOUNT_WORD.search(rest))


def _without_share_unit(text):
    """The text without its share unit, so '($ in thousands, shares in millions)' reads as thousands (GH #2226).

    When no other unit is left ('Dollars and shares in millions'), the text is returned whole.
    """
    rest = _SHARE_UNIT.sub(' ', text)
    return rest if Scale.detect(rest) != Scale.UNITS else text


def _amount_scale(text):
    """The scale a text gives for amounts, ignoring a separate share unit."""
    return Scale.detect(_without_share_unit(text))


def _node_text(node, depth=0):
    """Plain text of a DOM node and its descendants (empty when there is none)."""
    content = getattr(node, 'content', None)
    if isinstance(content, str) and content.strip():
        return content
    if depth > 20:
        return ''
    return ' '.join(filter(None, (_node_text(child, depth + 1) for child in getattr(node, 'children', None) or [])))


def _preceding_text(table_node, limit=3000):
    """Text read backwards from a table, nearest first, up to about ``limit`` characters.

    A statement's unit line ("dollars and shares in thousands") often sits in a page
    header several containers above the table, outside the sibling window of
    ``_table_context``.

    A line that states only a share unit ("shares in millions") is left out when both a nearer
    line stating the table's own unit and another table come between it and this one: it belongs
    to that other table (GH #2225). With no table between, the two lines are one caption
    ("(Shares in thousands)" over "(In millions, except per share data)") and it is kept.
    """
    collected, total, node = [], 0, table_node
    passed_unit = passed_table = False
    while node is not None and total < limit:
        parent = getattr(node, 'parent', None)
        siblings = list(getattr(parent, 'children', None) or []) if parent is not None else []
        position = next((i for i, sibling in enumerate(siblings) if sibling is node), None)
        for sibling in reversed(siblings[:position] if position else []):
            text = _node_text(sibling)
            if text and not (passed_unit and passed_table and _states_only_share_unit(text)):
                collected.append(text)
                total += len(text)
                if total >= limit:
                    break
                if _UNIT_WITHOUT_SHARES.search(text) and not re.search(r'\bshares\b', text, re.I):
                    passed_unit = True
            passed_table = passed_table or _contains_table(sibling)
        node = parent
    return collected


def _declared_share_scale(table_node, context):
    """Scale of a share unit the table states ('shares in thousands'), else None.

    The table's own caption, headers and first rows are read first, then the nearest
    surrounding text, then the text just before the table. "$ in millions, shares in
    thousands" yields Scale.THOUSANDS.
    """
    texts = [getattr(table_node, 'caption', None) or '']
    for row in getattr(table_node, 'headers', None) or []:
        texts.extend(getattr(cell, 'content', '') for cell in row)
    for row in (getattr(table_node, 'rows', None) or [])[:3]:
        texts.extend(getattr(cell, 'content', '') for cell in getattr(row, 'cells', []))
    for text in [*texts, *reversed(context), *_preceding_text(table_node)]:
        match = _SHARE_UNIT.search(text) if isinstance(text, str) else None
        if match:
            return Scale.detect(f'in {match[1]}')
    return None


# A year in a caption, with the month and day before it when written: "January 26, 2025", "2023"
_CAPTION_ITEM = re.compile(
    r'(?:(?P<month_day>(?:January|February|March|April|May|June|July|August|September|October|'
    r'November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?\s+\d{1,2}),?\s*)?'
    r'(?P<year>(?:19|20)\d{2})\b', re.IGNORECASE)
_CAPTION_JOIN = re.compile(r'\s*(?:,\s*and|,|and|&)\s*', re.IGNORECASE)
_CAPTION_UNAUDITED = re.compile(r'\s*[-–—]?\s*\(?\s*unaudited\s*\)?\s*$', re.IGNORECASE)
# A column label that is a year, under a group that names no period: "2025", "WORLDWIDE - 2023(a)"
_COLUMN_YEAR = re.compile(
    r'^(?:(?P<group>.+?)\s+-\s+)?(?P<year>(?:19|20)\d{2})\s*(?:\([A-Za-z0-9]{1,2}\))?$')
# A word that names a period or its length: a column group or a caption line holding one is
# not read as naming no period ("Annual - 2024", "TTM - 2024", "ANNUAL RESULTS", "1Q24").
# Dots are taken out first, so "Y.T.D." reads as "YTD".
_PERIOD_WORD = re.compile(
    r'(?:19|20)\d{2}|\b(?:months?|monthly|mos|mths?|weeks?|weekly|wks?|quarters?|quarterly|qtrs?'
    r'|years?|yearly|yrs?|annual(?:ly)?|ytd|qtd|mtd|ttm|ltm|trailing|cumulative|fiscal|ended|half'
    r'|semi-?annual|period|to-?date|predecessor|successor|mo|(?:fy|q[1-4]|[1-4]q|h[12]|[12]h)[a-z0-9]*'
    r'|january|february|march|april|may|june|july|august|september|october|november|december'
    r'|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b', re.IGNORECASE)
_NUMERIC_DATE = re.compile(r'\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b')


def _names_period_word(text: str) -> bool:
    """Whether text names a period, a month or a date, read with its dots taken out and again
    with single letters joined, so "Y.T.D." and "Y-T-D" read as "YTD"."""
    plain = text.replace('.', '')
    joined = re.sub(r'\b(\w)-(?=\w\b)', r'\1', plain)
    return bool(_PERIOD_WORD.search(plain) or _PERIOD_WORD.search(joined) or _NUMERIC_DATE.search(text))


def _caption_period_headers(line: str) -> Dict[int, str]:
    """The period header for each year a table caption names, by year (GH #2082).

    "For the Three Months Ended January 26, 2025 and January 28, 2024" gives 2025 and 2024 a
    three-month period ending on each date; "Three Months Ended December 31, 2024 and 2023"
    gives 2023 the same month and day. "FOURTH-QUARTER 2024 and 2023 - (UNAUDITED)" gives a
    fiscal quarter with no dates. The whole line has to be the caption, so a sentence that
    mentions a period gives nothing, and so does a caption that names two period lengths
    ("Three and Twelve Months Ended"), or one year twice with different dates.
    """
    line = _CAPTION_UNAUDITED.sub('', re.sub(r'\s+', ' ', line)).strip()
    if not line or len(line) > 150 or _names_two_spans(line):
        return {}
    items = list(_CAPTION_ITEM.finditer(line))
    if not items or line[items[-1].end():].strip():
        return {}
    if any(not _CAPTION_JOIN.fullmatch(line[a.end():b.start()]) for a, b in zip(items[:-1], items[1:], strict=True)):
        return {}
    lead = line[:items[0].start()].strip()

    headers: Dict[int, Optional[str]] = {}
    month_day = None
    for item in items:
        year = int(item['year'])
        if items[0]['month_day']:
            if not item['month_day'] and not _month_end_in(month_day, year, lead):
                return {}
            month_day = _full_month_day(item['month_day']) or month_day
            # A span is required: a date alone may be the second line of a split caption
            # ("Three Months Ended" over "December 31, 2024 and 2023"), not a balance date
            phrase = _dated_phrase(f'{lead} {month_day}') if re.search(r'\bended\b', lead, re.I) else None
            header = f'{phrase} - {year}' if phrase else None
            if header and _parse_period_header(header)['period_end'] is None:
                header = None
        else:
            label = re.sub(r'^for\s+the\s+', '', lead, flags=re.IGNORECASE)
            header = f'{label} {year}' if label and not item['month_day'] else None
            if header and _parse_fiscal_label(header) is None:
                header = None
        if header is None:
            return {}
        # The same year twice with different periods can't be paired with a year column
        headers[year] = header if headers.get(year, header) == header else None
    return {year: header for year, header in headers.items() if header}


_MONTH_NAMES = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
                'September', 'October', 'November', 'December')


def _full_month_day(month_day: Optional[str]) -> Optional[str]:
    """A caption's month and day with the month written out: "Dec. 31" -> "December 31"."""
    if not month_day:
        return None
    month_name, day = month_day.replace('.', ' ').split()
    month = _MONTH_NUMBERS.get(month_name.lower())
    return f'{_MONTH_NAMES[month - 1]} {day}' if month else None


def _month_end_in(month_day: Optional[str], year: int, lead: str) -> bool:
    """Whether a bare year after a date ("December 31, 2024 and 2023") can take that month and
    day: only a month end of a month-counted span. A week-based period ("12 Weeks Ended
    February 1, 2025 and 2024") ends on a different day each year."""
    if not month_day or re.search(r'\bweeks?\b', lead, re.IGNORECASE):
        return False
    month_name, day = month_day.split()
    month = _MONTH_NUMBERS.get(month_name.lower())
    return month is not None and int(day) == monthrange(year, month)[1]


def _contains_table(node) -> bool:
    """Whether a block holds a table at any depth. A block too large to walk counts as one."""
    stack, seen = [node], 0
    while stack:
        current = stack.pop()
        seen += 1
        if getattr(current, 'type', None) == NodeType.TABLE or seen > 20_000:
            return True
        stack.extend(getattr(current, 'children', None) or [])
    return False


_RESULTS_TITLE = re.compile(r'\b(?:results|highlights|summary|overview|review|release)\W*$', re.IGNORECASE)
_BALANCE_SHEET_TITLE = re.compile(r'\bbalance\s+sheets?\b|\bfinancial\s+(?:position|condition)\b', re.IGNORECASE)
_AS_OF = re.compile(r'\bas\s+(?:of|at)\b', re.IGNORECASE)


def _caption_headers(table_node) -> Dict[int, str]:
    """The period headers by year from the nearest caption line above a table, read from the
    four blocks before it. The search stops at another table, whose header rows are not a
    caption, and at the first line that names a period without being a caption this reads
    ("TWELVE MONTHS 2024 and 2023", "Three and Twelve Months Ended"), so an older caption
    further up never stands in for it. It also stops at a balance sheet's title: every caption
    this reads is a span, and one above that title belongs to an earlier statement."""
    siblings, position = _siblings_of_table(table_node)
    if position is None:
        return {}
    lines = _lines_above_table(siblings, position)  # (line, block), nearest first
    for i, (line, block) in enumerate(lines):
        if block >= 4:
            break
        headers = _caption_period_headers(line)
        if headers:
            return {} if _caption_is_split(lines, i) else headers
        if _names_period_word(line) or _ANY_MONTH_DAY.search(line) or _BALANCE_SHEET_TITLE.search(line):
            return {}
    return {}


def _siblings_of_table(table_node) -> Tuple[list, Optional[int]]:
    """The siblings holding the table (climbing past single-child wrappers) and its position."""
    node, parent = table_node, getattr(table_node, 'parent', None)
    while (parent is not None and len(getattr(parent, 'children', None) or []) == 1
           and getattr(parent, 'parent', None) is not None):
        node, parent = parent, parent.parent
    siblings = getattr(parent, 'children', None) or []
    position = next((i for i, sibling in enumerate(siblings) if sibling is node), None)
    return siblings, position


_PAGE_FURNITURE = re.compile(r'\(?(?:more|continued)\)?|page|of|\d{1,4}|[-–—]', re.IGNORECASE)


def _grid_width(table_node) -> int:
    """The number of grid columns a table's widest row spans, header rows included."""
    rows = list(table_node.headers or []) + [row.cells for row in table_node.rows]
    return max((sum(max(cell.colspan or 1, 1) for cell in cells) for cells in rows), default=0)


def _figure_and_percent_columns(table_node) -> Tuple[set, set]:
    """The grid columns of a table's body that hold figures, and those that hold a "%" (a
    percent sign in a cell of its own, or at the end of a figure)."""
    figures, percents = set(), set()
    for _label, _end, values in _body_cells(table_node.rows):
        for start, _stop, text in values:
            text = text.strip()
            if text.endswith('%'):
                percents.add(start)
            if any(ch.isdigit() for ch in text):
                figures.add(start)
    return figures, percents


def _continued_headers(table_node, previous):
    """The header rows a table takes from the table it continues, else None (GH #2331).

    A statement that runs over a page break is often printed as one table per page, and only
    the first has header rows: Caterpillar's tax rate reconciliation (Q4 2024 earnings 8-K,
    0000018230-25-000004) continues in three tables whose columns were read as "Col_0" to
    "Col_3", with the "%" after each rate in a column of its own. A table continues
    ``previous``, as (table node, header rows), when it has no header rows, it is the next
    block after that table in the same container with nothing between them but page furniture
    (page numbers, "(more)", "(continued)"), and both span the same number of grid columns and
    lay out their figures alike: its figures sit in grid columns that hold figures above, and
    its "%" signs in the same columns as there. A table with a caption of its own starts a new
    table."""
    if previous is None or table_node.headers or (table_node.caption or '').strip():
        return None
    previous_node, header_rows = previous
    if not header_rows or _grid_width(previous_node) != _grid_width(table_node):
        return None
    figures, percents = _figure_and_percent_columns(table_node)
    previous_figures, previous_percents = _figure_and_percent_columns(previous_node)
    if not figures <= previous_figures or percents != previous_percents:
        return None
    siblings, position = _siblings_of_table(table_node)
    previous_siblings, previous_position = _siblings_of_table(previous_node)
    if (position is None or previous_position is None or siblings is not previous_siblings
            or previous_position >= position):
        return None
    for sibling in siblings[previous_position + 1:position]:
        if _contains_table(sibling) or not all(_PAGE_FURNITURE.fullmatch(word)
                                               for word in _node_text(sibling).split()):
            return None
    return header_rows


def _lines_above_table(siblings, position) -> List[Tuple[str, int]]:
    """Non-empty lines of the four blocks before the table, nearest first, each with its block."""
    lines = []
    for block, sibling in enumerate(reversed(siblings[max(0, position - 5):position])):
        if _contains_table(sibling):
            break
        getter = getattr(sibling, 'text', None)
        text = getter() if callable(getter) else ''
        lines.extend((line.strip(), block) for line in reversed((text or '').splitlines()) if line.strip())
    return lines


def _caption_is_split(lines, i) -> bool:
    """True when the caption at lines[i] continues onto the line above it, so it is not read whole."""
    # A caption split over two lines ("For the Three and" over "Twelve Months Ended
    # December 31, 2024 and 2023") is read whole or not at all
    # (a title over the caption, "Fourth Quarter Results", is not part of it)
    above = lines[i + 1][0] if i + 1 < len(lines) else ''
    return bool(above) and not _RESULTS_TITLE.search(above) and (
        _names_period_word(above) or _ANY_MONTH_DAY.search(above)
        or re.search(r'(?:\b(?:and|or|the|of|for|to)|&|,|-)$', above, re.IGNORECASE) is not None)


def _names_own_period(table_node) -> bool:
    """Whether a table names a period itself: in its <caption>, in a header cell that is not a
    bare year ("Year Ended | 2024 | 2023"), or in a row with no figures ("Full Year"). Rows down
    to the first figures are header rows; below them a heading counts only when all of it is a
    period, or it is short and holds a period word ("Full Year Results (in millions)"), so a
    sentence does not. "As of" and a balance sheet's title count too: the figures are balances,
    and every caption read here is a span."""
    def names(text, heading=False):
        if _COLUMN_YEAR.match(text) or _is_change_column(text):
            return False  # "2024", "Year-over-Year Change"
        if heading and len(re.sub(r'\([^)]*\)', '', text).split()) > 5:
            return _names_period(text)
        return names_balances(text) or _names_period_word(text) or _names_period(text)

    def names_balances(text):
        return bool(_AS_OF.search(text) or _BALANCE_SHEET_TITLE.search(text))

    if table_node.caption and (_names_period_word(table_node.caption) or names_balances(table_node.caption)):
        return True
    in_header = True
    for cells in [*table_node.headers, *(row.cells for row in table_node.rows)]:
        texts = [text for text in (cell.content.strip() for cell in cells) if text]
        if any(_is_numeric_or_currency(text) and not _COLUMN_YEAR.match(text) for text in texts):
            in_header = False
        elif any(names(text, heading=not in_header) for text in texts):
            return True
    return False


def _caption_periods(table_node, columns, statement_type: 'StatementType') -> Dict[str, str]:
    """The period header a table's caption gives each year column, by column label (GH #2082).

    Only a column whose label is a year and names no period gets one: "2025" under "For the
    Three Months Ended January 26, 2025 and January 28, 2024", or "WORLDWIDE - 2024" under
    "FOURTH-QUARTER 2024 and 2023". A column whose label already parses keeps its own period,
    and a change or segment column ("% Change", "Col_8") gets none.

    A wrong period is worse than none, so the caption is not used at all when
    - the table is a balance sheet, or names a period of its own;
    - its years are not the columns' years: under "Years Ended February 1, 2025 and February 3,
      2024", the columns "2024 | 2023" are fiscal years.
    Nor for the columns of a group that holds a year twice, with or without a name: they are
    different slices of that year, and what told them apart was lost.
    """
    if statement_type == StatementType.BALANCE_SHEET:
        return {}
    years: Dict[str, int] = {}
    groups: Dict[str, List[int]] = {}
    for column in map(str, columns):
        m = _COLUMN_YEAR.match(column.strip())
        if not m or _is_change_column(column):
            continue
        group = m['group'] or ''
        if group and (re.search(r'\d', group) or _names_period_word(group) or _names_period(group)):
            continue
        if _parse_period_header(column)['period_type'] is None:
            years[column] = int(m['year'])
            groups.setdefault(group, []).append(int(m['year']))
    if not years or _names_own_period(table_node):
        return {}
    headers = _caption_headers(table_node)
    if set(headers) != set(years.values()):
        return {}
    repeated = {group for group, held in groups.items() if len(held) != len(set(held))}
    return {column: headers[year] for column, year in years.items()
            if (_COLUMN_YEAR.match(column.strip())['group'] or '') not in repeated}


class _EarningsTableProcessor(TableProcessor):
    """Keep HTML footnote evidence until numeric earnings cells are extracted.

    A plain suffix such as '1.2b' or '6,3881' is ambiguous. Only raised markers
    in an otherwise numeric cell are removed, so "6,388" with a raised 1 is not
    63,881. A year loses only a raised letter: the header parser reads "2024(1)".
    The shared HTML parser and the source document remain unchanged.
    """

    def _extract_cell_content(self, elem):
        def is_footnote(node, marks=_FOOTNOTE_MARKS):
            mark = ' '.join((node.text_content() or '').split())
            if len(mark) > 20 or not marks.fullmatch(mark):
                return False
            style = node.get('style', '')
            return (node.tag == 'sup'
                    or re.search(r'(?:^|;)\s*vertical-align\s*:\s*super\b', style, re.I)
                    or (re.search(r'(?:^|;)\s*position\s*:\s*relative\b', style, re.I)
                        and re.search(r'(?:^|;)\s*top\s*:\s*-\s*\d', style, re.I)))

        for marks in (_FOOTNOTE_MARKS, _FOOTNOTE_LETTER):
            if not any(is_footnote(node, marks) for node in elem.iterdescendants()):
                break
            cleaned = deepcopy(elem)
            for node in list(cleaned.iterdescendants()):
                if node.getparent() is not None and is_footnote(node, marks):
                    node.drop_tree()  # Preserve tails, including a closing parenthesis.
            text = super()._extract_cell_content(cleaned)
            if isinstance(_parse_numeric(text), float) and (marks is _FOOTNOTE_LETTER or not _is_bare_year(text)):
                return text
        return super()._extract_cell_content(elem)


_ROW_TYPE_UNITS = {
    RowType.AMOUNT: 'USD',
    RowType.PER_SHARE: 'USD/shares',
    RowType.SHARES: 'shares',
    RowType.PERCENTAGE: 'pure',
    RowType.OTHER: 'USD',
}


@dataclass
class FinancialTable:
    """A parsed financial table from an earnings release."""

    dataframe: pd.DataFrame
    """The parsed table data as a DataFrame."""

    scale: Scale = Scale.UNITS
    """Detected scale factor (thousands, millions, etc.)."""

    title: Optional[str] = None
    """Table title if detected."""

    statement_type: StatementType = StatementType.UNKNOWN
    """Classified statement type."""

    periods: List[str] = field(default_factory=list)
    """Period labels found in the table."""

    raw_index: int = 0
    """Original index in document (for debugging)."""

    row_types: Union[dict, list] = field(default_factory=list)
    """List of RowType by position, or legacy dict of label → RowType."""

    currency: Optional[str] = 'USD'
    """Reported currency. USD remains the legacy default; an explicit unknown is None."""

    share_scale: Optional[Scale] = None
    """Scale of a stated share unit ("shares in thousands"), or None when the table states none (GH #2179)."""

    def __bool__(self) -> bool:
        """FinancialTable is truthy if it has data."""
        return not self.dataframe.empty

    def get_row_type(self, label: str, position: int = -1) -> RowType:
        """Get the RowType for a given row label or position.

        When position >= 0 and row_types is a list, uses positional lookup
        to correctly handle duplicate labels (e.g., two 'Basic' rows —
        one PER_SHARE, one SHARES).
        """
        if isinstance(self.row_types, list):
            if 0 <= position < len(self.row_types):
                return self.row_types[position]
        if isinstance(self.row_types, dict):
            return self.row_types.get(label, RowType.AMOUNT)
        return RowType.AMOUNT

    def _column_unit_types(self) -> Dict[int, RowType]:
        """Explicit unit-based RowType by column position for non-change columns (GH #2178)."""
        return {
            col_pos: unit_type
            for col_pos, col in enumerate(self.dataframe.columns)
            if (unit_type := _column_unit_type(str(col))) is not None
        }

    def _cell_row_type(
        self,
        label: str,
        pos: int,
        col_pos: int,
        column_unit_types: Optional[Dict[int, RowType]] = None,
        row_marks: Optional[List[Optional[str]]] = None,
    ) -> RowType:
        """Resolve the RowType for cell (pos, col_pos).

        When a table has columns whose headers name a unit ("Effective Tax Rate",
        "Operating Profit Margin", "Earnings per share - diluted", "Diluted Shares"),
        column headers decide the cell type for unit-naming columns, rows whose numeric
        cells all carry '%' stay PERCENTAGE, and share-count rows stay SHARES in columns
        that do not name a unit (GH #2178). Tables with no unit-naming column keep row typing.
        """
        if column_unit_types:
            if row_marks and pos < len(row_marks) and row_marks[pos] == 'percent':
                return RowType.PERCENTAGE
            col_unit = column_unit_types.get(col_pos)
            if col_unit is not None:
                return col_unit
            if self.get_row_type(label, pos) == RowType.SHARES:
                return RowType.SHARES
            return RowType.AMOUNT
        return self.get_row_type(label, pos)

    @property
    def per_share_rows(self) -> pd.DataFrame:
        """Return only per-share rows (EPS, dividends per share, etc.)."""
        mask = [self.get_row_type(str(idx), pos) == RowType.PER_SHARE
                for pos, idx in enumerate(self.dataframe.index)]
        return self.dataframe.loc[mask]

    @property
    def scaled_dataframe(self) -> pd.DataFrame:
        """Return DataFrame with numeric values scaled by the detected scale factor.

        Only AMOUNT cells are scaled. PER_SHARE, SHARES, and PERCENTAGE cells
        are left unchanged since they should not be multiplied by the table's
        scale factor. Columns whose header contains '%' and names no scale
        (YoY/QoQ change columns) are left unchanged too.
        """
        if self.scale == Scale.UNITS:
            return self.dataframe.copy()

        df = self.dataframe.copy()
        column_unit_types = self._column_unit_types()
        row_marks = df.attrs.get('_row_marks') or []
        if len(row_marks) != len(df):
            row_marks = [None] * len(df)

        for col_idx in range(len(df.columns)):
            header = str(df.columns[col_idx])
            if '%' in header and Scale.detect(header) == Scale.UNITS:
                # A percent-change column is not an amount. A header that also names a
                # scale ('(% of change ...) - Sales revenues - Million yen') still is.
                continue
            col_series = df.iloc[:, col_idx]
            numeric = pd.to_numeric(col_series, errors='coerce')
            mask = numeric.notna()
            # Zero out mask for non-amount cells
            for pos, idx in enumerate(df.index):
                if self._cell_row_type(str(idx), pos, col_idx, column_unit_types, row_marks) != RowType.AMOUNT:
                    mask.iloc[pos] = False
            df.iloc[mask.values, col_idx] = numeric[mask] * self.scale.value
        return df

    def __repr__(self) -> str:
        shape = self.dataframe.shape
        type_str = self.statement_type.value
        return f"FinancialTable({type_str}, {shape[0]}×{shape[1]}, scale={self.scale})"

    # =========================================================================
    # Display Methods (Use Case 1: Nice display in SAAS app)
    # =========================================================================

    def to_html(self, include_title: bool = True, classes: str = "financial-table") -> str:
        """
        Export table as HTML for web display.

        Args:
            include_title: Include statement type as caption
            classes: CSS classes for the table element

        Returns:
            HTML string ready for embedding in web pages (XSS-safe)
        """
        df = self._display_dataframe()

        caption = ""
        if include_title:
            title = self.statement_type.value.replace('_', ' ').title()
            if self.scale != Scale.UNITS:
                title += f" (in {self.scale.name.lower()})"
            # XSS protection: escape title before embedding in HTML
            caption = f"<caption>{html_escape(title)}</caption>"

        def format_float(x):
            """Format float with safe integer comparison."""
            if pd.isna(x):
                return "-"
            if abs(x - round(x)) < 1e-9:
                return f"{int(round(x)):,}"
            return f"{x:,.2f}"

        html = df.to_html(classes=classes, na_rep="-", float_format=format_float)

        # Insert caption after opening <table ...> tag
        if caption:
            html = re.sub(r'(<table[^>]*>)', rf'\1\n{caption}', html, count=1)

        return html

    def to_json(self, include_metadata: bool = True) -> str:
        """
        Export table as JSON for API responses.

        Args:
            include_metadata: Include scale, periods, statement_type

        Returns:
            JSON string with data and optional metadata
        """
        import json

        df = self._display_dataframe()

        result = {
            "data": df.to_dict(orient="index")
        }

        if include_metadata:
            result["metadata"] = {
                "statement_type": self.statement_type.value,
                "scale": self.scale.name.lower(),
                "scale_factor": self.scale.value,
                "periods": self.periods,
                "title": self.title,
                "shape": list(self.dataframe.shape)
            }
            result["metadata"]["currency"] = self.currency

        return json.dumps(result, indent=2, default=str)

    # =========================================================================
    # AI Input Methods (Use Case 2: Feed to AI for analysis)
    # =========================================================================

    def to_markdown(self, include_context: bool = True) -> str:
        """
        Export table as Markdown for AI analysis input.

        Produces a compact, AI-friendly format with context about
        what the numbers represent.

        Args:
            include_context: Include header with scale and period info

        Returns:
            Markdown string optimized for AI consumption
        """
        lines = []

        if include_context:
            title = self.statement_type.value.replace('_', ' ').title()
            lines.append(f"## {title}")
            if self.scale != Scale.UNITS:
                lines.append(f"*All values in {self.scale.name.lower()}*")
            lines.append("")

        df = self._display_dataframe()
        lines.append(df.to_markdown())

        return "\n".join(lines)

    def to_context(self, detail: str = 'standard') -> str:
        """
        Returns AI-optimized text representation for language models.

        Produces a compact representation with all necessary context
        for AI analysis, including scale interpretation hints.

        Args:
            detail: Level of detail - 'minimal', 'standard', or 'full'

        Returns:
            String optimized for LLM input
        """
        lines = []

        # Header with context
        title = self.statement_type.value.replace('_', ' ').title()
        lines.append(f"=== {title} ===")

        scale_hint = ""
        currency_units = self.currency or 'currency units'
        if self.scale == Scale.MILLIONS:
            scale_hint = f" (multiply by 1,000,000 for actual {currency_units})"
        elif self.scale == Scale.THOUSANDS:
            scale_hint = f" (multiply by 1,000 for actual {currency_units})"
        elif self.scale == Scale.BILLIONS:
            scale_hint = f" (multiply by 1,000,000,000 for actual {currency_units})"

        if scale_hint:
            lines.append(f"Scale: {self.scale.name}{scale_hint}")

        if self.periods and detail != 'minimal':
            lines.append(f"Periods: {', '.join(str(p) for p in self.periods[:4])}")

        lines.append("")

        # Table format based on detail level
        df = self._display_dataframe()

        if detail == 'minimal':
            # Just key metrics
            key_rows = ['Net revenue', 'Revenue', 'Gross profit', 'Operating income',
                       'Net income', 'Net income (loss)', 'Earnings (loss) per share']
            df_filtered = df[df.index.isin(key_rows) | df.index.str.contains('revenue|income|eps', case=False)]
            if not df_filtered.empty:
                df = df_filtered
            lines.append(df.head(10).to_string())
        elif detail == 'full':
            lines.append(df.to_string())
        else:  # standard
            lines.append(df.head(15).to_string())
            if len(df) > 15:
                lines.append(f"... ({len(df) - 15} more rows)")

        return "\n".join(lines)

    def to_csv(self) -> str:
        """
        Export table as CSV string.

        Returns:
            CSV string with clean column names
        """
        df = self._display_dataframe()
        return df.to_csv()

    # =========================================================================
    # Facts DataFrame (Use Case 4: Merge with XBRL facts)
    # =========================================================================

    def to_facts_dataframe(self, fiscal_year_end: Optional[str] = None,
                           instant_dates: Tuple[date, ...] = ()) -> pd.DataFrame:
        """Convert table to a facts DataFrame matching the EntityFacts.to_dataframe() schema.

        Each row × column cell becomes one record with columns:
        concept, label, value, numeric_value, unit, period_type,
        period_start, period_end, fiscal_year, fiscal_period.

        AMOUNT rows are scaled by the table's scale factor. SHARES rows are scaled
        only when the table states a share unit ("shares in thousands" or "shares in
        millions"), and that stated unit wins over the table scale for them. A table
        that states no share unit, or only "in millions, except per share data", leaves
        SHARES rows unscaled. PER_SHARE and PERCENTAGE rows are never scaled.

        A caption can have two concepts. "Accounts payable" is
        ``us-gaap:AccountsPayableCurrent`` on a balance sheet, but among the working-capital
        changes of a cash flow statement it is ``ChangeInAccountsPayable``, the change over the
        column's period with the sign the release prints. That name is not a us-gaap element, so
        it does not join to XBRL facts: ``IncreaseDecreaseInAccountsPayable`` and its siblings
        carry the sign of the balance instead (GH #2145).

        Args:
            fiscal_year_end: The company's fiscal year end as "MMDD" ("0630" for
                Microsoft). fiscal_year and fiscal_period follow that calendar; without
                it they are None for dated columns (GH #2074).
                ``EarningsRelease.to_facts_dataframe()`` passes the filer's.
            instant_dates: Balance-sheet period ends from the same release. A 52/53-week
                duration column with no week count takes its start from them (GH #2166).

        Raises:
            ValidationError: if fiscal_year_end is not a "MMDD" string.

        In an income or cash flow statement, a column headed by a date alone ("Sep 27, 2026") has
        no period: its amounts cover a span the header does not give (GH #2215).

        A 52/53-week column with no week count in its own header gets no start here unless
        ``instant_dates`` is passed: the release-level method supplies the balance-sheet dates.
        """
        fiscal_year_end = _validate_fiscal_year_end(fiscal_year_end)
        # The period a year column takes from the table's caption, when its label has none
        # (by label, so it follows the column when the DataFrame is reordered)
        caption_periods = self.dataframe.attrs.get('_caption_periods') or {}
        records = []
        df = self.dataframe
        # Each row's concept, and the one it takes in a column that covers a period
        concepts = [_label_to_concept(str(label)) for label in df.index]
        period_concepts = concepts
        if self.statement_type == StatementType.CASH_FLOW:
            changes = _working_capital_rows(df.index, df.attrs.get('_row_parent_contexts', []))
            period_concepts = [_change_concept(str(label)) if change else concept
                               for label, change, concept in zip(df.index, changes, concepts, strict=True)]

        def read_period(header: str) -> Dict[str, object]:
            info = _align_duration_start(header, _parse_period_header(header), instant_dates)
            if info['period_type'] == 'instant' and self.statement_type in _FLOW_STATEMENTS:
                # "Sep 27, 2026" over revenue ends a period whose length the header lost ("Quarter
                # Ended" became the title). It is not a balance on that day (GH #2215)
                info = _parse_period_header('')
            if info['period_end'] is not None:
                # The header's calendar month says nothing about the fiscal quarter (GH #2074)
                fiscal_year, fiscal_period = _fiscal_labels(
                    info['period_end'], info['duration_months'], fiscal_year_end)
                info = {**info, 'fiscal_year': fiscal_year, 'fiscal_period': fiscal_period}
            return info

        # The period of each row's block ("Q4" over the first rows, "Full Year" over the rest),
        # which a bare year column takes instead of one period for the whole column (GH #2183)
        block_periods = df.attrs.get('_row_block_periods') or []
        if len(block_periods) != len(df):
            block_periods = [None] * len(df)

        # When a table has columns whose headers name a unit ("Effective Tax Rate",
        # "Operating Profit Margin", "Earnings per share - diluted"), the column headers
        # decide the type for that table and other columns scale as amounts regardless of
        # the row label (GH #2178). Tables with no such column keep row-based typing.
        column_unit_types = self._column_unit_types()
        row_marks = df.attrs.get('_row_marks') or []
        if len(row_marks) != len(df):
            row_marks = [None] * len(df)

        # Columns are read by position: two periods may share a label ("September 30,")
        for col_pos, col in enumerate(df.columns):
            # A "% Change" column holds percentages, not amounts for a period (GH #1780)
            if _is_change_column(col):
                continue
            column_period = read_period(str(col))
            if column_period['period_type'] is None and str(col) in caption_periods:
                column_period = read_period(caption_periods[str(col)])
            by_block = {block: read_period(f'{block} - {col}') for block in set(block_periods)
                        if block and _is_bare_year(str(col))}

            for pos, idx_label in enumerate(df.index):
                period_info = by_block.get(block_periods[pos], column_period)
                label = str(idx_label)
                row_type = self._cell_row_type(label, pos, col_pos, column_unit_types, row_marks)

                raw_val = df.iloc[pos, col_pos]
                # Skip non-numeric cells (headers, subtitles, NaN)
                numeric_val = None
                if isinstance(raw_val, (int, float)):
                    numeric_val = float(raw_val)
                elif raw_val is not None:
                    try:
                        numeric_val = float(raw_val)
                    except (ValueError, TypeError):
                        pass
                if numeric_val is None:
                    continue

                # AMOUNT rows take the table scale; SHARES rows only a stated share unit (GH #2179)
                if row_type == RowType.AMOUNT and self.scale != Scale.UNITS:
                    numeric_val = numeric_val * self.scale.value
                elif row_type == RowType.SHARES and self.share_scale not in (None, Scale.UNITS):
                    numeric_val = numeric_val * self.share_scale.value

                records.append({
                    'concept': (period_concepts if period_info['period_type'] == 'duration' else concepts)[pos],
                    'label': label,
                    'value': str(raw_val),
                    'numeric_value': numeric_val,
                    'unit': (f'{self.currency}/shares' if self.currency else None)
                    if row_type == RowType.PER_SHARE else self.currency
                    if row_type in (RowType.AMOUNT, RowType.OTHER)
                    else _ROW_TYPE_UNITS[row_type],
                    'period_type': period_info['period_type'],
                    'period_start': period_info['period_start'],
                    'period_end': period_info['period_end'],
                    'fiscal_year': period_info['fiscal_year'],
                    'fiscal_period': period_info['fiscal_period'],
                })

        if not records:
            return pd.DataFrame(columns=[
                'concept', 'label', 'value', 'numeric_value', 'unit',
                'period_type', 'period_start', 'period_end',
                'fiscal_year', 'fiscal_period',
            ])
        return pd.DataFrame(records)

    # =========================================================================
    # AI Cleanup Support (Use Case 3: Standardization)
    # =========================================================================

    def get_raw_labels(self) -> List[str]:
        """
        Get the raw row labels for AI-based standardization.

        Returns:
            List of original row labels as they appear in the filing
        """
        return list(self.dataframe.index)

    def with_standardized_labels(self, label_mapping: Optional[dict] = None) -> 'FinancialTable':
        """
        Create a new FinancialTable with standardized row labels.

        Use this after AI has suggested label mappings to create
        a cleaned version of the table.

        Args:
            label_mapping: Dict mapping original labels to standard labels
                          e.g., {"Net revenue": "Revenue",
                                 "Cost of sales": "Cost of Revenue"}
                          If None or empty, returns a copy unchanged.

        Returns:
            New FinancialTable with renamed index labels
        """
        df = self.dataframe.copy()

        if label_mapping:
            df.index = df.index.map(lambda x: label_mapping.get(x, x))

        return FinancialTable(
            dataframe=df,
            scale=self.scale,
            title=self.title,
            statement_type=self.statement_type,
            periods=self.periods,
            raw_index=self.raw_index,
            row_types=self.row_types.copy(),
            currency=self.currency,
            share_scale=self.share_scale,
        )

    def with_clean_columns(self, column_names: Optional[List[str]] = None) -> 'FinancialTable':
        """
        Create a new FinancialTable with cleaner column names.

        Args:
            column_names: Optional list of new column names.
                         If None, auto-cleans existing names.

        Returns:
            New FinancialTable with renamed columns
        """
        df = self.dataframe.copy()

        if column_names:
            df.columns = column_names[:len(df.columns)]
        else:
            # Auto-clean: "Three Months Ended - Dec 27, 2025" -> "Q4 2025"
            clean_cols = []
            for col in df.columns:
                col_str = str(col)
                # Extract year and quarter info
                if "Three Months" in col_str or "Quarter" in col_str:
                    # Try to extract date
                    match = re.search(r'(Dec|Sep|Jun|Mar)\w*\s*\d+,?\s*(\d{4})', col_str)
                    if match:
                        month, year = match.groups()
                        q_map = {"Dec": "Q4", "Sep": "Q3", "Jun": "Q2", "Mar": "Q1"}
                        clean_cols.append(f"{q_map.get(month[:3], 'Q?')} {year}")
                    else:
                        clean_cols.append(col_str[:15])
                elif "Twelve Months" in col_str or "Year" in col_str:
                    match = re.search(r'(\d{4})', col_str)
                    if match:
                        clean_cols.append(f"FY {match.group(1)}")
                    else:
                        clean_cols.append(col_str[:15])
                else:
                    clean_cols.append(col_str[:15] if len(col_str) > 15 else col_str)
            df.columns = clean_cols

        return FinancialTable(
            dataframe=df,
            scale=self.scale,
            title=self.title,
            statement_type=self.statement_type,
            periods=self.periods,
            raw_index=self.raw_index,
            row_types=self.row_types.copy(),
            currency=self.currency,
            share_scale=self.share_scale,
        )

    def _display_dataframe(self) -> pd.DataFrame:
        """Get DataFrame with clean column names for display."""
        return self.with_clean_columns().dataframe

    # =========================================================================
    # Rich Display
    # =========================================================================

    def __rich__(self):
        """Rich console display."""
        from rich.table import Table

        # Create title
        title_parts = [self.statement_type.value.replace('_', ' ').title()]
        if self.scale != Scale.UNITS:
            title_parts.append(f"(in {self.scale.name.lower()})")
        title = " ".join(title_parts)

        # Create table
        table = Table(title=title, show_header=True, header_style="bold")

        # Add columns
        table.add_column("Item", style="cyan", no_wrap=False)
        for col in self.dataframe.columns:
            # Clean and shorten column names for display
            col_name = str(col)
            col_name = col_name.replace("Three Months Ended - ", "Q ")
            col_name = col_name.replace("Twelve Months Ended - ", "FY ")
            col_name = col_name.replace("Quarter Ended ", "Q ")
            col_name = col_name.replace(",\n", " ")
            col_name = col_name.replace("\n", " ")
            if len(col_name) > 15:
                col_name = col_name[:12] + "..."
            table.add_column(col_name, justify="right")

        # Add rows (limit to 20 for display)
        for idx, row in self.dataframe.head(20).iterrows():
            row_values = [str(idx)]
            for val in row:
                if pd.isna(val) or val is None:
                    row_values.append("-")
                elif isinstance(val, float):
                    if abs(val - round(val)) < 1e-9:
                        row_values.append(f"{int(round(val)):,}")
                    else:
                        row_values.append(f"{val:,.2f}")
                else:
                    row_values.append(str(val))
            table.add_row(*row_values)

        if len(self.dataframe) > 20:
            table.add_row(f"... ({len(self.dataframe) - 20} more rows)", *["" for _ in self.dataframe.columns])

        return table


@dataclass
class _CleanColumn:
    """Internal: A logical column extracted from the table."""
    header: str
    parent_header: Optional[str] = None

    @property
    def full_header(self) -> str:
        if self.parent_header and self.parent_header != self.header:
            return f"{self.parent_header} - {self.header}"
        return self.header


_AGGREGATE_REVENUE_LABELS = frozenset({
    'revenue', 'revenues', 'net revenue', 'net revenues', 'net sales', 'sales',
    'revenues, net', 'revenue, net', 'sales, net', 'net sales and revenues',
    'sales and revenues', 'sales and other operating revenues',
})


def _revenue_label_rank(label_lower: str) -> int:
    """Rank an income-statement label as a revenue row (lower is better, 3 = not revenue).

    0: a "Total ..." revenue/sales row; 1: a bare aggregate label ("Net sales");
    2: any other label containing a revenue/sales word (a component or loose match).
    """
    label = label_lower.strip().rstrip(':').lstrip('$ ').strip()
    if 'revenue' not in label and 'sales' not in label:
        return 3
    if label.startswith('total') and 'cost' not in label and 'expense' not in label:
        return 0
    if label in _AGGREGATE_REVENUE_LABELS:
        return 1
    return 2


_RECONCILIATION_LABEL = re.compile(r'adjusted|non-gaap|ebitda|^gaap\b')
# "Total liabilities under U.S. GAAP": a balance sheet restated from one GAAP to another
_GAAP_LABEL = re.compile(r'\bgaap\b')


def _income_statement_rank(table: 'FinancialTable') -> tuple:
    """
    Rank an income-statement candidate; the highest rank is the primary statement.

    Taking the table with the most rows picked segment tables (Mueller Water: one period,
    a column per segment), reconciliations (Graphic Packaging's Adjusted EBITDA table) and
    operating-metric tables (Groupon) over the statement of operations (GH #1781). In order:
    has a revenue row and a net income row; is not a reconciliation (a quarter or more of
    its labels say adjusted, non-GAAP, EBITDA or start with GAAP; a statement ending in a
    couple of adjusted lines is still a statement); is not one period split by segment
    (two or more columns parse to the same single period; a header the period parser cannot
    read, such as "2025" or "Q3 2025", counts as unknown, not as split); then rows.
    """
    df = table.dataframe
    labels = [str(label).lower().strip() for label in df.index]
    has_revenue = any(_revenue_label_rank(label) < 3 for label in labels)
    has_net_income = any(p in label for label in labels for p in ('net income', 'net loss', 'net earnings'))
    reconciliation = sum(bool(_RECONCILIATION_LABEL.search(label)) for label in labels) >= 0.25 * max(len(labels), 1)
    parsed = []
    for col in df.columns:
        info = _parse_period_header(str(col))
        if info['period_end']:
            parsed.append((info['period_end'], info['duration_months']))
    split_by_segment = len(parsed) >= 2 and len(set(parsed)) == 1
    return (has_revenue + has_net_income, not reconciliation, not split_by_segment, df.shape[0])


def _balance_sheet_rank(table: 'FinancialTable') -> tuple:
    """
    Rank a balance-sheet candidate; the highest rank is the primary statement.

    A release can have other tables typed as balance sheets before the statement (a
    working-capital "Cash Cycle Days" table; a reconciliation of tangible assets). In order:
    is not a reconciliation (the test in ``_income_statement_rank``, plus labels that say GAAP
    anywhere, as in a U.K. to U.S. GAAP reconciliation's "Total liabilities under U.S. GAAP");
    has a total assets row and a total liabilities row. Tables that rank the same keep their
    order, so the first one is still returned (#2216).
    """
    df = table.dataframe
    labels = [str(label).lower().strip() for label in df.index]
    reconciling = sum(bool(_RECONCILIATION_LABEL.search(label) or _GAAP_LABEL.search(label)) for label in labels)
    reconciliation = reconciling >= 0.25 * max(len(labels), 1)
    has_total_assets = any(label.startswith('total assets') for label in labels)
    has_total_liabilities = any(label.startswith('total liabilities') for label in labels)
    return (not reconciliation, has_total_assets + has_total_liabilities)


def _filing_fiscal_year_end(filing) -> Optional[str]:
    """The filer's fiscal year end ("MMDD") from the filing's SGML header, or None.

    The header is part of the SGML the exhibits come from, so this makes no request.
    """
    try:
        for filer in filing.header.filers or []:
            info = filer.company_information
            value = info.fiscal_year_end if info else None
            if value and _FISCAL_YEAR_END.fullmatch(value):
                return value
    except Exception as e:  # a header that can't be read leaves the fiscal labels None
        logger.debug("No fiscal year end in the header of %s: %s", getattr(filing, 'accession_no', filing), e)
    return None


class EarningsRelease:
    """
    Parser for 8-K earnings release exhibits.

    Uses the edgartools Document parser to handle complex HTML table structures
    with colspan/rowspan patterns common in SEC filings.

    Example:
        >>> from edgar import Company
        >>> from edgar.earnings import EarningsRelease
        >>>
        >>> filing = Company("AAPL").get_filings(form="8-K")[0]
        >>> earnings = EarningsRelease.from_filing(filing)
        >>> if earnings:
        ...     # Access specific statements
        ...     print(earnings.income_statement.dataframe)
        ...     print(earnings.balance_sheet.dataframe)
        ...
        ...     # Rich display in terminal
        ...     from rich import print
        ...     print(earnings.income_statement)
    """

    def __init__(self, attachment: 'Attachment', fiscal_year_end: Optional[str] = None):
        """
        Args:
            attachment: The earnings exhibit.
            fiscal_year_end: The company's fiscal year end as "MMDD" ("0630"), used for
                the fiscal_year and fiscal_period of facts. ``from_filing()`` reads it from
                the filing header.

        Raises:
            ValidationError: if fiscal_year_end is not a "MMDD" string.
        """
        self.attachment = attachment
        self.fiscal_year_end = _validate_fiscal_year_end(fiscal_year_end)
        self._document = None
        self._tables: Optional[List[FinancialTable]] = None
        self._scale: Optional[Scale] = None
        self._declared_scales: frozenset = frozenset()

    @classmethod
    def from_filing(cls, filing: 'Filing') -> Optional['EarningsRelease']:
        """
        Find and wrap the best EX-99 earnings exhibit from a filing.

        Tries EX-99.1 first. If it has no income statement, tries subsequent
        EX-99.* exhibits before falling back to EX-99.1.

        Args:
            filing: An SEC Filing object (typically an 8-K)

        Returns:
            EarningsRelease if an EX-99 exhibit is found, None otherwise.
        """
        exhibits = find_earnings_exhibits(filing.attachments)
        if not exhibits:
            return None
        fiscal_year_end = _filing_fiscal_year_end(filing)

        # Try first exhibit (common case — EX-99.1)
        first = cls(exhibits[0], fiscal_year_end)
        if len(exhibits) == 1:
            return first

        # If the first exhibit has an income statement, use it
        if first.income_statement is not None:
            return first

        # Try remaining exhibits for one with an income statement
        for exhibit in exhibits[1:]:
            candidate = cls(exhibit, fiscal_year_end)
            if candidate.income_statement is not None:
                return candidate

        # No exhibit had an income statement — return the first one anyway
        return first

    @property
    def document(self):
        """Get the parsed Document."""
        if self._document is None:
            try:
                html_content = self.attachment.content
                if html_content is None:
                    logger.warning(f"Attachment content is None for {self.attachment.document}")
                    return None
                if isinstance(html_content, bytes):
                    html_content = html_content.decode('utf-8', errors='ignore')
                parser = HTMLParser()
                parser.strategies['table_processing'] = _EarningsTableProcessor(parser.config)
                self._document = parser.parse(html_content)
            except (AttributeError, ValueError, TypeError) as e:
                logger.error(f"Failed to parse attachment content: {e}")
                return None
        return self._document

    @property
    def detected_scale(self) -> Scale:
        """Detect the primary scale used in the document.

        Uses parenthetical patterns like '(in millions)' that appear near
        financial tables, rather than bare word matches in narrative text.
        """
        if self._scale is None:
            text = self.document.text().lower()
            # Look for explicit parenthetical scale markers near tables
            # Matches: "(in millions", "(dollars in millions", "(amounts in millions"
            _parens_millions = r'\((?:dollars |amounts |figures )?in\s+millions'
            _parens_thousands = r'\((?:dollars |amounts |figures )?in\s+thousands'
            _parens_billions = r'\((?:dollars |amounts |figures )?in\s+billions'
            found = {scale for scale, pattern in ((Scale.MILLIONS, _parens_millions),
                                                  (Scale.THOUSANDS, _parens_thousands),
                                                  (Scale.BILLIONS, _parens_billions))
                     if re.search(pattern, text)}
            self._declared_scales = frozenset(found)
            self._scale = next((scale for scale in (Scale.MILLIONS, Scale.THOUSANDS, Scale.BILLIONS)
                                if scale in found), Scale.UNITS)
        return self._scale

    @property
    def tables(self) -> List[FinancialTable]:
        """All extracted tables (including definitions, etc.)."""
        if self._tables is None:
            self._tables = self._extract_tables()
        return self._tables

    @property
    def financial_tables(self) -> List[FinancialTable]:
        """Only tables with actual financial data (excludes definitions)."""
        return [t for t in self.tables if t.statement_type != StatementType.DEFINITIONS]

    def get_financial_tables(self, min_rows: int = 3, min_cols: int = 2) -> List[FinancialTable]:
        """
        Get financial tables filtered by minimum size.

        Args:
            min_rows: Minimum rows for a table to be included
            min_cols: Minimum columns for a table to be included

        Returns:
            List of FinancialTable objects meeting the size criteria.
        """
        return [
            t for t in self.financial_tables
            if t.dataframe.shape[0] >= min_rows and t.dataframe.shape[1] >= min_cols
        ]

    @property
    def income_statement(self) -> Optional[FinancialTable]:
        """Get the primary income statement table (see ``_income_statement_rank``)."""
        candidates = [t for t in self.tables if t.statement_type == StatementType.INCOME_STATEMENT]
        if candidates:
            return max(candidates, key=_income_statement_rank)
        return None

    @property
    def balance_sheet(self) -> Optional[FinancialTable]:
        """Get the primary balance sheet table (see ``_balance_sheet_rank``)."""
        candidates = [t for t in self.tables if t.statement_type == StatementType.BALANCE_SHEET]
        if candidates:
            return max(candidates, key=_balance_sheet_rank)
        return None

    @property
    def cash_flow_statement(self) -> Optional[FinancialTable]:
        """Get the cash flow statement table."""
        for t in self.tables:
            if t.statement_type == StatementType.CASH_FLOW:
                return t
        return None

    @property
    def segment_data(self) -> Optional[FinancialTable]:
        """Get segment/business unit breakdown table."""
        for t in self.tables:
            if t.statement_type == StatementType.SEGMENT_DATA:
                return t
        return None

    @property
    def eps_reconciliation(self) -> Optional[FinancialTable]:
        """Get EPS GAAP to Non-GAAP reconciliation table."""
        for t in self.tables:
            if t.statement_type == StatementType.EPS_RECONCILIATION:
                return t
        return None

    @property
    def guidance(self) -> Optional[FinancialTable]:
        """Get forward guidance table if present."""
        for t in self.tables:
            if t.statement_type == StatementType.GUIDANCE:
                return t
        return None

    def get_key_metrics(self, quarterly: bool = True) -> dict:
        """Extract headline metrics from the earnings release.

        Returns a dict with the most commonly needed values:
        revenue, net_income, eps_basic, eps_diluted, period, and scale.

        Args:
            quarterly: If True (default), prefer quarterly columns (3-month periods)
                       over annual/YTD columns when both are present.

        Returns:
            Dict with keys: revenue, net_income, eps_basic, eps_diluted,
            period (column header string), scale (Scale enum).
            Values are None when not found.
        """
        result = {
            'revenue': None,
            'net_income': None,
            'eps_basic': None,
            'eps_diluted': None,
            'period': None,
            'scale': None,
        }

        inc = self.income_statement
        if not inc:
            return result

        result['scale'] = inc.scale

        # Select the best column (prefer quarterly if requested)
        col = self._select_period_column(inc, quarterly=quarterly)
        if col is None:
            return result
        result['period'] = str(col)

        # Extract revenue — best-ranked row (see _revenue_label_rank), first row within a rank
        revenue_rank = 3
        net_income_patterns = ['net income', 'net loss', 'net earnings', 'net income (loss)']

        df = inc.dataframe
        # Read the column by position: a repeated period label would return several cells
        col_pos = list(df.columns).index(col)
        for pos, idx_label in enumerate(df.index):
            label_lower = str(idx_label).lower().strip()
            val = df.iloc[pos, col_pos]
            if not isinstance(val, (int, float)):
                continue

            # Revenue: a total row beats component rows ("New and used equipment sales")
            rank = _revenue_label_rank(label_lower)
            if rank < revenue_rank:
                revenue_rank = rank
                result['revenue'] = val * inc.scale.value if inc.get_row_type(str(idx_label), pos) == RowType.AMOUNT and inc.scale != Scale.UNITS else val

            # Net income (first match)
            if result['net_income'] is None:
                for pat in net_income_patterns:
                    if pat in label_lower:
                        scaled = val * inc.scale.value if inc.get_row_type(str(idx_label), pos) == RowType.AMOUNT and inc.scale != Scale.UNITS else val
                        result['net_income'] = scaled
                        break

            # EPS — look for per-share rows
            row_type = inc.get_row_type(str(idx_label), pos)
            if row_type == RowType.PER_SHARE:
                if result['eps_basic'] is None and 'basic' in label_lower:
                    result['eps_basic'] = val  # Per-share rows are not scaled
                elif result['eps_diluted'] is None and 'diluted' in label_lower:
                    result['eps_diluted'] = val

        return result

    @staticmethod
    def _select_period_column(table: 'FinancialTable', quarterly: bool = True) -> Optional[str]:
        """Select the best period column from a table.

        When quarterly=True, prefers 3-month columns over 12-month/YTD columns.
        Falls back to the first period column if no quarterly column found.
        """
        if not table.periods:
            # Fall back to first column
            return table.dataframe.columns[0] if len(table.dataframe.columns) > 0 else None

        if not quarterly:
            return table.periods[0]

        # Parse each period column and prefer quarterly (3-month) ones
        quarterly_cols = []
        annual_cols = []
        for col in table.periods:
            info = _parse_period_header(str(col))
            duration = info.get('duration_months')
            if duration and duration <= 3:
                quarterly_cols.append(col)
            elif duration and duration >= 12:
                annual_cols.append(col)
            else:
                quarterly_cols.append(col)  # Unknown duration, assume quarterly

        if quarterly_cols:
            return quarterly_cols[0]
        if annual_cols:
            return annual_cols[0]
        return table.periods[0]

    def to_facts_dataframe(self) -> pd.DataFrame:
        """Combine all financial tables into a single facts DataFrame.

        Returns a DataFrame matching the EntityFacts.to_dataframe() schema
        with an extra ``source_statement`` column for disambiguation.
        """
        frames = []
        # Balance-sheet period ends anchor 52/53-week starts in every table (GH #2166). Other
        # tables' dates (a share repurchase table's September 30) would make an anchor ambiguous.
        instant_dates = tuple(sorted({
            info['period_end'] for table in self.financial_tables
            if table.statement_type == StatementType.BALANCE_SHEET
            for col in table.dataframe.columns
            for info in [_parse_period_header(str(col))]
            if info['period_type'] == 'instant' and info['period_end'] is not None
        }))
        for table in self.financial_tables:
            df = table.to_facts_dataframe(fiscal_year_end=self.fiscal_year_end,
                                          instant_dates=instant_dates)
            if not df.empty:
                df['source_statement'] = table.statement_type.value
                frames.append(df)
        if not frames:
            cols = [
                'concept', 'label', 'value', 'numeric_value', 'unit',
                'period_type', 'period_start', 'period_end',
                'fiscal_year', 'fiscal_period', 'source_statement',
            ]
            return pd.DataFrame(columns=cols)
        return pd.concat(frames, ignore_index=True)

    def _extract_tables(self) -> List[FinancialTable]:
        """Extract and classify all tables from the document."""
        tables = []
        doc_scale = self.detected_scale  # Use document-level scale as fallback

        # The previous table and the header rows a table continuing it would take (GH #2331)
        previous = None
        # The FinancialTable of the previous table, whose scale, currency and statement type
        # a table that continues it shares
        previous_table = None
        for idx, table_node in enumerate(self.document.tables):
            continued_headers = _continued_headers(table_node, previous)
            df = _extract_clean_dataframe(table_node, continued_headers=continued_headers)
            continued_from = previous_table if df.attrs.get('_continued_headers') else None
            previous_table = None
            if table_node.headers:
                previous = (table_node, table_node.headers)
            elif continued_from is not None:
                previous = (table_node, continued_headers)
            else:
                previous = None

            if df.empty or df.shape[0] < 2:
                logger.debug(f"Skipping table {idx}: empty or insufficient rows (shape={df.shape})")
                continue

            # Build row types as a positional list with parent context
            # (list avoids collisions when duplicate labels like "Basic" appear
            # in both EPS and share-count sections)
            parent_contexts = df.attrs.get('_row_parent_contexts', [])
            row_marks = df.attrs.get('_row_marks', [])
            row_types = []
            for i, idx_label in enumerate(df.index):
                parent = parent_contexts[i] if i < len(parent_contexts) else ''
                row_type = _classify_row_type(str(idx_label), parent)
                marks = row_marks[i] if i < len(row_marks) else None
                row_types.append(_row_type_from_cells(row_type, marks))

            statement_type = _classify_statement(table_node, df)
            scale = _detect_table_scale(table_node, df, doc_scale, self._declared_scales, row_types)
            title = _extract_title(table_node)
            context, _ = _table_context(table_node, title)
            currency = _table_currency(table_node, context)
            share_scale = _declared_share_scale(table_node, context)
            # Year columns whose period is written in the caption above the table (GH #2082)
            caption_periods = _caption_periods(table_node, df.columns, statement_type)
            if caption_periods:
                df.attrs['_caption_periods'] = caption_periods

            # Detect periods using year pattern (handles any year from 1900-2099)
            periods = [c for c in df.columns
                      if c and str(c).strip() and _YEAR_PATTERN.search(str(c))]

            if continued_from is not None:
                # Only page furniture lies between this table and the one it continues, so
                # the scale, currency and title printed above that one apply here too, unless
                # this one states its own ("(euros in thousands)" in a row above its figures).
                # Rows that alone do not say what statement they belong to keep its type
                if _title_row_scale(table_node) is None:
                    scale = continued_from.scale
                if _currency_unit_cell(table_node) is None:
                    currency = continued_from.currency
                if share_scale is None:
                    share_scale = continued_from.share_scale
                title = title or continued_from.title
                if statement_type == StatementType.UNKNOWN:
                    statement_type = continued_from.statement_type

            table = FinancialTable(
                dataframe=df,
                scale=scale,
                title=title,
                statement_type=statement_type,
                periods=periods,
                raw_index=idx,
                row_types=row_types,
                currency=currency,
                share_scale=share_scale,
            )
            tables.append(table)
            previous_table = table

        return tables

    def __repr__(self) -> str:
        n_financial = len(self.financial_tables)
        return f"EarningsRelease({self.attachment.document}, {n_financial} financial tables)"

    def __rich__(self):
        """Rich console display showing available statements."""
        from rich.table import Table

        summary = Table(title=f"Earnings Release: {self.attachment.document}", show_header=True)
        summary.add_column("Statement Type", style="cyan")
        summary.add_column("Shape", justify="right")
        summary.add_column("Scale", justify="center")
        summary.add_column("Columns", style="dim")

        for t in self.financial_tables:
            shape_str = f"{t.dataframe.shape[0]}×{t.dataframe.shape[1]}"
            scale_str = t.scale.name.lower() if t.scale != Scale.UNITS else "-"
            cols = ", ".join(str(c)[:20] for c in t.dataframe.columns[:2])
            if len(t.dataframe.columns) > 2:
                cols += "..."
            summary.add_row(
                t.statement_type.value.replace('_', ' ').title(),
                shape_str,
                scale_str,
                cols
            )

        return summary

    def summary(self) -> str:
        """Return a text summary of available statements."""
        lines = [f"Earnings Release: {self.attachment.document}"]
        lines.append(f"Scale: {self.detected_scale}")
        lines.append(f"Tables: {len(self.financial_tables)} financial")
        lines.append("")

        if self.income_statement:
            lines.append(f"✓ Income Statement: {self.income_statement.dataframe.shape}")
        if self.balance_sheet:
            lines.append(f"✓ Balance Sheet: {self.balance_sheet.dataframe.shape}")
        if self.cash_flow_statement:
            lines.append(f"✓ Cash Flow: {self.cash_flow_statement.dataframe.shape}")
        if self.segment_data:
            lines.append(f"✓ Segment Data: {self.segment_data.dataframe.shape}")
        if self.eps_reconciliation:
            lines.append(f"✓ EPS Reconciliation: {self.eps_reconciliation.dataframe.shape}")
        if self.guidance:
            lines.append(f"✓ Guidance: {self.guidance.dataframe.shape}")

        return "\n".join(lines)

    def to_context(self, detail: str = 'standard') -> str:
        """
        Returns AI-optimized text representation for language models.

        Produces a comprehensive earnings summary suitable for AI analysis,
        including key financial statements with scale context.

        Args:
            detail: Level of detail - 'minimal', 'standard', or 'full'
                   - minimal: Just income statement key metrics
                   - standard: Income statement + balance sheet summary
                   - full: All available statements

        Returns:
            String optimized for LLM input
        """
        lines = ["=== Earnings Release ==="]
        lines.append(f"Document: {self.attachment.document}")
        lines.append(f"Scale: {self.detected_scale.name.lower()}")
        lines.append("")

        # Always include income statement if available
        if self.income_statement:
            lines.append(self.income_statement.to_context(detail=detail))
            lines.append("")

        if detail in ('standard', 'full') and self.balance_sheet:
            lines.append(self.balance_sheet.to_context(detail='minimal' if detail == 'standard' else detail))
            lines.append("")

        if detail == 'full':
            if self.cash_flow_statement:
                lines.append(self.cash_flow_statement.to_context(detail='standard'))
                lines.append("")
            if self.segment_data:
                lines.append(self.segment_data.to_context(detail='minimal'))
                lines.append("")

        return "\n".join(lines)


def get_earnings_tables(filing: 'Filing') -> List[FinancialTable]:
    """
    Convenience function to get all financial tables from an 8-K filing.

    Args:
        filing: An SEC Filing object (typically an 8-K)

    Returns:
        List of FinancialTable objects, empty list if no earnings exhibit found.
    """
    earnings = EarningsRelease.from_filing(filing)
    if earnings:
        return earnings.financial_tables
    return []


def find_earnings_exhibits(attachments: 'Attachments') -> List['Attachment']:
    """
    Find all EX-99.* HTML exhibits that may contain earnings data.

    Returns exhibits in order of priority (EX-99.1 first, then EX-99.2, etc.).

    Args:
        attachments: Attachments collection from a filing

    Returns:
        List of HTML Attachment objects matching EX-99.* pattern.
    """
    candidates = []
    for attachment in attachments:
        desc = (attachment.description or "").upper()
        doc = (attachment.document or "").lower()
        doc_type = (attachment.document_type or "").upper()

        # The SEC document type is authoritative; description and filename catch
        # exhibits filed under a generic type (GH #1776).
        is_ex99 = (doc_type.startswith('EX-99')
                   or re.search(r'EX-99', desc, re.IGNORECASE)
                   or re.search(r'ex-?99', doc, re.IGNORECASE))
        if not is_ex99:
            continue
        if any(x in doc for x in ['.xsd', '.xml', '_lab.', '_pre.', '_def.', '_cal.']):
            continue
        if attachment.is_html():
            candidates.append(attachment)

    # Sort by exhibit number (EX-99 and EX-99.1 before EX-99.2, etc.), read from the
    # document type first, then the description
    def _exhibit_sort_key(att):
        for text in (att.document_type or "", att.description or ""):
            m = re.match(r'\s*EX-99(?:\.0*(\d+))?\b', text, re.IGNORECASE)
            if m:
                return int(m.group(1)) if m.group(1) else 1
        m = re.search(r'EX-99\.?(\d+)', att.description or "", re.IGNORECASE)
        return int(m.group(1)) if m else 99
    candidates.sort(key=_exhibit_sort_key)

    return candidates


def find_earnings_exhibit(attachments: 'Attachments') -> Optional['Attachment']:
    """
    Find the first EX-99 HTML exhibit from a filing's attachments.

    Args:
        attachments: Attachments collection from a filing

    Returns:
        The first EX-99 HTML Attachment if found, None otherwise.
    """
    candidates = find_earnings_exhibits(attachments)
    return candidates[0] if candidates else None


# =============================================================================
# Internal functions
# =============================================================================

def _classify_statement(table_node, df: pd.DataFrame) -> StatementType:
    """Classify the statement type based on title, row labels, and content."""
    # 1. Check table title/headers for explicit statement names
    header_text = ''
    if table_node.caption:
        header_text += table_node.caption.lower() + ' '
    if table_node.headers:
        for header_row in table_node.headers:
            for cell in header_row:
                header_text += (cell.content or '').lower() + ' '

    for stmt_type, patterns in _TITLE_PATTERNS.items():
        for pattern in patterns:
            if pattern in header_text:
                return stmt_type

    # 2. Keyword matching on row labels (scan all rows for classification)
    labels = []
    for row in table_node.rows[:40]:
        for cell in row.cells:
            content = (cell.content or "").strip()
            if content and len(content) > 3:
                labels.append(content.lower())
                break

    if hasattr(df, 'index'):
        labels.extend([str(x).lower() for x in df.index])

    labels_text = ' '.join(labels)

    # Weighted scoring: strong keywords score 2, regular score 1. Threshold = 2.
    # A strong keyword counts whether or not the regular list also has it. Only
    # the regular list used to be scanned, so the ten cash-flow strong keywords
    # (none on that list) never scored, and Microsoft's FY2024 Q4 cash flow
    # table lost 3 to 4 to its working-capital rows' balance-sheet words
    # (GH #2075).
    best_type = None
    best_score = 0
    for stmt_type, keywords in _STATEMENT_KEYWORDS.items():
        strong = _STRONG_KEYWORDS.get(stmt_type, [])
        score = 0
        for kw in dict.fromkeys([*keywords, *strong]):
            if kw in labels_text:
                score += 2 if kw in strong else 1
        if score >= 2 and score > best_score:
            best_score = score
            best_type = stmt_type

    if best_type is not None:
        return best_type

    for kw in _STATEMENT_KEYWORDS[StatementType.DEFINITIONS]:
        if kw in labels_text:
            return StatementType.DEFINITIONS

    return StatementType.UNKNOWN


# An amount cell: '431.5', '110,662', '(9,283)', '$ 22,185,750'. A bare year or a date
# ('2025', '3/31/2025') is a period header, not an amount.
_AMOUNT_CELL = re.compile(r'^\(?\$?\s*-?\d[\d,]*(?:\.\d+)?\s*\)?%?$')
_YEAR_CELL = re.compile(r'^(?:19|20)\d\d$')
_TITLE_ROW_LIMIT = 12


def _title_rows(table_node):
    """The rows before a table's first row of amounts, at most ``_TITLE_ROW_LIMIT``.

    A row of amounts has a text label and at least one amount that is not a year.
    """
    for row in table_node.rows[:_TITLE_ROW_LIMIT]:
        yield row
        cells = [c.content.strip() for c in row.cells if c.content and c.content.strip()]
        if (cells and not _AMOUNT_CELL.match(cells[0])
                and any(_AMOUNT_CELL.match(c) and not _YEAR_CELL.match(c) for c in cells[1:])):
            return


def _title_row_scale(table_node) -> Optional[Scale]:
    """The scale a table states in its title rows ("(in millions)"), else None."""
    for row in _title_rows(table_node):
        for cell in row.cells:
            content = _without_share_unit(cell.content).lower()
            if 'in millions' in content or '(millions)' in content:
                return Scale.MILLIONS
            elif 'in thousands' in content or '(thousands)' in content:
                return Scale.THOUSANDS
            elif 'in billions' in content or '(billions)' in content:
                return Scale.BILLIONS
    return None


# No filer reports an amount near $10 trillion (JPMorgan's total assets are about $4.5T).
_IMPLAUSIBLE_AMOUNT = 1e13


def _plausible_inherited_scale(df: pd.DataFrame, scale: Scale, declared=frozenset(),
                               row_types: Optional[List[RowType]] = None) -> Scale:
    """The document's scale for a table that declares none, unless it is impossible.

    A table that declares no scale inherits the document's. That is right when one
    declaration covers every table (AMD prints "(in millions)" once), and wrong when
    the declaration belongs to another table: Snail's statement of operations prints
    whole dollars, Revenues, net $ 22,185,750, and as millions that is $22 trillion.
    Position cannot tell the two apart, so magnitude does: when the table's largest
    amount, scaled, reaches ``_IMPLAUSIBLE_AMOUNT``, the next smaller scale the
    document ``declared`` is tried (Netflix declares millions and thousands; its
    statements are in thousands), and with none left the table is whole dollars
    (GH #1779). Only amount rows are measured: a share count such as 33,239,620
    weighted shares is not scaled (Alta Equipment).
    """
    if scale == Scale.UNITS or df.empty:
        return scale
    values = df.to_numpy()
    if row_types is not None and len(row_types) == len(values):
        values = values[[row_type == RowType.AMOUNT for row_type in row_types]]
    largest = pd.to_numeric(pd.Series(values.ravel()), errors='coerce').abs().max()
    if pd.isna(largest):
        return scale
    candidates = [scale, *sorted((s for s in declared if s.value < scale.value),
                                 key=lambda s: s.value, reverse=True)]
    return next((s for s in candidates if largest * s.value < _IMPLAUSIBLE_AMOUNT), Scale.UNITS)


def _detect_table_scale(table_node, df: pd.DataFrame, default_scale: Scale,
                        declared_scales=frozenset(), row_types: Optional[List[RowType]] = None) -> Scale:
    """Detect scale from table caption, headers, early content, footer, or index labels."""
    # 1. Check caption
    if table_node.caption:
        scale = _amount_scale(table_node.caption)
        if scale != Scale.UNITS:
            return scale

    # 2. Check headers
    if table_node.headers:
        for header_row in table_node.headers:
            for cell in header_row:
                content = _without_share_unit(cell.content).lower()
                if 'million' in content:
                    return Scale.MILLIONS
                elif 'thousand' in content:
                    return Scale.THOUSANDS
                elif 'billion' in content:
                    return Scale.BILLIONS

    # 3. Check the title rows: a statement often prints its company name, title,
    # "(Unaudited)" and period rows before "(in millions)" (Mueller Water: row 6;
    # GH #1779). Scanning only the first 3 rows missed it.
    scale = _title_row_scale(table_node)
    if scale is not None:
        return scale

    # 4. Check footer rows
    if table_node.footer:
        for row in table_node.footer:
            for cell in row.cells:
                content = _without_share_unit(cell.content).lower()
                if 'million' in content:
                    return Scale.MILLIONS
                elif 'thousand' in content:
                    return Scale.THOUSANDS
                elif 'billion' in content:
                    return Scale.BILLIONS

    # 5. Check DataFrame index labels (e.g. "(In millions, except per share data)"), with the
    # labels of repeated header rows that were left out of the index (GH #2177)
    if hasattr(df, 'index'):
        for label in df.attrs.get('_scale_labels', df.index)[:5]:
            label_lower = _without_share_unit(str(label)).lower()
            if 'in millions' in label_lower or '(millions)' in label_lower:
                return Scale.MILLIONS
            elif 'in thousands' in label_lower or '(thousands)' in label_lower:
                return Scale.THOUSANDS
            elif 'in billions' in label_lower or '(billions)' in label_lower:
                return Scale.BILLIONS

    # 6. Check preceding sibling nodes (scale text often in a paragraph before the table).
    # Share wrapper traversal with currency detection (GH #1779, GH #1824).
    context, _ = _table_context(table_node)
    for text in reversed(context):
        declaration = _declared_table_units([text])
        if declaration and declaration[2] is not None:
            return declaration[2]
        lower = _without_share_unit(text).lower()
        if 'in thousands' in lower or '(thousands)' in lower:
            return Scale.THOUSANDS
        elif 'in millions' in lower or '(millions)' in lower:
            return Scale.MILLIONS
        elif 'in billions' in lower or '(billions)' in lower:
            return Scale.BILLIONS

    return _plausible_inherited_scale(df, default_scale, declared_scales, row_types)


def _extract_title(table_node) -> Optional[str]:
    """Extract title from table headers."""
    if not table_node.headers:
        return None

    for cell in table_node.headers[0]:
        content = cell.content.strip()
        if content and len(content) > 10:
            if not any(x in content.lower() for x in ['in millions', 'in thousands', 'unaudited']):
                return content[:80]

    return None


def _extract_date_headers_from_rows(table_node) -> List[str]:
    """Date column headers found in early data rows (see ``_find_date_header_rows``)."""
    return _find_date_header_rows(table_node)[0]


def _find_date_header_rows(table_node, fiscal_rows: bool = True) -> Tuple[List[str], List[int]]:
    """
    Extract date column headers from early data rows.

    Some tables don't use <thead> - dates appear in regular rows.
    This scans the first several rows looking for date patterns without
    numeric data values. Extended range (8 rows) handles tables with
    title/subtitle rows before the actual headers.

    Also handles split date rows where month/day is on one row and
    year is on the next (e.g., Nvidia's "October 26," + "2025").

    Returns the headers and the indices of the rows they came from.
    """
    rows = table_node.rows[:10]  # Scan first 10 rows
    # A row of fiscal labels with no date, used only when no row of dates is found (GH #2082)
    fiscal = None
    seen_figures = False  # a header row comes before the data: after a row of figures, none is taken

    for i, row in enumerate(rows):
        non_empty = [c.content.strip() for c in row.cells if c.content.strip()]
        if not non_empty:
            continue

        dates_found, partial_dates, has_numeric = _scan_date_row(non_empty)

        # If we found complete dates without numeric data, use them
        if dates_found and not has_numeric:
            return dates_found, [i]

        # A row of fiscal labels with no date is a header row like a row of dates (GH #2082):
        # Coca-Cola's "1Q24 | 2Q24 | 3Q24 | 4Q24 | FY24" and NVIDIA's "Q4 FY25 | Q3 FY25 |
        # Q4 FY24 | Q/Q | Y/Y" below a row the HTML parser did not take as a header. A row of
        # dates further down still wins: it says more than the fiscal labels do.
        if not (dates_found or partial_dates or has_numeric):
            if fiscal_rows and fiscal is None and not seen_figures:
                fiscal_headers = _fiscal_label_headers(non_empty)
                if fiscal_headers:
                    fiscal = (fiscal_headers, [i])
            continue
        seen_figures = seen_figures or has_numeric

        # If we found partial dates, check if next row has years to combine
        if partial_dates and not has_numeric and i + 1 < len(rows):
            combined = _combine_split_dates(partial_dates, rows[i + 1])
            if combined:
                return combined, [i, i + 1]

    return fiscal or ([], [])


# A cell that starts with a month and day but has no year: "October 26,", "Oct 3,", "Sept. 27,"
_PARTIAL_DATE = re.compile(r'^' + _MONTH_NAME + r'\.?\s+\d+', re.IGNORECASE)


def _scan_date_row(texts: List[str]) -> Tuple[List[str], List[str], bool]:
    """A row's cells with a year, its month-and-day cells without one, and whether it holds
    a figure (actual data, not a header). Scale captions are skipped."""
    dates_found = []
    partial_dates = []
    for content in texts:
        if _is_scale_caption(content):
            continue
        if _YEAR_PATTERN.search(content):
            dates_found.append(content)
        elif _PARTIAL_DATE.match(content):
            partial_dates.append(content)
        elif _is_numeric_or_currency(content) and content not in ('$', '—', '-', '–'):
            return dates_found, partial_dates, True
    return dates_found, partial_dates, False


def _combine_split_dates(partial_dates: List[str], next_row) -> List[str]:
    """Month-and-day cells joined with the years in the next row (Nvidia's "October 26," over
    "2025"), or [] when that row's years do not pair up with them one for one."""
    next_non_empty = [c.content.strip() for c in next_row.cells if c.content.strip()]
    # 4-digit numbers starting with 19 or 20
    years = [c for c in next_non_empty if re.match(r'^(19|20)\d{2}$', c)]
    if years and len(years) == len(partial_dates):
        return [f"{date} {year}" for date, year in zip(partial_dates, years, strict=True)]
    return []


# A scale caption such as "In millions, except per share amounts", "(IN THOUSANDS, ...)" or
# "($ In Millions, ...)" describes the units; it is never a period column (GH #1775).
_SCALE_CAPTION = re.compile(r'^\(?\s*\$?\s*(?:in|dollars|amounts|figures)\b', re.IGNORECASE)


def _is_scale_caption(content: str) -> bool:
    return bool(_SCALE_CAPTION.match(content))


def _place_header_cells(header_rows) -> List[List[Tuple[int, int, str]]]:
    """Grid position of every header cell as (start, end, text), honouring colspan and rowspan.

    A cell with rowspan="2" (often the empty cell over the row labels) occupies the same
    columns in the next header row, so that row's cells start after it (GH #1777).
    """
    # Spans come from filer HTML, so occupancy is kept as column intervals per row and a
    # rowspan reaches only the header rows that exist; a rowspan="10000" colspan="1000"
    # cell costs one interval per header row, not ten million grid cells.
    n_rows = len(header_rows)
    occupied: Dict[int, List[Tuple[int, int]]] = {}
    placed = []
    for r, cells in enumerate(header_rows):
        col = 0
        row_cells = []
        for cell in cells:
            moved = True
            while moved:
                moved = False
                for (s, e) in occupied.get(r, ()):
                    if s <= col < e:
                        col, moved = e, True
            span = max(cell.colspan or 1, 1)
            for dr in range(r + 1, min(r + max(cell.rowspan or 1, 1), n_rows)):
                occupied.setdefault(dr, []).append((col, col + span))
            row_cells.append((col, col + span, cell.content.strip()))
            col += span
        placed.append(row_cells)
    return placed


def _align_by_position(header_rows, value_rows, label_end: int):
    """
    Put each value cell under the header column above it, by grid position.

    Header labels and value cells used to be compacted separately and zipped left to right,
    so a header cell that is not a period (a scale caption) or a period header that was not
    read shifted every value one column (GH #1775). Here each leaf header (the lowest header
    cell over a grid column) is a column, labelled with the header cells above it, and the
    cells of a value ("$", "38,198", "%") are joined under the leaf they sit in.

    Returns (column labels, rows of joined cell text), or None when the value cells do not
    line up with the headers; the caller then keeps the left-to-right layout.
    """
    occupied = frozenset(s for row in value_rows for (s, _e, text) in row if text)
    cells, leaves = _leaf_header_cells(header_rows, label_end, occupied)
    if not leaves:
        return None

    rows = []
    used = set()
    for value_cells in value_rows:
        joined = _join_row_by_leaf(value_cells, leaves)
        if joined is None:
            return None
        used.update(joined)
        rows.append(joined)

    keep = sorted(used)
    if not keep:
        return None
    cells = _widen_change_heading(cells, leaves, label_end, value_rows)
    labels = [_leaf_label(cells, leaves[k]) for k in keep]
    return labels, [[_joined_value(row.get(k)) for k in keep] for row in rows]


def _leaf_header_cells(header_rows, label_end: int, occupied: frozenset = frozenset()):
    """Non-empty, non-caption header cells as (row, start, end, text), and the leaves among them:
    cells with no header cell below them, starting after the row-label column, sorted by start.

    A dated phrase followed in its own row by bare years ("Quarters Ended December 31, | 2024 |
    2023", McDonald's) names their period: each year becomes "Quarters Ended December 31, - 2024"
    and the phrase is not a column of its own, unless a value cell starts under it (``occupied``
    holds the grid columns where one does). A dash that is the only cell under a year in the
    next row ("—" in a section row read as a header row) labels nothing (GH #2082)."""
    placed = _place_header_cells(header_rows)
    cells = []

    def covered(start: int) -> bool:
        # A year under header cells of the rows above that name a period is labelled by them
        # (stacked headers), "For the Six Months Ended" over "Jun. 30," included. A banner such
        # as "(Unaudited)" over the whole table is not, nor is one naming two periods ("Three
        # and Twelve Months Ended"): it cannot say which one the column is.
        above = [c[3] for c in cells if c[1] <= start < c[2]]
        return _stack_names_period(above) and not _names_two_spans(' '.join(above))

    for r, row in enumerate(placed):
        cells.extend((r, s, e, text) for (s, e, text) in _with_dated_phrases(row, occupied, covered))
    cells = [c for c in cells if not _is_dash_under_year(c, cells)]
    leaves = [c for c in cells
              if c[1] >= label_end
              and not any(o[0] > c[0] and o[1] < c[2] and o[2] > c[1] for o in cells)]
    leaves.sort(key=lambda c: c[1])
    return cells, leaves


def _leaves_under(leaves, s: int, e: int) -> List[int]:
    """Indices of the leaves whose columns hold a cell's start, else those it overlaps."""
    hits = [k for k, leaf in enumerate(leaves) if leaf[1] <= s < leaf[2]]
    if not hits:
        hits = [k for k, leaf in enumerate(leaves) if leaf[1] < e and s < leaf[2]]
    return hits


def _join_row_by_leaf(value_cells, leaves) -> Optional[Dict[int, str]]:
    """Join one row's value cells by the leaf they sit under; None when a cell does not line up."""
    joined: Dict[int, str] = {}
    digits: Dict[int, int] = {}
    prefix = ''
    last = None
    for (s, e, text) in value_cells:
        hits = _leaves_under(leaves, s, e)
        if not hits and text in (')', '%', ')%', '%)') and last is not None:
            # The closing ")" of "(636" printed in the spacer cell after it (GH #1777)
            hits = [last]
        elif not hits and text in ('$', '(', '$(', '€', '£', '¥'):
            prefix += text
            continue
        if len(hits) != 1:
            return None
        k = hits[0]
        last = k
        text, prefix = prefix + text, ''
        if any(ch.isdigit() for ch in text):
            digits[k] = digits.get(k, 0) + 1
            if digits[k] > 1:
                return None
        joined[k] = joined.get(k, '') + text
    return joined


def _leaf_label(cells, leaf) -> str:
    """A leaf header's label: the header cells above it, top down, then its own text."""
    r, s, _, text = leaf
    parts = []
    for (r2, s2, e2, t2) in cells:
        if r2 < r and s2 <= s < e2 and t2 not in parts:
            parts.append(t2)
    parts = [p for p in parts if p != text] + [text]
    return " - ".join(parts)


def _joined_value(text: Optional[str]) -> Optional[str]:
    """A dash placeholder with its "%" or "$" beside it ("—%") is still a placeholder."""
    if text and not any(ch.isdigit() for ch in text):
        bare = text.strip('$%() ')
        if bare in ('—', '-', '–'):
            return bare
    return text


# A header cell that names a period's length but not its end: "Three Months Ended",
# "SIX MONTHS ENDED", "Quarters Ended", "12 Weeks Ended (1)"
_SPAN_PHRASE = re.compile(
    r'^(?:(?:three|six|nine|twelve|thirteen|\d+)\s+(?:months|weeks)|quarters?|(?:fiscal\s+)?years?)'
    r'\s+ended(?:\s*\(\d{1,2}\))?\s*:?$',
    re.IGNORECASE,
)


# A header cell that names a period's end but not its year: "Quarters Ended December 31,",
# "Years ended December 31,", "For the Three Months Ended November 30," or, over a balance
# sheet, "December 31,". The year is in the column beside or below it (GH #2082).
_DATED_PHRASE = re.compile(
    r'^(?:for\s+the\s+)?'
    r'(?:(?:(?:three|six|nine|twelve|thirteen|\d{1,3})\s+(?:months|weeks)|quarters?|(?:fiscal\s+)?years?)'
    r'\s+ended\s+)?'
    r'(?:January|February|March|April|May|June|July|August|September|October|November|December)'
    r'\s+\d{1,2}\s*,?\s*:?$',
    re.IGNORECASE,
)
_BARE_YEAR = re.compile(r'^(?:19|20)\d{2}$')


def _dated_phrase(text: str) -> Optional[str]:
    """The header text of a cell that names a period's end but not its year, else None."""
    text = re.sub(r'\s+', ' ', _FOOTNOTE_MARKER.sub('', text)).strip().rstrip(':').strip()
    if not _DATED_PHRASE.match(text):
        return None
    # Read through the header parser with a leap year, so "February 30," is rejected, and
    # "0 Months Ended" too: it has no period. The count has at most three digits.
    try:
        period_end = _parse_period_header(f'{text} - 2024')['period_end']
    except (ValueError, OverflowError):
        return None
    return text if period_end is not None else None


# A month and day anywhere in a cell, the month written out or cut short: "Jun. 30,",
# "As of December 31,", "Sept. 30, 2024"
_ANY_MONTH_DAY = re.compile(
    r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December'
    r'|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?\s+\d{1,2}\b', re.IGNORECASE)


def _names_period(text: str) -> bool:
    """Whether a header cell names a period: a span ("Three Months Ended"), a year, a month and
    day ("Jun. 30,", "As of December 31,"), or any cell the header parser reads as a period,
    alone or with a year after it ("Three Months Ended Jun. 30,", "Q4", "Full Year"). A banner
    ("(Unaudited)", "GAAP", "2024 Outlook") does not (GH #2082)."""
    text = re.sub(r'\s+', ' ', _FOOTNOTE_MARKER.sub('', text)).strip()
    if _SPAN_PHRASE.match(text) or _is_bare_year(text) or _ANY_MONTH_DAY.search(text):
        return True
    for header in (text, f'{text} - 2024'):
        try:
            period = _parse_period_header(header)
        except (ValueError, OverflowError):
            continue
        if period['period_end'] or period['fiscal_period'] or period['duration_months']:
            return True
    return False


def _stack_names_period(texts: List[str]) -> bool:
    """Whether any run of the stacked header cells over a column, joined top to bottom, names
    a period: "For the Six Months Ended" over "Jun. 30," does as a pair."""
    return any(_names_period(' - '.join(texts[i:j]))
               for i in range(len(texts)) for j in range(i + 1, len(texts) + 1))


# The length of a period: "Three", "Twelve", "13", "Quarter", "Year", "Fiscal Year"
_SPAN_WORD = re.compile(
    r'\b(?:three|six|nine|twelve|thirteen|fifty-two|fifty-three|\d{1,3}|quarters?|years?)\b'
    r'(?=[^.;]*\bended\b)', re.IGNORECASE)


def _names_two_spans(text: str) -> bool:
    """Whether header text names more than one period length before an "ended": "Three and
    Twelve Months Ended", "Quarter and Year Ended" (GH #2082)."""
    words = {w.lower().rstrip('s') for w in _SPAN_WORD.findall(text)}
    return len(words) > 1


def _is_bare_year(text: str) -> bool:
    """A year on its own, such as "2024", or "2024(1)" with a footnote marker."""
    return bool(_BARE_YEAR.match(_FOOTNOTE_MARKER.sub('', text).strip()))


def _with_dated_phrases(row, occupied: frozenset = frozenset(), covered=lambda start: False):
    """A header row's non-empty, non-caption cells as (start, end, text), with each run of bare
    years that directly follows a dated phrase labelled with it: "Quarters Ended December 31, |
    2024 | 2023" gives "Quarters Ended December 31, - 2024" and "... - 2023". Any other cell
    ends the run. A phrase with no year after it in its row stays a cell of its own, so it
    still heads the columns below it, and so does a phrase with a value cell under it (a grid
    column in ``occupied``, even a "-" placeholder): that one is a column, not the years' period.
    A year under header cells of earlier rows that name a period (``covered(start)``) is left
    to them, as they already name its period ("Three Months Ended June 30," over "December 31, | 2024")."""
    out = []
    pending = None  # the dated phrase cell (start, end, text) the bare years after it take
    phrase = None  # its text, cleaned
    used = False
    for (s, e, text) in row:
        if not text or _is_scale_caption(text):
            continue
        if pending and _is_bare_year(text) and not covered(s):
            out.append((s, e, f'{phrase} - {text}'))
            used = True
            continue
        if pending and not used:
            out.append(pending)
        pending, phrase, used = None, None, False
        dated = _period_phrase(text, s, e, occupied)
        if dated:
            pending, phrase = (s, e, text), dated
        else:
            out.append((s, e, text))
    if pending and not used:
        out.append(pending)
    return out


def _is_dash(text: str) -> bool:
    return bool(text) and all(ch in '—–-' for ch in text.strip())


# A cell of footnote markers only: "1", "2, 3, 4", "1,5". A number in parentheses is not one,
# since "(2)" in a value column is a negative amount.
_MARKER_CELL = re.compile(r'^\d{1,2}(?:\s*,\s*\d{1,2})*$')


def _footnote_marker_column(table_node) -> Optional[int]:
    """The grid column of a trailing cell of footnote markers that sits after the value columns
    (GH #2165), else None. Caterpillar's statements put "1" or "1,5" in a cell of its own after
    the last segment column, and it was read as one more value column.

    The column counts as markers only when it is the right-most column where a value cell
    starts, no header cell is over it, every cell there holds only markers, and fewer than half
    of the rows with values have one: a real value column is filled on most rows."""
    columns = {}
    rows_with_values = 0
    for row in table_node.rows:
        col = 0
        label_seen = False
        has_value = False
        for cell in row.cells:
            content = cell.content.strip()
            start, col = col, col + max(cell.colspan or 1, 1)
            if not content:
                continue
            if not label_seen and not _is_numeric_or_currency(content):
                label_seen = True
                continue
            columns.setdefault(start, []).append(content)
            has_value = True
        rows_with_values += has_value
    if len(columns) < 2:
        return None
    last = max(columns)
    cells = columns[last]
    if not all(_MARKER_CELL.match(c) for c in cells) or len(cells) * 2 >= rows_with_values:
        return None
    for header in table_node.headers or []:
        col = 0
        for cell in header:
            start, col = col, col + max(cell.colspan or 1, 1)
            if cell.content.strip() and start <= last < col:
                return None
    return last


def _header_text(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip()


def _is_heading_text(text: str) -> bool:
    """Whether a cell is worded as a column heading: a period ("Q4", "June 30, 2025"), a year, or
    a change heading in words ("% Change"). A value such as "5%" or "—" is not one."""
    if _names_period(text) or _YEAR_PATTERN.search(text):
        return True
    return (_is_change_column(text) and any(ch.isalpha() for ch in text)
            and not any(ch.isdigit() for ch in text))


def _repeats_header_row(label: str, values: List[str], header_texts: List[List[str]]) -> bool:
    """Whether a body row is one of the table's header rows printed again: its cells after the
    label are that header row's cells after its first ("2024 | 2023 | % Change | ..."), or the
    whole row is the header row ("Q4 | Full Year"). A row of years that is not a copy of a
    header row ("Maturity | 2027 | 2029") is data, and so is a single value that copies a
    header cell unless it is a change heading.

    The parser can read a data row near the top as a header row ("Current assets | — | —",
    "Sales growth | 5%"), and a later row with the same values is still data. So one of the
    repeated cells has to be worded as a heading."""
    row = [_header_text(v) for v in values]
    if not any(_is_heading_text(v) for v in row):
        return False
    for header in header_texts:
        if [_header_text(label)] + row == header:
            return True
        if row == header[1:] and (len(row) >= 2 or all(_is_change_column(v) for v in row)):
            # One cell is enough when it is a change heading: "Full Year | % Change" under
            # "Q4 | % Change" heads the second block of J&J's sales tables
            return True
    return False


def _block_period(text: str) -> Optional[str]:
    """The fiscal period a heading gives the rows below it, as header text that takes a year
    after it ("Q4", "Full Year"), else None (GH #2183). A dated heading ("Year Ended December
    31,") is not read here: a table that stacks those has no period (GH #2176)."""
    text = _header_text(_FOOTNOTE_MARKER.sub('', text)).rstrip(':').strip()
    return text if _parse_fiscal_label(f'{text} - 2024') else None


def _is_block_heading(label: str, values) -> bool:
    """Whether a body row heads a block of rows with a period: its label names one, and any
    cells after the label are column headings ("Full Year | % Change"). A period that
    _block_period does not read ("Nine Months") counts too: the block above ends there, and its
    period must not run on into the rows below."""
    if values and (_has_figure(values) or not any(_is_heading_text(text) for (_s, _e, text) in values)):
        return False
    return not _is_scale_caption(label) and _names_period_word(label)


def _corner_period(header_rows, body_cells) -> Optional[str]:
    """The period that the header rows name in the label column, over the first block of rows:
    J&J's "Q4" to the left of "% Change" (GH #2183)."""
    starts = [start for (label, _end, values) in body_cells if label for (start, _e, _text) in values]
    if not starts:
        return None
    period = None
    for row in _place_header_cells(header_rows):
        for (_start, end, text) in row:
            if text and end <= min(starts) and not _is_scale_caption(text) and _names_period_word(text):
                period = _block_period(text)
    return period


def _widen_change_heading(cells, leaves, label_end: int, value_rows):
    """Header cells with a "% Change" heading stretched over the columns it is centred on.

    J&J prints "% Change" over the middle two of four percent columns ("Reported | Operational |
    Currency | Adjusted Operational"), so by grid position the outer two were not change columns
    and 5.3% became $5,300,000 (GH #2183). The heading is stretched only when it is alone in its
    row beside a period in the label column ("Q4"), the columns after the years extend equally
    far on both sides of it, and the ones it does not cover show a "%" and no currency symbol.
    A column of amounts beside a heading that is not centred ("Currency impact") is left alone."""
    years = [leaf for leaf in leaves if _is_bare_year(leaf[3])]
    group = [leaf for leaf in leaves if not _is_bare_year(leaf[3])]
    if not years or not group or max(y[2] for y in years) > min(g[1] for g in group):
        return cells
    lo, hi = min(g[1] for g in group), max(g[2] for g in group)
    for i, (r, s, e, text) in enumerate(cells):
        if (r, s, e, text) in leaves or s < label_end or not (_is_change_column(text) and _is_heading_text(text)):
            continue
        beside = [c for c in cells if c[0] == r and c[1:] != (s, e, text)]
        if not beside or not all(c[2] <= label_end and _block_period(c[3]) for c in beside):
            continue
        if s - lo != hi - e or s <= lo:
            continue
        outside = [t for row in value_rows for (vs, _ve, t) in row if lo <= vs < s or e <= vs < hi]
        if any('%' in t for t in outside) and not any(sym in t for t in outside for sym in _CURRENCY_SYMBOLS):
            return cells[:i] + [(r, lo, hi, text)] + cells[i + 1:]
    return cells


def _header_rows_in_body(table_node, label_end: int) -> list:
    """Rows of header text that the HTML parser left among the body rows, above the first row
    with a value (GH #2176). Oracle's tables mark no header row, so the parser takes
    "2024 GAAP | Adj. | ... | GAAP | Non-GAAP" as the header and leaves the row above it,
    "Three Months Ended November 30, | % Increase (Decrease) in US $ | ...", in the body.
    Without it the percent-change columns are labelled "GAAP" and "Non-GAAP", and their 9%
    becomes a revenue fact of $9,000,000.

    A row counts only when it has text, none of it in the label column, and every cell names
    a period ("Three Months Ended November 30,") or a change column ("% Increase (Decrease)"),
    so a note such as "(Unaudited)" does not. One cell spanning all the value columns is a
    note, not a header: "(Unaudited, in millions, except % data)" would otherwise make every
    column a change column. And when a row further down names a period of its own ("Year
    Ended December 31," under a "Three Months Ended" block), in the label column or across
    the table too, no period row from the top is used, since it does not cover the blocks
    below it."""
    body = _body_cells(table_node.rows)
    value_starts = [start for _, _, cells in body for start, _, _ in cells]
    value_ends = [end for _, _, cells in body for _, end, _ in cells]
    if not value_starts:
        return []
    first_value, last_value = min(value_starts), max(value_ends)

    def names_period(text: str) -> bool:
        text = re.sub(r'\s+', ' ', text).strip()
        return bool(_SPAN_PHRASE.match(text) or _dated_phrase(text))

    def header_row_names_period(row) -> Optional[bool]:
        """Whether a row of header text over the value columns names a period, or None when the
        row is not header text."""
        col = 0
        cells = []
        for cell in row.cells:
            start, col = col, col + max(cell.colspan or 1, 1)
            text = re.sub(r'\s+', ' ', cell.content).strip()
            if text:
                cells.append((start, col, text))
        if not cells or any(start < label_end for start, _, _ in cells):
            return None
        if any(_is_numeric_or_currency(text) for _, _, text in cells):
            return None
        if len(cells) == 1 and cells[0][0] <= first_value and cells[0][1] >= last_value:
            return None
        periods = [text for _, _, text in cells if names_period(text)]
        if not all(text in periods or _is_change_column(text) for _, _, text in cells):
            return None
        return bool(periods)

    rows, period_rows, seen_value = [], [], False
    for row in table_node.rows:
        texts = [c.content.strip() for c in row.cells if c.content.strip()]
        if not texts:
            continue
        if any(_is_numeric_or_currency(text) for text in texts):
            seen_value = True
            continue
        if seen_value:
            if any(names_period(text) for text in texts):
                # A later block names its own period: the top one is not the whole table's
                return [r for r, is_period in zip(rows, period_rows, strict=True) if not is_period]
            continue
        named = header_row_names_period(row)
        if named is not None:
            rows.append(row.cells)
            period_rows.append(named)
    return rows


def _body_cells(rows) -> List[Tuple[Optional[str], int, List[Tuple[int, int, str]]]]:
    """Each body row as (label, grid column where the label ends, value cells as (start, end,
    text)), columns counted by colspan from the row's own first cell. The label is the first
    cell that is not a number or currency mark, and every other non-empty cell is a value, a
    "-" or "N/A" placeholder included. Both header paths read value positions from here, so
    they agree on whether a phrase has a value under it (GH #2082).

    A label with a rowspan is the label of the rows it spans too: one that holds figures and no
    label of its own takes it, with its cells placed after the cells that span down
    (GH #2186). No other rowspan is followed, because the data rows are aligned to the header
    without it: a row with a label of its own ("Int'l." under a "Product" that spans it) is
    read as it stands.

    A footnote row, a bare "(1)" followed only by text, has no label and no values: "(1)" reads
    as -1, and its cell would put a value under the label column (GH #2185)."""
    out = []
    above = None  # (label, column where it ends, its row's value columns) of a label that spans down
    spans: List[Tuple[int, int, int]] = []  # (start, end, rows left) of the cells that span down with it
    rows_left = 0  # rows the label still covers
    for row in rows:
        cells = [] if _is_footnote_row(row.cells) else row.cells
        label, label_end, values = _read_cells(cells)
        if above and rows_left > 0:
            rows_left -= 1
            taken = [(start, end) for (start, end, left) in spans if left > 0]
            spans = [(start, end, left - 1) for (start, end, left) in spans if left > 1]
            spans = sorted(spans + _row_spans(cells, taken))
            own_label, own_end, placed = _read_cells(cells, taken)
            if own_label is not None and _has_figure(placed):
                # A sub-item that spans down as well is the label of the rows under it
                own_rows = next((left for (_start, end, left) in spans if end == own_end), 0)
                if own_rows:
                    above, rows_left = (own_label, own_end, [(start, end) for (start, end, _text) in placed]), own_rows
            elif label is None and _has_figure(values):
                # Each figure sits in a value column of the label's own row. One that does not
                # is something else: a weighting left of the label (Coca-Cola's proxy), or an
                # unrelated row, since an empty <tr> is not kept and the span reaches past it
                if all(any(start <= at < end for (start, end) in above[2]) for (at, _end, text) in placed
                       if any(ch.isdigit() for ch in text)):
                    label, label_end, values = above[0], above[1], placed
        elif label is not None and _has_figure(values):
            spans = _row_spans(cells)
            rows_left = next((left for (_start, end, left) in spans if end == label_end), 0)
            above = (label, label_end, [(start, end) for (start, end, _text) in values])
        out.append((label, label_end, values))
    return out


def _is_footnote_row(cells) -> bool:
    """A bare "(1)" followed only by text, the way a table prints a footnote (GH #2185)."""
    texts = [c.content.strip() for c in cells if c.content.strip()]
    return (len(texts) > 1 and bool(_FOOTNOTE_MARKER.fullmatch(texts[0]))
            and not any(_is_numeric_or_currency(t) for t in texts[1:]))


def _read_cells(cells, taken=()):
    """One row's label, the column where it ends, and its value cells. ``taken`` holds the grid
    columns, as sorted (start, end), of cells that span down from the rows above."""
    label, label_end, values = None, 0, []
    col = 0
    for cell in cells:
        for (start, end) in taken:
            if start <= col < end:
                col = end
        text = cell.content.strip()
        start, col = col, col + max(cell.colspan or 1, 1)
        if not text:
            continue
        if label is None and not _is_numeric_or_currency(text):
            label, label_end = text, col
        else:
            values.append((start, col, text))
    return label, label_end, values


def _has_figure(values) -> bool:
    """Whether any value cell is a figure: not a year, which heads a column, nor a bare mark."""
    return any(any(ch.isdigit() for ch in text) and _is_numeric_or_currency(text) and not _is_bare_year(text)
               for (_s, _e, text) in values)


def _row_spans(cells, taken=()) -> List[Tuple[int, int, int]]:
    """(start, end, rows below it still covers) of each cell of a row that has a rowspan, placed
    after the ``taken`` columns as _read_cells places them."""
    spans, col = [], 0
    for cell in cells:
        for (start, end) in taken:
            if start <= col < end:
                col = end
        start, col = col, col + max(cell.colspan or 1, 1)
        if (cell.rowspan or 1) > 1:
            spans.append((start, col, cell.rowspan - 1))
    return spans


def _value_columns(rows) -> frozenset:
    """Grid columns where a value cell starts in the rows that become data rows: those with a
    label and a value, as _extract_clean_dataframe keeps them (GH #2082)."""
    return frozenset(start for (label, _end, values) in _body_cells(rows) if label and values
                     for (start, _e, _text) in values)


# A comparison column beside fiscal labels: "Q/Q", "Y/Y", "QoQ", "% Change" (GH #2082). Narrower
# than _is_change_column, which a row label such as "Next rate change" also matches.
_COMPARISON_HEADING = re.compile(r'^(?:[QY]\s*/\s*[QY]|QoQ|YoY|%.*)$', re.IGNORECASE)


def _is_fiscal_label(text: str) -> bool:
    return _parse_fiscal_label(re.sub(r'\s+', ' ', _FOOTNOTE_MARKER.sub('', text)).strip()) is not None


def _fiscal_label_headers(texts: List[str]) -> List[str]:
    """The column headers of a row of fiscal labels with no date ("1Q24 | 2Q24 | FY24",
    "Q4 FY25 | Q3 FY25 | Q/Q | Y/Y"), else []. At least two cells are fiscal labels and the
    others are comparison columns. A row with a label of its own ("Maturity | FY27 | FY29")
    is a data row (GH #2082)."""
    headers = [t for t in texts if not _is_scale_caption(t)]
    if sum(_is_fiscal_label(t) for t in headers) < 2:
        return []
    if not all(_is_fiscal_label(t) or _COMPARISON_HEADING.match(t) for t in headers):
        return []
    return headers


def _is_dash_under_year(cell, cells) -> bool:
    """A dash that is the only cell under a year in the row below it: McDonald's balance sheet
    reads its "Current assets | — | —" section row as a header row (GH #2082). With other cells
    beside it under the year ("- | Adjusted"), the dash is a column of its own and stays."""
    r, s, _, text = cell
    if not _is_dash(text):
        return False
    for (r2, s2, e2, t2) in cells:
        if r2 == r - 1 and s2 <= s < e2 and _YEAR_PATTERN.search(t2):
            # Removing it must leave the year a leaf over the same columns: it is alone under it
            return sum(1 for c in cells if c[0] == r and c[1] < e2 and c[2] > s2) == 1
    return False


def _is_span_row(cells, dated: bool = False) -> bool:
    """A header row of period-length cells ("Three Months Ended"), with change columns beside them.
    With ``dated`` (the date row below holds bare years) a phrase that names the end as well,
    "Quarters Ended December 31,", counts too (GH #2082). Over full dates it would turn
    "June 30, 2024" into an unreadable "December 31, - June 30, 2024"."""
    texts = [re.sub(r'\s+', ' ', c.content).strip() for c in cells if c.content.strip()]
    spans = [t for t in texts if _SPAN_PHRASE.match(t) or (dated and _dated_phrase(t))]
    return bool(spans) and all(t in spans or _is_change_column(t) for t in texts)


def _span_rows_above(table_node, date_header_rows: List[int], dated: bool = False) -> List[int]:
    """Indices of the span rows directly above the first date row found among the data rows."""
    if not date_header_rows:
        return []
    found = []
    for i in range(date_header_rows[0] - 1, -1, -1):
        cells = table_node.rows[i].cells
        if not any(c.content.strip() for c in cells):
            continue
        if not _is_span_row(cells, dated):
            break
        found.append(i)
    return sorted(found)


def _extract_clean_dataframe(table_node, fiscal_rows: bool = True, continued_headers=None) -> pd.DataFrame:
    """
    Extract a clean DataFrame from a TableNode using Cell metadata.

    Handles:
    - Collapsing empty spacer cells (colspan=3 patterns)
    - Merging $ symbols with adjacent numbers
    - Building proper column headers from multi-row headers
    - Detecting date headers from early data rows (no <thead>)

    ``fiscal_rows=False`` does not look for a row of fiscal labels among the data rows.

    ``continued_headers`` are the header rows of the table this one continues (see
    ``_continued_headers``). They label the columns only when the table has no header of its
    own, neither header rows nor a date row among its data rows, and its values line up under
    them; the DataFrame's ``_continued_headers`` attribute then says so (GH #2331).
    """
    header_cols = _extract_header_columns(table_node)

    # Fallback: try to extract date headers from early data rows
    date_headers_from_rows = []
    date_header_rows = []
    span_header_rows = []
    bare_years = False  # the date row holds years alone, so a dated phrase above it names them (GH #2082)
    if not header_cols:
        date_headers_from_rows, date_header_rows = _find_date_header_rows(table_node, fiscal_rows)
        bare_years = bool(date_headers_from_rows) and all(_is_bare_year(h) for h in date_headers_from_rows)
        span_header_rows = _span_rows_above(table_node, date_header_rows, dated=bare_years)
    inherited = continued_headers if not (header_cols or date_header_rows) else None

    row_labels = []
    row_data = []
    row_parent_contexts = []  # Parent context for each data row (for row type classification)
    row_positions = []  # Grid positions of each data row's value cells
    label_ends = []  # Grid column where each data row's label cell ends
    scale_labels = []  # Labels of the data rows and of the repeated header rows skipped below
    current_parent_context = ''  # Tracks the most recent label-only row

    # Skip later rows that hold only dates, once the header was read from such a row. A header
    # of fiscal labels ("1Q24 | 2Q24 | FY24") holds no date or year, so a data row whose
    # values look like years (a target or maturity row) stays (GH #2082).
    skip_date_rows = any(_YEAR_PATTERN.search(h) or _PARTIAL_DATE.match(h) for h in date_headers_from_rows)

    header_texts = [[_header_text(c.content) for c in h if c.content.strip()]
                    for h in (table_node.headers or inherited or [])]
    body_cells = _body_cells(table_node.rows)
    # The period named in the label column over the current block of rows, and each data row's
    block_period = _corner_period(table_node.headers or [], body_cells)
    row_block_periods = []
    # A trailing cell of footnote markers is not a value column (GH #2165)
    marker_column = _footnote_marker_column(table_node)
    for row_idx, row in enumerate(table_node.rows):
        cells = row.cells
        non_empty = [c for c in cells if c.content.strip()]
        if not non_empty or row_idx in date_header_rows or row_idx in span_header_rows:
            continue

        # Skip rows that only contain dates (already used as headers)
        if skip_date_rows:
            non_empty_contents = [c.content.strip() for c in cells if c.content.strip()]

            # Pattern for year-only cells
            year_only_pattern = re.compile(r'^(19|20)\d{2}$')

            is_date_only_row = (
                all(
                    _YEAR_PATTERN.search(c) or
                    _PARTIAL_DATE.match(c) or
                    year_only_pattern.match(c) or
                    _is_scale_caption(c)
                    for c in non_empty_contents
                )
                and any(
                    _YEAR_PATTERN.search(c) or _PARTIAL_DATE.match(c) or year_only_pattern.match(c)
                    for c in non_empty_contents
                )
            )
            if is_date_only_row:
                continue

        # (grid start, grid end, text) of each value cell, placed as _value_columns places them
        label_cell, label_cell_end, positioned_cells = body_cells[row_idx]
        if marker_column is not None and label_cell is not None:
            positioned_cells = [c for c in positioned_cells if c[0] != marker_column]
        data_cells = [text for (_s, _e, text) in positioned_cells]
        if label_cell and _is_block_heading(label_cell, positioned_cells):
            block_period = _block_period(label_cell)

        if label_cell and data_cells and _repeats_header_row(label_cell, data_cells, header_texts):
            # The header printed again partway down (J&J's "Q4 | Full Year" and "2024 | 2023 |
            # % Change" over its non-GAAP block) is not a row of values (GH #2177). Its label
            # can be the only place the table states its scale ("Non-GAAP ($ in Millions)").
            scale_labels.append(label_cell)
            continue
        if label_cell and data_cells:
            row_labels.append(label_cell)
            scale_labels.append(label_cell)
            # Track parent context for this row (used for row type classification)
            row_parent_contexts.append(current_parent_context)
            row_block_periods.append(block_period)
            merged_data = _merge_currency_symbols(data_cells)
            row_data.append(merged_data)
            row_positions.append(positioned_cells)
            label_ends.append(label_cell_end)
        elif label_cell and not data_cells and not _is_scale_caption(label_cell):
            # Label-only row (e.g., "Earnings per share:") — track as parent context.
            # A scale caption ("(in millions, except per share amounts)") is not one:
            # it made "Net sales" a per-share row, so it was left unscaled (GH #1781).
            current_parent_context = label_cell

    if not row_data:
        return pd.DataFrame()

    aligned = None
    # Header rows: the table's own, or the date row found among its data rows. A "% Change"
    # cell in that row is a column too, so its values stay out of the period columns (GH #1780).
    # A "Three Months Ended" row above a date row found among the data rows names the
    # period, so it stays part of the column label (GH #2076).
    header_rows = table_node.headers or inherited or [table_node.rows[i].cells for i in date_header_rows]
    if date_header_rows:
        spans = [row for row in table_node.headers if _is_span_row(row, dated=bare_years)]
        header_rows = spans + [table_node.rows[i].cells for i in span_header_rows + date_header_rows]
    if header_rows:
        label_end = max(set(label_ends), key=label_ends.count)
        if table_node.headers and not date_header_rows:
            # A header row the parser left in the body names the columns too (Oracle's
            # "% Increase (Decrease) in US $" over its "GAAP | Non-GAAP" columns)
            header_rows = _header_rows_in_body(table_node, label_end) + list(header_rows)
        aligned = _align_by_position(header_rows, row_positions, label_end)
    if aligned is not None:
        columns, padded_data = aligned
        df = pd.DataFrame(padded_data, columns=columns)
        df = _finish_dataframe(df, row_labels, row_parent_contexts, scale_labels, row_block_periods)
        if inherited:
            df.attrs['_continued_headers'] = True
        return df

    # A row of fiscal labels (they carry no four-digit year) is a header only when its labels
    # line up with the values under them. The left-to-right fallback below would zip "FY24 |
    # FY25" spanning "Low | High | Low | High" onto the first two values, so such a table is
    # read with no fiscal-label header, as before (GH #2082).
    if date_headers_from_rows and not any(_YEAR_PATTERN.search(h) for h in date_headers_from_rows):
        return _extract_clean_dataframe(table_node, fiscal_rows=False, continued_headers=continued_headers)

    num_cols = len(header_cols) if header_cols else max(len(r) for r in row_data)

    padded_data = []
    for row in row_data:
        if len(row) < num_cols:
            row = row + [None] * (num_cols - len(row))
        elif len(row) > num_cols:
            row = row[:num_cols]
        padded_data.append(row)

    if header_cols:
        columns = [c.full_header for c in header_cols][:num_cols]
    elif date_headers_from_rows:
        # Use dates extracted from early data rows
        columns = date_headers_from_rows[:num_cols]
        # Pad with Col_N if we need more columns
        while len(columns) < num_cols:
            columns.append(f"Col_{len(columns)}")
    else:
        columns = [f"Col_{i}" for i in range(num_cols)]

    if padded_data and len(columns) < len(padded_data[0]):
        columns.extend([f"Col_{i}" for i in range(len(columns), len(padded_data[0]))])

    df = pd.DataFrame(padded_data, columns=columns[:len(padded_data[0])] if padded_data else columns)
    return _finish_dataframe(df, row_labels, row_parent_contexts, scale_labels, row_block_periods)


def _finish_dataframe(df: pd.DataFrame, row_labels: List[str], row_parent_contexts: List[str],
                      scale_labels: List[str], row_block_periods: List[Optional[str]]) -> pd.DataFrame:
    """Set row labels, object dtype and parsed numbers on an extracted table."""
    if row_labels and len(row_labels) >= len(df):
        df.index = row_labels[:len(df)]
        df.index.name = "Item"

    # Ensure object dtype so mixed types (str, float, None) can coexist after conversion.
    # Without this, pandas StringDtype columns reject non-string values on assignment.
    df = df.astype(object)

    # The "%" and "$" printed beside each row's period values, read before parsing drops them.
    # Change columns ("% Change") carry a "%" on every row, so they are left out.
    periods = [i for i, col in enumerate(df.columns) if not _is_change_column(col)]
    df.attrs['_row_marks'] = [
        _row_marks([
            str(row[i]) for i in periods
            if row[i] is not None and not (pd.api.types.is_scalar(row[i]) and pd.isna(row[i]))
        ])
        for row in df.itertuples(index=False)
    ]

    # Convert numeric columns (using positional indexing to handle duplicate column names)
    for i, col in enumerate(df.columns):
        df.iloc[:, i] = df.iloc[:, i].apply(_parse_numeric)

    # Attach parent contexts for row type classification
    df.attrs['_row_parent_contexts'] = row_parent_contexts[:len(df)]
    # The labels to read a scale from, a skipped repeated header's included (GH #2177)
    df.attrs['_scale_labels'] = scale_labels
    # The period of each row's block, when the table stacks blocks of different periods over the
    # same year columns (GH #2183)
    if len({period for period in row_block_periods if period}) > 1:
        df.attrs['_row_block_periods'] = row_block_periods[:len(df)]

    return df


def _extract_header_columns(table_node) -> List[_CleanColumn]:
    """Extract logical column structure from headers."""
    columns = []

    if not table_node.headers:
        return columns

    # For single header row, extract date columns directly
    if len(table_node.headers) == 1:
        return _single_row_date_columns(table_node)

    # For multi-row headers, use parent/child logic
    parent_headers = {}
    col_pos = 0
    for cell in table_node.headers[0]:
        content = cell.content.strip()
        if content:
            for i in range(cell.colspan):
                parent_headers[col_pos + i] = content
        col_pos += cell.colspan

    if len(table_node.headers) >= 2:
        col_pos = 0
        for cell in table_node.headers[1]:
            content = cell.content.strip()
            if content and not content.startswith("(In ") and not content.startswith("(Dollars"):
                parent = parent_headers.get(col_pos, None)
                columns.append(_CleanColumn(header=content, parent_header=parent))
            col_pos += cell.colspan

    return columns


def _single_row_date_columns(table_node) -> List[_CleanColumn]:
    """The date columns of a table with one header row: the cells with a year in them.

    "Quarters Ended December 31," names the period of the bare years after it, unless a value
    cell sits under it and it is a column itself (GH #2082).
    """
    columns = []
    occupied = _value_columns(table_node.rows)
    phrase = None
    col = 0
    for cell in table_node.headers[0]:
        start, col = col, col + max(cell.colspan or 1, 1)
        content = cell.content.strip()
        # Skip scale/unit descriptions and empty cells
        if not content or content.startswith("(In ") or content.startswith("(Dollars"):
            continue
        if not _YEAR_PATTERN.search(content):
            phrase = _period_phrase(content, start, col, occupied)
            continue
        labelled = bool(phrase) and _is_bare_year(content)
        columns.append(_CleanColumn(header=f'{phrase} - {content}' if labelled else content))
        phrase = phrase if labelled else None
    return columns


def _period_phrase(text: str, start: int, end: int, occupied) -> Optional[str]:
    """The dated phrase in a header cell over grid columns start..end, unless a value cell
    starts under it (then the cell is a column of its own), else None."""
    phrase = _dated_phrase(text)
    return phrase if phrase and not any(start <= v < end for v in occupied) else None


# A complete figure and the bracketed footnote marks after it: "1,704,861(2)", "(119) (2)",
# "12.5% (3)", "6,388(a)(b)", "6,388(1, 2)". A bracket on its own, "(2)", is a negative number.
_FOOTNOTED_FIGURE = re.compile(
    r'(?P<figure>[$€£¥]?\s*(?:\(\s*[$€£¥]?\s*[\d,]*\.?\d+\s*%?\s*\)|-?[$€£¥]?\s*[\d,]*\.?\d+)\s*%?)'
    r'(?:\s*,?\s*\((?:\d{1,2}|[a-zA-Z])(?:\s?,\s?(?:\d{1,2}|[a-zA-Z]))*\))+')


def _without_footnote_marks(s: str) -> str:
    """A figure without the bracketed footnote marks printed after it, or the text as it is."""
    if not s.rstrip().endswith(')'):
        return s
    # Whitespace is collapsed and only short text is matched: the pattern backtracks over long runs
    text = ' '.join(s.split())
    m = _FOOTNOTED_FIGURE.fullmatch(text) if len(text) <= 40 else None
    if not m:
        return s
    figure = m['figure'].strip()
    # "457(c)" and "10.72(a)" are references, not figures: a letter counts only after a number
    # printed as one, with a currency, comma, percent or bracket. "(1)(2)" is two marks.
    if re.fullmatch(r'\(\d{1,2}\)', figure) or (
            re.fullmatch(r'[\d.]+', figure) and re.search(r'\([a-zA-Z]', text)):
        return s
    # "2025 (1)" is a year with a note, the label of a maturity row
    if re.fullmatch(r'(?:19|20)\d\d', figure) and text[len(figure)] == ' ':
        return s
    return figure


def _is_numeric_or_currency(s: str) -> bool:
    """Check if string is a number or currency symbol."""
    s = _without_footnote_marks(s).strip()
    if s in ('$', '—', '-', '–', '%', '(', ')'):
        return True
    cleaned = s.replace(',', '').replace('$', '').replace('(', '').replace(')', '').replace('%', '').replace('*', '')
    if not cleaned:
        return False
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def _merge_currency_symbols(cells: List[str]) -> List[str]:
    """
    Merge standalone currency symbols and parentheses with adjacent numbers.

    Handles:
    - ['$', '100'] -> ['$100']
    - ['$', '$', '100'] -> ['$', '$100'] (consecutive $ handled)
    - ['100', '$'] -> ['100', '$'] (trailing $ kept as-is)
    - ['(', '0.09', ')'] -> ['(0.09)']
    - ['$', '(', '0.09', ')'] -> ['$(0.09)']
    """
    if not cells:
        return []

    # Pass 1: merge currency symbols with following cell
    merged = []
    i = 0
    while i < len(cells):
        cell = cells[i].strip()
        # Check if this is a currency symbol that should be merged
        if cell in ('$', '€', '£', '¥') and i + 1 < len(cells):
            next_cell = cells[i + 1].strip()
            # Only merge if next cell is not also a currency symbol
            if next_cell and next_cell not in ('$', '€', '£', '¥'):
                merged.append(f"{cell}{next_cell}")
                i += 2
                continue
        merged.append(cell)
        i += 1

    # Pass 2: merge parentheses with adjacent numbers
    # e.g. ['(', '0.09', ')'] -> ['(0.09)']
    # e.g. ['$(', '0.09', ')'] -> ['$(0.09)']
    result = []
    i = 0
    while i < len(merged):
        cell = merged[i].strip()
        # Check for opening paren (standalone or trailing on currency like '$(')
        if cell.endswith('(') and i + 1 < len(merged):
            # Collect the number and optional closing paren
            prefix = cell  # e.g. '(' or '$('
            num = merged[i + 1].strip()
            if i + 2 < len(merged) and merged[i + 2].strip() == ')':
                result.append(f"{prefix}{num})")
                i += 3
            else:
                result.append(f"{prefix}{num}")
                i += 2
        else:
            result.append(cell)
            i += 1
    return result


def _parse_numeric(val) -> Union[float, str, None]:
    """
    Parse a string value to numeric.

    Returns:
        float if parseable, original string if not numeric, None if empty/null
    """
    # Handle Series/array values (shouldn't happen but be defensive)
    if isinstance(val, (pd.Series, pd.DataFrame)):
        return None

    # Use try/except for pd.isna to handle edge cases
    try:
        if val is None or (pd.api.types.is_scalar(val) and pd.isna(val)):
            return None
    except (ValueError, TypeError):
        pass

    # "1,704,861(2)" is 1,704,861 with a footnote, not a negative 17,048,612
    s = _without_footnote_marks(str(val)).strip()
    if s in ('—', '-', '–', '', '*'):
        return None

    s_for_sign_check = s.replace('$', '').replace('€', '').replace('£', '').replace('¥', '').strip()
    negative = s_for_sign_check.startswith('(') or s_for_sign_check.endswith(')')
    cleaned = s.replace(',', '').replace('$', '').replace('€', '').replace('£', '').replace('¥', '').replace('(', '').replace(')', '').replace('%', '').replace('*', '').strip()

    try:
        num = float(cleaned)
        return -abs(num) if negative else num
    except ValueError:
        # Return original string for non-numeric values (e.g., "N/A", "n/m")
        return s
