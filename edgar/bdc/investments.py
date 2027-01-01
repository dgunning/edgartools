"""
BDC Portfolio Investment data models.

This module provides structured access to individual investment holdings
from a BDC's Schedule of Investments (SOI).
"""
import logging
import re
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from datetime import date
from functools import lru_cache
from typing import NamedTuple, Optional

import pandas as pd
from rich import box
from rich.panel import Panel
from rich.table import Table

from edgar.bdc.industry import (
    INDUSTRY_SOURCES, clean_industry_label, is_multi_member_industry, issuer_key, normalize_sector,
)
from edgar.exceptions import ValidationError
from edgar.richtools import repr_rich

log = logging.getLogger(__name__)

__all__ = [
    'DataQuality',
    'PortfolioInvestment',
    'PortfolioInvestments',
    'identifier_industry',
    'parse_investment_identifier',
]

# XBRL concepts for investment data
CONCEPT_FAIR_VALUE = 'us-gaap_InvestmentOwnedAtFairValue'
CONCEPT_COST = 'us-gaap_InvestmentOwnedAtCost'
CONCEPT_PRINCIPAL = 'us-gaap_InvestmentOwnedBalancePrincipalAmount'
CONCEPT_SHARES = 'us-gaap_InvestmentOwnedBalanceShares'
CONCEPT_INTEREST_RATE = 'us-gaap_InvestmentInterestRate'
CONCEPT_PIK_RATE = 'us-gaap_InvestmentInterestRatePaidInKind'
CONCEPT_SPREAD = 'us-gaap_InvestmentBasisSpreadVariableRate'
CONCEPT_PCT_NET_ASSETS = 'us-gaap_InvestmentOwnedPercentOfNetAssets'
CONCEPT_INDUSTRY_ENUMERATION = 'us-gaap_InvestmentIndustrySectorExtensibleEnumeration'
DIM_INDUSTRY_SECTOR = 'dim_us-gaap_IndustrySectorAxis'

# Entity-level aggregate concepts (not per-investment)
CONCEPT_NONACCRUAL_LOANS_FV = 'us-gaap:FairValueOptionLoansHeldAsAssetsAggregateAmountInNonaccrualStatus'

# Known investment types for parsing (order matters - more specific first)
INVESTMENT_TYPES = [
    # Secured Debt (used by some BDCs like Main Street)
    'First lien debt',
    'First lien secured debt',
    'Second lien debt',
    'Second lien secured debt',
    'Senior secured debt',
    'Secured debt',
    # Loans - most specific first
    'First lien senior secured revolving loan',
    'First lien senior secured delayed draw term loan',
    'First lien senior secured term loan',
    'First lien senior secured loan',
    'First-lien holdco loan',
    'First-lien revolving loan',
    'First-lien loan',
    'Second-lien loan',
    'First lien secured debt - delayed draw',
    'First lien secured debt - revolver',
    'First lien secured debt - term loan',
    '1st lien/senior secured debt',
    '2nd lien/senior secured debt',
    '1st lien/last-out unitranche',
    '1st lien, secured loan',
    '2nd lien, secured loan',
    'Second lien senior secured loan',
    'Senior secured revolving loan',
    'Senior secured term loan',
    'Senior secured loan',
    'Senior subordinated revolving loan',
    'Senior subordinated loan',
    'Junior secured loan',
    'Subordinated certificate',
    'Subordinate debt',
    'Subordinated debt',
    'Subordinated loan',
    'Subordinated note',
    'Structured note',
    'Unsecured debt',
    'Unsecured loan',
    'Mezzanine debt',
    'Mezzanine loan',
    'Convertible promissory note A',
    'Promissory note',
    'Other debt',
    'Corporate bonds',
    'Equipment financing',
    'Secured bond',
    'Unsecured bond',
    'Secured loan',
    'Term loan',
    'Revolver',
    'Revolving loan',
    # Preferred
    'Series A-1 preferred units',
    'Series A-1 preferred stock',
    'Series A preferred units',
    'Series A preferred shares',
    'Series A preferred stock',
    'Series B preferred units',
    'Series B preferred shares',
    'Series B preferred stock',
    'Series C-1 preferred shares',
    'Series C-2 preferred shares',
    'Series C preferred shares',
    'Series C preferred units',
    'Series D preferred units',
    'Series D units',
    'Series E units',
    'Senior preferred units',
    'Senior preferred stock',
    'Senior preferred interest',
    'Junior preferred stock',
    'Preferred equity interest',
    'Preferred shares',
    'Preferred stock',
    'Preferred units',
    'Preferred equity',
    # Common equity
    'Class A-1 common units',
    'Class A-2 common units',
    'Class A common units',
    'Class A common stock',
    'Class B common units',
    'Class B common stock',
    'Class C common units',
    'Common equity/warrants',
    'Common units',
    'Common stock',
    'Common shares',
    'Common equity',
    'Ordinary shares',
    # Class units (without common/preferred qualifier)
    'Class A-1 units',
    'Class A-2 units',
    'Class A units',
    'Class B units',
    'Class C units',
    'Class AA units',
    'Class C-1 units',
    # Member units (used by some BDCs like Main Street)
    'Class AA Preferred Member Units',
    'Class A Preferred Member Units',
    'Class B Preferred Member Units',
    'Preferred Member Units',
    'Class A Member Units',
    'Class B Member Units',
    'Member Units',
    # Other equity
    'LLC units',
    'LLC interest',
    'LP units',
    'LP interest',
    'Membership units',
    'Membership interest',
    'Member interest',
    'Class A membership units',
    'Class B membership units',
    'Partnership interest',
    'Partnership',
    'Equity interests',
    'Equity interest',
    'Earnout interests',
    'Equity',
    # Warrants
    'Warrants to purchase shares of common stock',
    'Warrant to purchase shares of common stock',
    'Warrant to purchase common stock',
    'Warrant to purchase units',
    'Warrants',
    'Warrant',
    'Options',
    # Series units
    'Series A common units',
    'Series B common units',
    'Series A units',
    'Series B units',
    'Series C units',
    # Class interests
    'Class A common interest',
    'Class B common interest',
    'Class A preferred units',
    'Class B preferred units',
    # Certificates
    'Trust certificates',
    'Subordinated certificates',
    'Senior certificates',
    'Certificates',
    # Notes
    'First lien senior secured note',
    'Second lien senior secured note',
    'First-lien note',
    'Second-lien note',
    'Senior secured note',
    'Senior subordinated note',
    'Subordinated note',
    'Unsecured note',
    # Partnership/LP interests
    'Limited partnership interests',
    'Limited partnership interest',
    'Limited partner interests',
    'Limited partner interest',
    'Limited partnership units',
    'General partnership interest',
    'Partnership units',
    'Class A LP interests',
    'Class A LP interest',
    'LP interests',
    # Notes (plural forms)
    'First lien senior secured notes',
    'Second lien senior secured notes',
    'Senior secured notes',
    'Senior subordinated notes',
    'Subordinated notes',
    'Unsecured notes',
    # Additional preferred
    'Series A-2 preferred shares',
    'Series A-3 preferred shares',
    'Series C-3 preferred shares',
    'Middle preferred shares',
    'Convertible preference shares',
    'Warrant to purchase shares of Series C preferred stock',
    'Warrant to purchase shares of Series A preferred stock',
    'Warrant to purchase shares of Series B preferred stock',
    # Additional common
    'Class A-1 common stock',
    'Series C common units',
    'Common member units',
    # BDC-specific instrument types
    'One stop',  # GBDC's primary type — unitranche / single-tranche loans
    'Delayed draw term loan',
    'Delayed draw',
    'Structured mezzanine',
    'Structured credit',
    'US Government Securities',
    'ABF Equity',  # Asset-based finance equity
    'Senior secured',  # HTGC format
    # Other
    'Loan instrument units',
    'Co-invest units',
    'Series E-1 preferred stock',
    'Warrant to purchase units of Class A common units',
    'First lien secured term loan',
    'First lien secured revolving loan',
    'First lien secured delayed draw loan',
    'First lien senior secured delayed draw loan',
    'Second lien senior secured term loan',
    'First lien delayed draw term loan',
    'First lien revolving line of credit',
    'First lien revolver',
    'Senior secured first lien term loan',
    'Senior secured revolving note',
    'Subordinated revolving loan',
    'Subordinated term loan',
    'Growth capital loan',
    'Preferred LP units',
    'Term debt',
    'Line of credit',
    'Fixed rate bond',
    'CLO notes',
    'Credit linked note',
    'Senior note',
    'Term note',
    'Secured note',
    'Convertible note',
    'Common LLC interests',
    'Class A LLC interests',
    'Fund Investment',
]


_STRUCTURED_FIELD_RE = re.compile(
    r'(?:\b(?:Initial Acquisition Date|Issuer Name|Type of Investment|'
    r'Industry Classification|Industry|Interest Rate|Acquisition|Maturity(?: Date)?)|'
    r'Investment Type)\b',
    re.IGNORECASE,
)

_PAIRED_INVESTMENT_TYPE_RE = re.compile(
    r'\b(?P<type>(?:First Lien Senior Secured Loan|Lien Senior Secured Loan|'
    r'First Lien Secured Debt|Second Lien Secured Debt|Unsecured Debt|Secured Debt|'
    r'Structured Products and Other|Common Equity|Preferred Equity|Warrants)'
    r'\s*[-\u2013\u2014]\s*.+?)'
    r'(?=\s+(?:Initial Acquisition Date|Acquisition|Interest Rate|Reference Rate|Maturity(?: Date)?|'
    r'SOFR|LIBOR|EURIBOR|SONIA|CORRA|BBKM|BBSY|Prime)\b|$)',
    re.IGNORECASE,
)

_PORTFOLIO_CATEGORY_RE = re.compile(
    r'^(?:debt investment|equity investment|affiliate investment|control investment|'
    r'controlled investment|other investment|equity and other investment|portfolio company|'
    r'non-controlled|non-affiliate)',
    re.IGNORECASE,
)

_GENERIC_COMPANY_MEMBER_RE = re.compile(
    r'^(?:inc|llc|l l c|lp|l p|ltd|limited|corp|corporation|company|'
    r'(?:holding|holdco|acquisition|international)(?: usa)?(?: inc| llc| ltd| limited|'
    r'corp| corporation)?)$',
    re.IGNORECASE,
)

# The labelled industry field some filers write into the identifier; the
# company-window parser stops at it and identifier_industry reads past it.
_INDUSTRY_LABEL_RE = re.compile(r'\bIndustry(?: Classification)?\b', re.IGNORECASE)


def _normalize_member_text(value: str) -> str:
    tokens = re.findall(r'[A-Za-z0-9]+', value.lower())
    return ' '.join(
        token[:-1] if len(token) > 3 and token.endswith('s') and not token.endswith('ss') else token
        for token in tokens
    )


def _strip_trailing_member_candidate(
    value: str,
    member_candidates: tuple[str, ...],
) -> str:
    """Remove a trailing taxonomy industry while preserving the company span."""
    normalized_value = _normalize_member_text(value)
    suffixes = [
        candidate for candidate in member_candidates
        if normalized_value.endswith(f' {candidate}')
        if not _PORTFOLIO_CATEGORY_RE.match(candidate)
        if not _GENERIC_COMPANY_MEMBER_RE.fullmatch(candidate)
    ]
    if not suffixes:
        return value.strip()

    suffix_tokens = len(max(suffixes, key=len).split())
    value_tokens = list(re.finditer(r'[A-Za-z0-9]+', value))
    company_name = value[:value_tokens[-suffix_tokens].start()].rstrip(' ,')
    return company_name.strip()


# The members of srt:RangeAxis bound a range, never a company or an industry,
# and filers label them for the interest-rate range tables they sit in: BXSL
# and CGBD label srt:MaximumMember "High" and srt:MinimumMember "Low". A one-word
# candidate reads as a schedule grouping in front of any borrower whose name
# opens with it, so BXSL's "High Street Buyer, Inc." came back as "Street
# Buyer, Inc." with industry "High" on every one of its four positions.
# srt_RangeMember is the domain itself; it passes the "ends with Member" filter
# and a filer can terse-label it with one word just as BXSL did its children.
_RANGE_BOUND_MEMBERS = frozenset({
    'srt_RangeMember', 'srt_MaximumMember', 'srt_MinimumMember',
    'srt_WeightedAverageMember', 'srt_ArithmeticAverageMember', 'srt_MedianMember',
})


def _get_investment_member_candidates(xbrl) -> tuple[str, ...]:
    """Collect normalized taxonomy member labels used to bound company names."""
    candidates = set()
    for element_name, element in xbrl.element_catalog.items():
        if not element_name.lower().endswith('member'):
            continue
        if element_name in _RANGE_BOUND_MEMBERS:
            continue
        for label in element.labels.values():
            candidate = re.sub(r'\s*\[Member\]\s*$', '', label).strip()
            if 1 < len(candidate) <= 120:
                normalized_candidate = _normalize_member_text(candidate)
                if normalized_candidate:
                    candidates.add(normalized_candidate)
    return tuple(candidates)


@lru_cache(maxsize=None)
def _compiled(pattern: str, flags: int = 0) -> re.Pattern:
    """Cache compiled patterns built at call time from this module's own
    INVESTMENT_TYPES vocabulary (181 entries) or a handful of fixed templates
    -- never from filing text, so the key is bounded and cannot grow without
    limit. re.match/search/sub/finditer already run every pattern through
    re's own 512-entry cache, but a single piped identifier touches roughly
    930 per-call patterns here (six sites, several looping over
    INVESTMENT_TYPES), which evicts entries other call sites still need, so
    almost every one recompiles on almost every call. Measured 2026-09-15:
    674 identifiers, 38.95s -> 1.58s with this cache (edgar skill, gap
    ledger, issue #50)."""
    return re.compile(pattern, flags)


def _known_investment_type_matches(identifier: str) -> list[re.Match]:
    matches = []
    for investment_type in INVESTMENT_TYPES:
        for match in _compiled(re.escape(investment_type), re.IGNORECASE).finditer(identifier):
            starts_at_boundary = match.start() == 0 or not identifier[match.start() - 1].isalnum()
            follows_member_code = bool(re.search(r'\b[A-Z]\d{1,3}$', identifier[:match.start()]))
            ends_at_boundary = match.end() == len(identifier) or not identifier[match.end()].isalnum()
            if (starts_at_boundary or follows_member_code) and ends_at_boundary:
                matches.append(match)
    matches = [
        match for match in matches
        if identifier.rfind('(', 0, match.start()) <= identifier.rfind(')', 0, match.start())
    ]
    return [
        match for match in matches
        if not any(
            other.start() <= match.start()
            and other.end() >= match.end()
            and (other.end() - other.start()) > (match.end() - match.start())
            for other in matches
        )
    ]


def _anchored_investment_type_match(identifier: str, type_matches: list[re.Match]) -> Optional[re.Match]:
    for match in sorted(type_matches, key=lambda item: item.start()):
        if re.search(
            r'\bInvestment(?:\s+[A-Z]\d{1,3})?\s*$',
            identifier[:match.start()],
            re.IGNORECASE,
        ):
            return match
    return None


def _portfolio_company_fields(
    identifier: str,
    member_candidates: tuple[str, ...] = (),
) -> Optional[tuple[str, str]]:
    relationship_equity = re.match(
        r'^(?:Control|Affiliate) Investments Equity Investments\s+(?P<company>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if relationship_equity and not _STRUCTURED_FIELD_RE.search(identifier):
        return relationship_equity.group('company').strip(), 'Equity'

    relationship_debt = re.match(
        r'^(?:Control|Affiliate) Investments Debt Investments\s+(?P<body>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if relationship_debt and not _STRUCTURED_FIELD_RE.search(identifier):
        body = relationship_debt.group('body')
        leading_types = [match for match in _known_investment_type_matches(body) if match.start() == 0]
        if leading_types:
            type_match = max(leading_types, key=lambda match: match.end())
            return body[type_match.end():].strip(), type_match.group().strip()

    short_term_investment = re.match(
        r'^Short-Term Investments\s+(?P<company>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if short_term_investment:
        return short_term_investment.group('company').strip(), 'Short-Term Investments'

    truncated_warrants = re.match(r'^/Warrants\s+(?P<company>.+)$', identifier, re.IGNORECASE)
    if truncated_warrants:
        company_name = re.sub(
            r'\s+-\s+Warrants$',
            '',
            truncated_warrants.group('company'),
            flags=re.IGNORECASE,
        ).strip()
        return company_name, 'Warrants'

    portfolio_match = re.match(
        r'^(?:Investments\s+)?in .+? Portfolio Companies\s+(?P<body>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if portfolio_match:
        body = portfolio_match.group('body')
    elif re.match(r'^(?:(?:First|Second) Lien/Senior Secured Debt|Preferred Stock and Units) .+ Interest Rate ',
                  identifier, re.IGNORECASE):
        body = identifier
    else:
        return None
    lien_prefix = re.match(
        r'^(?P<lien>First|Second) Lien\s*/\s*Senior Secured Debt\s+(?P<fields>.+)$',
        body,
        re.IGNORECASE,
    )
    if lien_prefix:
        investment_type = f"{lien_prefix.group('lien')} Lien/Senior Secured Debt"
        company_and_fields = lien_prefix.group('fields').strip()
    else:
        leading_types = [
            match for match in _known_investment_type_matches(body)
            if match.start() == 0
        ]
        if not leading_types:
            return None
        type_match = max(leading_types, key=lambda match: match.end())
        investment_type = type_match.group().strip()
        company_and_fields = body[type_match.end():].strip()

    continuation_units = re.match(
        r'^and (?P<type>Membership Units|Units)\s+(?P<fields>.+)$',
        company_and_fields,
        re.IGNORECASE,
    )
    if continuation_units:
        investment_type = f"{investment_type} and {continuation_units.group('type')}"
        company_and_fields = continuation_units.group('fields').strip()

    issuer_path = re.match(
        r'^(?P<type_path>/.*?)?(?:of Net Assets\s+)?Issuer(?: Name)?\s+(?P<fields>.+)$',
        company_and_fields,
        re.IGNORECASE,
    )
    if issuer_path:
        company_and_fields = re.sub(r'^(?:Issuer(?: Name)?\s+)+', '', issuer_path.group('fields').strip(), flags=re.IGNORECASE)
        type_path = issuer_path.group('type_path')
        if type_path:
            investment_type = f'{investment_type}{type_path.strip()}'
    field_match = re.search(
        r'\s+(?:Acquisitions?(?=\s+\d)|Maturity(?: Date)?|Industry(?: Classification)?|'
        r'Current Coupon|Interest Rate|Reference Rate(?: and Spread)?)\b',
        company_and_fields,
        re.IGNORECASE,
    )
    company_and_detail = company_and_fields[:field_match.start() if field_match else None].strip()
    repeated_type = _compiled(
        rf'^(?P<company>.+?)\s+(?:[-\u2013\u2014]\s+)?'
        rf'(?P<detail>{re.escape(investment_type)}\s*[-\u2013\u2014]\s*.+)$',
        re.IGNORECASE,
    ).match(company_and_detail)
    if repeated_type:
        company_name = repeated_type.group('company').strip()
        detail = repeated_type.group('detail').strip()
    else:
        company_and_detail = re.split(r'\s+[-\u2013\u2014]\s*', company_and_detail, maxsplit=1)
        if len(company_and_detail) == 1:
            legal_suffix_detail = re.match(
                r'^(?P<company>.+?\b(?:LLC|Inc\.?|LP|Corp\.?))\s*[-\u2013\u2014]\s*(?P<detail>.+)$',
                company_and_detail[0],
                re.IGNORECASE,
            )
            if legal_suffix_detail:
                company_and_detail = [
                    legal_suffix_detail.group('company'),
                    legal_suffix_detail.group('detail'),
                ]
        company_name = company_and_detail[0].strip()
        detail = company_and_detail[1].strip() if len(company_and_detail) > 1 else ''

    if detail:
        if detail.casefold().startswith(f'{investment_type.casefold()} -'):
            investment_type = detail
        elif detail.casefold() != investment_type.casefold():
            investment_type = f'{investment_type} - {detail}'
    if not re.search(r'\b(?:LLC|L\.L\.C\.|LP|L\.P\.|Inc\.?|Corp\.?|Ltd\.?|Limited)$',
                     company_name, re.IGNORECASE):
        company_name = _strip_trailing_member_candidate(company_name, member_candidates)
    named_facility = re.search(
        r'\s+(?P<facility>(?:First|Second) Lien,\s*Term Loan [A-Z0-9-]+)$',
        company_name,
        re.IGNORECASE,
    )
    if named_facility:
        company_name = company_name[:named_facility.start()].strip()
        investment_type = f"{investment_type} - {named_facility.group('facility')}"
    parenthetical_facility = re.search(
        r'\s+\((?P<facility>Revolver|(?:[^()]+ )?Delayed Draw Term Loan|'
        r'Term Loan [A-Z0-9-]+|Second Out|Third Out|Super Senior [A-Z])\)$',
        company_name,
        re.IGNORECASE,
    )
    if parenthetical_facility:
        company_name = company_name[:parenthetical_facility.start()].strip()
        investment_type = f"{investment_type} - {parenthetical_facility.group('facility')}"
    if 'warrant' in investment_type.casefold():
        company_name = re.sub(r'\s+\(Warrants?\)$', '', company_name, flags=re.IGNORECASE)
    if investment_type.casefold().startswith('preferred equity'):
        series = re.search(
            r'\s+\((?P<series>[A-Z]-\d+\s+Series)\)$',
            company_name,
            re.IGNORECASE,
        )
        if series:
            company_name = company_name[:series.start()].strip()
            investment_type = f"{investment_type} - {series.group('series')}"
        company_name = re.sub(r'\s+Preferred$', '', company_name, flags=re.IGNORECASE)
    return company_name, investment_type


def _structured_company_window(
    identifier: str,
    member_candidates: tuple[str, ...] = (),
) -> Optional[str]:
    portfolio_fields = _portfolio_company_fields(identifier, member_candidates)
    if portfolio_fields:
        return portfolio_fields[0]

    issuer_match = re.search(r'\bIssuer Name\s+', identifier, re.IGNORECASE)
    if issuer_match:
        tail = identifier[issuer_match.end():]
        end_match = re.search(
            r'\s+-\s+|\s+(?:First|Second)\s+Lien\s*-\s*|'
            r'\s+(?:Acquisition|Maturity(?: Date)?|Industry(?: Classification)?|'
            r'Current Coupon|Interest Rate|Reference Rate)\b',
            tail,
            re.IGNORECASE,
        )
        return tail[:end_match.start() if end_match else None].strip()

    type_field = re.search(
        r'(?:Investment Type|\b(?:Type of Investment|Facility Type))\b',
        identifier,
        re.IGNORECASE,
    )
    if type_field:
        return identifier[:type_field.start()].strip()

    industry_field = _INDUSTRY_LABEL_RE.search(identifier)
    if industry_field:
        return identifier[:industry_field.start()].strip()

    type_matches = _known_investment_type_matches(identifier)
    if type_matches:
        type_match = _anchored_investment_type_match(identifier, type_matches)
        if type_match is None:
            type_match = max(type_matches, key=lambda match: (match.start(), match.end() - match.start()))
        company_window = identifier[:type_match.start()]
        return re.sub(
            r'\bInvestment(?:\s+[A-Z]\d{1,3})?\s*$',
            '',
            company_window,
            flags=re.IGNORECASE,
        ).strip()
    return None


def _match_company_candidate(window: str, member_candidates: tuple[str, ...]) -> Optional[str]:
    category_matches = list(
        re.finditer(
            r'\b(?:Equity and Other Investments|Debt Investments|Equity Investments|Other Investments)\b',
            window,
            re.IGNORECASE,
        )
    )
    if len(category_matches) > 1:
        window = window[category_matches[-1].start():].strip()

    window_tokens = list(re.finditer(r'[A-Za-z0-9]+', window))
    normalized_window = _normalize_member_text(window)
    suffixes = [
        candidate for candidate in member_candidates
        if normalized_window == candidate or normalized_window.endswith(f' {candidate}')
        if not _PORTFOLIO_CATEGORY_RE.match(candidate)
        if normalized_window == candidate or not _GENERIC_COMPANY_MEMBER_RE.fullmatch(candidate)
    ]
    if suffixes:
        company_tokens = len(max(suffixes, key=len).split())
        company_start = window_tokens[-company_tokens].start()
        if window.rfind('(', 0, company_start) <= window.rfind(')', 0, company_start):
            company_name = window[company_start:].strip()
            if company_name.count('(') >= company_name.count(')'):
                return company_name

    # TSLX moved its CLOs from Other Investments to Structured Credit Investments.
    category = re.match(r'^(?:Other|Structured Credit) Investments\s+(?P<company>.+)$', window, re.IGNORECASE)
    if category:
        return category.group('company').strip()

    # Typed identifiers may not have a company member. In that case, remove
    # portfolio/category prefixes and the longest taxonomy industry prefix.
    cleaned_window = re.sub(
        r'^(?:(?:[A-Z]?Investments[-\u2013\u2014][\w/-]+|'
        r'Non-(?:control|controlled)/Non-Affiliate(?:d)?(?: Investments)?|'
        r'Non-Controlled/Affiliate Investments|'
        r'Non-affiliate Investments|Controlled Affiliate Investments|Controlled Investments|'
        r'Affiliate Investments|Control Investments|Debt Investments|Equity Investments|Warrants?|'
        r'Issuer Name|'
        r'Equity and Other Investments|Equity Securities|Corporate Bonds|CLO Mezzanine|CLO Equity|'
        r'US Corporate Debt|U\.S\. Debt|'
        r'Senior Secured U\.S\. Notes|U\.S\. Dollar|European Currency|British Pound|'
        r'Canadian Dollar|Australian Dollar|New Zealand Dollar|'
        r'First Lien Senior Secured U\.S\. Debt|'
        r'Second Lien Senior Secured(?: U\.S\. Debt)?|'
        r'First Lien Senior Secured Canadian Debt(?: Information)?|'
        r'Portfolio Company (?:Debt Securities|Equity Investments|Warrant Investments)\s*'
        r'[-\u2013\u2014]\s*(?:United States|Canada|Europe))\s+)+',
        '',
        window,
        flags=re.IGNORECASE,
    )
    removed_prefix = cleaned_window != window
    acronym_prefix = re.match(
        r'^.+?\(["\'](?P<acronym>[^"\']+)["\']\)\s+(?P<company>.+)$',
        cleaned_window,
    )
    if acronym_prefix and _normalize_member_text(acronym_prefix.group('acronym')) in member_candidates:
        cleaned_window = acronym_prefix.group('company').strip()
        removed_prefix = True
    last_prefix = None
    for _ in range(4):
        cleaned_tokens = list(re.finditer(r'[A-Za-z0-9]+', cleaned_window))
        normalized_cleaned = _normalize_member_text(cleaned_window)
        suffixes = [
            candidate for candidate in member_candidates
            if normalized_cleaned == candidate or normalized_cleaned.endswith(f' {candidate}')
            if not _PORTFOLIO_CATEGORY_RE.match(candidate)
            if normalized_cleaned == candidate or not _GENERIC_COMPANY_MEMBER_RE.fullmatch(candidate)
        ]
        if suffixes:
            company_tokens = len(max(suffixes, key=len).split())
            company_start = cleaned_tokens[-company_tokens].start()
            if cleaned_window.rfind('(', 0, company_start) <= cleaned_window.rfind(')', 0, company_start):
                company_name = cleaned_window[company_start:].strip()
                if company_name.count('(') >= company_name.count(')'):
                    return company_name

        prefixes = [
            candidate for candidate in member_candidates
            if normalized_cleaned.startswith(f'{candidate} ')
            if not _GENERIC_COMPANY_MEMBER_RE.fullmatch(candidate)
        ]
        if not prefixes:
            return cleaned_window.strip() if removed_prefix else None
        prefix = max(prefixes, key=len)
        # A candidate that fills the whole first pipe segment is the company the
        # filer tagged, not a grouping in front of it: PSEC's "First Tower Finance
        # Company LLC | Consumer Finance | First Lien Term Loan ..." lost the
        # company here and kept "First Lien" (GH #1373). SLRC also tags its
        # headings ("Senior Secured Loans"), so a segment holding an instrument
        # or a portfolio category is still a prefix.
        first_segment = cleaned_window.split(' | ', 1)[0].strip()
        if (
            first_segment != cleaned_window.strip()
            and _normalize_member_text(first_segment) == prefix
            and not _PORTFOLIO_CATEGORY_RE.match(prefix)
            and not _known_investment_type_matches(first_segment)
        ):
            return first_segment
        if prefix == last_prefix:
            return cleaned_window.strip()
        prefix_tokens = len(prefix.split())
        prefix_tail = cleaned_window[cleaned_tokens[prefix_tokens - 1].end():].strip()
        if re.fullmatch(r'[\s.,)]*\([^)]*\)', prefix_tail):
            return cleaned_window.strip()
        remaining_window = cleaned_window[cleaned_tokens[prefix_tokens].start():].strip()
        if _GENERIC_COMPANY_MEMBER_RE.fullmatch(_normalize_member_text(remaining_window)):
            return cleaned_window.strip()
        cleaned_window = remaining_window
        removed_prefix = True
        last_prefix = prefix
    return cleaned_window.strip()


def _extract_structured_investment_type(
    identifier: str,
    member_candidates: tuple[str, ...] = (),
) -> str:
    portfolio_fields = _portfolio_company_fields(identifier, member_candidates)
    if portfolio_fields:
        return portfolio_fields[1]

    type_field = re.search(
        r'(?:Investment Type|\b(?:Type of Investment|Facility Type|Security))\s+(?P<type>.+?)'
        r'(?=\s+(?:Initial Acquisition Date|Investment Date|Acquisition|Maturity(?: Date)?|'
        r'Interest Rate|Reference Rate|All in Rate|Benchmark|Industry Classification|Current Coupon)\b|$)',
        identifier,
        re.IGNORECASE,
    )
    if type_field:
        investment_type = type_field.group('type').strip()
        warrant_type = re.match(r'Warrants?\b', investment_type, re.IGNORECASE)
        if warrant_type:
            return warrant_type.group()
        return re.split(
            r'\s+(?=(?:SOFR|LIBOR|Prime|Fixed interest|Variable interest|\d+(?:\.\d+)?%))',
            investment_type,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()

    issuer_match = re.search(r'\bIssuer Name\b', identifier, re.IGNORECASE)
    if issuer_match:
        after_issuer = identifier[issuer_match.end():]
        dash_type = re.search(r'\s+-\s+(?P<type>.+?)\s+Acquisition\b', after_issuer, re.IGNORECASE)
        if dash_type:
            return dash_type.group('type').strip()

    type_matches = _known_investment_type_matches(identifier)
    if type_matches:
        match = _anchored_investment_type_match(identifier, type_matches)
        if match is None:
            match = max(type_matches, key=lambda item: (item.start(), item.end() - item.start()))
        return match.group().strip()
    return "Unknown"


def _bound_by_leading_member_candidate(company_name: str, member_candidates: tuple[str, ...]) -> str:
    """Cut *company_name* after the longest filing member it opens with, dropping an
    unlabelled industry that trails it ("Rotation Buyer, LLC (dba Rotating Machinery
    Services) Machinery")."""
    company_name = company_name.strip()
    normalized_company = _normalize_member_text(company_name)
    candidate_prefixes = [
        candidate for candidate in member_candidates
        if normalized_company == candidate or normalized_company.startswith(f'{candidate} ')
        if not _PORTFOLIO_CATEGORY_RE.match(candidate)
    ]
    if candidate_prefixes:
        company_tokens = list(re.finditer(r'[A-Za-z0-9]+', company_name))
        candidate_token_count = len(max(candidate_prefixes, key=len).split())
        if candidate_token_count < len(company_tokens):
            # The cut can fall inside "(GBP)" or before "- Term Loan": drop what it leaves open
            company_name = company_name[:company_tokens[candidate_token_count].start()].rstrip(' ,(-–—')
    return company_name


def _parse_percentage_hierarchy(
    identifier: str,
    member_candidates: tuple[str, ...],
) -> Optional[tuple[str, str]]:
    company_path = re.split(r'\s+Industry', identifier, maxsplit=1, flags=re.IGNORECASE)[0]
    company_path = re.sub(
        r'^(?:Investment\s+)?(?:Debt Investments|Equity Securities)\s*[-\u2013\u2014]\s*',
        '',
        company_path,
        flags=re.IGNORECASE,
    )
    hierarchy_match = re.match(
        r'^\d+(?:\.\d+)?%\s+.+?\s+[-\u2013\u2014]\s+\d+(?:\.\d+)?%\s+'
        r'(?P<type>.+?)\s+[-\u2013\u2014]\s+\d+(?:\.\d+)?%\s+(?P<company>.+)$',
        company_path,
        re.IGNORECASE,
    )
    if not hierarchy_match:
        return None

    company_name = _bound_by_leading_member_candidate(hierarchy_match.group('company'), member_candidates)
    investment_type = re.sub(r'\s*\(\d+\)$', '', hierarchy_match.group('type')).strip()
    return company_name, investment_type


def _parse_structured_identifier(
    identifier: str,
    member_candidates: tuple[str, ...],
) -> Optional[tuple[str, str]]:
    clo_subordinated_note = re.match(
        r'^(?P<company>.+?)\s+(?P<type>CLO Subordinated Notes)\s+(?P<detail>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if clo_subordinated_note:
        return (
            clo_subordinated_note.group('company').strip(),
            f"{clo_subordinated_note.group('type')} - "
            f"{clo_subordinated_note.group('detail').strip()}",
        )

    labeled_security = re.match(
        r'^(?P<company>.+?)\s+Industry\s+.+?\s+Security\s+(?P<type>.+?)'
        r'(?=\s+(?:Interest Rate|(?:\d+[DMY]\s+)?SOFR|Initial Acquisition Date|'
        r'Acquisition Date|Maturity)\b|$)',
        identifier,
        re.IGNORECASE,
    )
    if labeled_security:
        return labeled_security.group('company').strip(), labeled_security.group('type').strip()

    missing_security_label = re.match(
        r'^(?P<company>.+?)\s+Industry\s+.+?\s+'
        r'(?P<type>(?:Unsecured|Secured) Bond)\s+'
        r'(?=Interest Rate|Initial Acquisition Date|Acquisition Date|Maturity\b)',
        identifier,
        re.IGNORECASE,
    )
    if missing_security_label:
        return (
            missing_security_label.group('company').strip(),
            missing_security_label.group('type').strip(),
        )

    short_term_security = re.match(
        r'^(?P<company>.+?)\s+Short-Term Investments\s+'
        r'(?P<type>Money Market|Treasury Bill)\s+Interest Rate\b',
        identifier,
        re.IGNORECASE,
    )
    if short_term_security:
        return (
            short_term_security.group('company').strip(),
            f"Short-Term Investments - {short_term_security.group('type').strip()}",
        )

    continuation_units = re.match(
        r'^and (?P<type>Membership Units|Units)\s+(?P<company>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if continuation_units:
        company_name = _strip_trailing_member_candidate(
            continuation_units.group('company'),
            member_candidates,
        )
        return company_name, continuation_units.group('type')

    portfolio_category = re.match(
        r'^Investments in .+? Portfolio Companies\s+'
        r'(?P<category>Collateralized Loan Obligations|Derivatives|Joint Ventures|'
        r'Asset Manager Affiliates)\s+(?P<body>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if portfolio_category:
        category = portfolio_category.group('category')
        body = portfolio_category.group('body')
        clo = re.match(
            r'(?P<company>.+?)\s+(?P<type>CLO Fund Securities)\s+(?:Maturity|Interest Rate)\b',
            body,
            re.IGNORECASE,
        )
        if clo:
            return clo.group('company').strip(), clo.group('type')

        joint_venture = re.match(r'(?P<company>.+?)\s+Joint Venture$', body, re.IGNORECASE)
        if joint_venture:
            return joint_venture.group('company').strip(), 'Joint Venture'

        company_name = _strip_trailing_member_candidate(body, member_candidates)
        if category.casefold() == 'asset manager affiliates':
            duplicate_name = re.fullmatch(
                r'(?P<company>.+)\s+(?P=company)',
                company_name,
                re.IGNORECASE,
            )
            if duplicate_name:
                company_name = duplicate_name.group('company')
        return company_name, category

    us_equity = re.match(
        r'^U\.S\. (?:Preferred Stock|Warrants)\s+(?P<body>.+?)\s+'
        r'(?P<type>(?:[A-Z]-\d+\s+)?(?:Preferred|Warrants))\s+'
        r'Initial Acquisition Date\b',
        identifier,
        re.IGNORECASE,
    )
    if us_equity:
        company_name = _match_company_candidate(
            us_equity.group('body'),
            member_candidates,
        )
        if company_name:
            return company_name, us_equity.group('type')

    portfolio_fields = _portfolio_company_fields(identifier, member_candidates)
    if portfolio_fields:
        return portfolio_fields

    leading_warrant = re.match(
        r'^(?P<type>Warrants?)\s+(?P<company>.+)$',
        identifier,
        re.IGNORECASE,
    )
    if leading_warrant:
        company_name = _match_company_candidate(
            leading_warrant.group('company'),
            member_candidates,
        )
        if company_name:
            company_name = re.sub(r'Investment$', '', company_name).rstrip(',').strip()
            return company_name, leading_warrant.group('type')

    hierarchy_result = _parse_percentage_hierarchy(identifier, member_candidates)
    if hierarchy_result:
        return hierarchy_result

    paired_type = _PAIRED_INVESTMENT_TYPE_RE.search(identifier)
    if paired_type:
        company_name = _match_company_candidate(
            identifier[:paired_type.start()].strip(),
            member_candidates,
        )
        if company_name:
            company_name = re.sub(
                r'^\(?[^)]*(?:dba|f/?k/?a)[^)]*\)\s+',
                '',
                company_name,
                flags=re.IGNORECASE,
            )
            duplicate_name = re.fullmatch(r'(?P<company>.+)\s+(?P=company)', company_name, re.IGNORECASE)
            if duplicate_name:
                company_name = duplicate_name.group('company')
            company_name = re.sub(r'\s+[-\u2013\u2014]\s*$', '', company_name).strip()
            return company_name, paired_type.group('type').strip()

    if not _STRUCTURED_FIELD_RE.search(identifier) and not _known_investment_type_matches(identifier):
        return None

    company_window = _structured_company_window(identifier, member_candidates)
    if not company_window:
        return None

    security_detail = re.search(
        r'\s+[-\u2013\u2014]\s+(?P<detail>Series [A-Z0-9-]+|'
        r'Class [A-Z0-9-]+ Preferred|Preferred|Warrant|Put Option)$',
        company_window,
        re.IGNORECASE,
    )
    if security_detail:
        company_window = company_window[:security_detail.start()].strip()

    portfolio_equity_or_warrant = re.match(
        r'^Portfolio Company (?:Equity|Warrant) Investments\s*[-\u2013\u2014]',
        identifier,
        re.IGNORECASE,
    )
    if portfolio_equity_or_warrant:
        company_window = re.sub(
            r'\s+(?:One|Two|Three)$',
            '',
            company_window,
            flags=re.IGNORECASE,
        )

    company_name = _match_company_candidate(company_window, member_candidates)
    if company_name is None and (
        re.search(r'\bIssuer Name\b', identifier, re.IGNORECASE)
        or _portfolio_company_fields(identifier, member_candidates)
    ):
        company_name = company_window
    if company_name is None:
        return None

    investment_type = _extract_structured_investment_type(identifier, member_candidates)
    if investment_type == "Unknown":
        return None
    if portfolio_equity_or_warrant:
        company_name = re.sub(
            r'\s+(?:One|Two|Three)$',
            '',
            company_name,
            flags=re.IGNORECASE,
        )
        series = re.search(r'\s+Series\s+(?P<series>.+)$', identifier, re.IGNORECASE)
        if series:
            investment_type = f"{investment_type} - {series.group('series').strip()}"
        elif investment_type.casefold() == 'warrant':
            warrant_detail = re.search(
                r'\s+(?:Expiration|Maturity) Date\s+[A-Za-z]+\s+\d{1,2},\s+\d{4}\s+'
                r'(?P<series>Ordinary)$',
                identifier,
                re.IGNORECASE,
            )
            if warrant_detail:
                investment_type = f"{investment_type} - {warrant_detail.group('series')}"
    if security_detail:
        investment_type = f"{investment_type} - {security_detail.group('detail')}"
    company_name = re.sub(r'(?<=\S)Investment$', '', company_name).rstrip(',').strip()
    company_name = re.sub(r'\s+[-\u2013\u2014]\s*$', '', company_name).strip()
    company_name = re.sub(
        r'\s*\|\s*(?=(?:LLC|L\.L\.C\.|LP|L\.P\.|Inc\.?|Corp\.?)\b)',
        ', ',
        company_name,
        flags=re.IGNORECASE,
    ).rstrip('|').strip()
    facility = re.search(
        r'\s+\((?P<facility>Revolver|Delayed Draw|Term Loan)\)$',
        company_name,
        re.IGNORECASE,
    )
    if facility:
        company_name = company_name[:facility.start()].strip()
        facility_type = facility.group('facility')
        if facility_type.casefold() not in investment_type.casefold():
            investment_type = f'{investment_type} - {facility_type}'
    return company_name, investment_type


# Category-led identifiers (GH #1372) open with schedule headings, not the
# company: CGBD writes "Investment | Non-Affiliated Issuer | First Lien Debt |
# Auctane, Inc. | Transportation: Cargo", SLRC "Common Equity/Equity
# Interests/Warrants | KBH Topco LLC (Kingsbridge) | Multi-Sector Holdings",
# PFX "Controlled Investments - ECC Capital Corp. - Real Estate - Equity".
# A heading is a segment made only of these words; a company always carries
# at least one word outside them (a name, a legal form).
_HEADING_WORDS = frozenset({
    'investment', 'investments', 'issuer', 'issuers', 'portfolio', 'non',
    'affiliate', 'affiliated', 'control', 'controlled', 'credit', 'fund', 'funds',
    'debt', 'loan', 'loans', 'bank', 'first', 'second', 'lien', 'senior', 'junior',
    'secured', 'unsecured', 'subordinated', 'mezzanine', 'structured', 'note', 'notes',
    'bond', 'bonds', 'equity', 'equities', 'interest', 'interests', 'common', 'preferred',
    'stock', 'warrant', 'warrants', 'securities', 'other', 'and',
    # SLRC names its lending lines: "First Lien Life Science Senior Secured Loans",
    # "Second Lien Asset-Based Senior Secured Loans".
    'life', 'science', 'asset', 'based',
})

_RELATIONSHIP_LED_RE = re.compile(
    r'^(?:Non-Controlled/Non-Affiliated|Non-Controlled/Affiliated|Controlled|Affiliated|'
    r'Control|Affiliate) Investments?\s+-\s+(?P<body>.+)$',
    re.IGNORECASE,
)


_DUPLICATE_COUNTER_RE = re.compile(
    r'(\b(?:LLC|LP|L\.P\.|Inc\.?|Ltd\.?|Limited|Corp\.?|Corporation|Company|S\.A\.R\.L\.))'
    r'\s+(?:\d{1,2}|\(\d{1,2}\))$',
    re.IGNORECASE,
)


def _is_schedule_heading(segment: str) -> bool:
    words = re.findall(r'[A-Za-z]+', segment.lower())
    return bool(words) and all(word in _HEADING_WORDS for word in words)


def _split_trailing_instrument(segment: str) -> tuple[str, Optional[str]]:
    """Split the instrument off the end of a company segment: SLRC's "CardioFocus,
    Inc. Warrants" and "Venus Concept Ltd. Warrants (f/k/a Restoration Robotics)",
    CGBD's "Middle Market Credit Fund, LLC, Subordinated Loan and Member's Interest"."""
    for match in _known_investment_type_matches(segment):
        before = segment[:match.start()]
        if re.search(r'\S,\s+$', before):
            return before.rstrip(' ,'), segment[match.start():].strip()
        if (match.start() > 0 and before.endswith(' ')
                and re.fullmatch(r'\s*(?:\([^)]*\))?', segment[match.end():])):
            return before.strip(), match.group().strip()
    trailing = re.search(r'\s+(?P<type>Class [A-Z](?:-\d+)?)$', segment)
    if trailing:
        return segment[:trailing.start()].rstrip(' ,'), trailing.group('type')
    return segment, None


def _starts_with_instrument(text: str) -> bool:
    return any(match.start() == 0 for match in _known_investment_type_matches(text))


def _category_led_fields(identifier: str) -> Optional[tuple[str, str]]:
    """Company and investment type from an identifier that leads with schedule
    headings, or None when the identifier leads with anything else."""
    relationship_led = _RELATIONSHIP_LED_RE.match(identifier)
    if relationship_led and '|' not in identifier:
        # <Relationship> Investments - <Company>[ - <Industry>] - <Instrument>[ - <detail>]
        parts = [part.strip() for part in re.split(r'\s*[-–—]\s+', relationship_led.group('body'))]
        company_name, rest = parts[0], parts[1:]
        while rest and rest[0] == company_name:  # "NVTN LLC - NVTN LLC - Hotel, ..."
            rest = rest[1:]
        start = next((index for index, part in enumerate(rest) if _starts_with_instrument(part)), None)
        if start is None and any(_known_investment_type_matches(part) for part in rest[1:]):
            start = 1  # the instrument follows the industry
        if start is None:
            # No instrument: PFX's subtotal members ("... Investments - PHH Mortgage
            # Corp.", $3.9M, the sum of the rows under it). Naming them after the
            # company would count it twice in any grouping by company_name.
            return None
        return company_name, ' - '.join(rest[start:])

    # CGBD once omits the space: "Credit Fund | First Lien Debt |Vensure Employer ..."
    segments = [segment.strip() for segment in re.split(r'\s*\|\s*', identifier)]
    if len(segments) < 2 or not _is_schedule_heading(segments[0]):
        return None
    for position, segment in enumerate(segments):
        if _is_schedule_heading(segment):
            continue
        # The filer's duplicate counter after the legal form: "SCHP Purchaser, INC 2",
        # "Atlas US Finco, Inc. (1)".
        segment = _DUPLICATE_COUNTER_RE.sub(r'\1', segment)
        company_name, trailing_type = _split_trailing_instrument(segment)
        instruments = [
            heading for heading in segments[:position]
            if _known_investment_type_matches(heading)
        ]
        investment_type = trailing_type or (instruments[-1] if instruments else 'Unclassified')
        return company_name, investment_type
    return None


# Percent-headed identifiers (GH #2132) print each schedule heading with its
# share of net assets before the company: PNNT "Investments in Non-Controlled,
# Non-Affiliated Portfolio Companies - 148.3% First Lien Secured Debt - 78.4%
# Issuer Name CJX Borrower, LLC Maturity ...", GSBD "Investment Debt Investments
# – 217.3% United States - 204.3% 1st Lien/Senior Secured Debt - 195.7% <Company>
# Industry ...", SAR "Control investments - 12.8% - <Company> - <Industry> -
# <Instrument>". A heading holds no digit but an ordinal ("1st Lien"), so a
# coupon ("S + 6.00%") never ends one. GSBD drops the sign once ("195.7Blast
# Bidco") and spaces the point once ("195 .7%"), and marks a heading with a
# footnote: "1st Lien/Last-Out Unitranche (14) - 9.5%".
_PERCENT_HEADING_RE = re.compile(
    r'(?P<heading>(?:\d+(?:st|nd|rd|th)\b|[A-Za-z])(?:\d+(?:st|nd|rd|th)\b|\(\d{1,2}\)|[A-Za-z ,/&\'.–—-])*?)'
    r'\s*[-–—]?\s*'
    r'(?:\d{1,3}(?:,?\d{3})*(?: ?\.\d+)?%+|\d{1,3}\.\d(?=[A-Z]))'
    r'(?:\s+of\s+Net\s+Assets)?\s*[-–—]?\s*'
)
_RELATIONSHIP_PERCENT_PATH_RE = re.compile(
    r'^(?P<heading>(?P<relationship>(?:Non-control/Non-affiliate|Affiliate|Control) investments)'
    r'\s*[-–—]\s*\d+(?:\.\d+)?%+)(?:\s*\([a-z0-9]{1,2}\))*\s*[-–—]\s*(?P<body>.+)$',
    re.IGNORECASE,
)
# The fields that follow the company in the PNNT, PFLT and GSBD layout. GSBD
# runs words together: "Otodata Holdings, Inc.IndustryElectronic Equipment".
_PERCENT_HEADED_FIELD_RE = re.compile(
    r'\b(?:Industry|Maturity|Current Coupon|Interest Rate|Reference Rate|Basis Point)(?![a-z])'
)
# The facility PNNT and PFLT print after the company: "Dynata, LLC - Last-Out Term
# Loan", "RRA Corporate, LLC - Unfunded Term Loan 2", "OES Co-Invest, LP - Class A".
# "Funded" and "Unfunded" also follow the name without a dash ("CJX Borrower, LLC
# Funded Revolver"). A dash inside a name ("AFC - Dell Holding Corp.") is followed
# by none of these.
_PERCENT_HEADED_FACILITY_RE = re.compile(
    r'\s*(?:-+|[–—])?\s*\b(?=(?:LC )?(?:Un)?funded\b|Unfounded\b)|'
    r'\s+[-–—]\s+(?=(?:Revolver|Junior|Term Loan|Delayed|DIP\b|'
    r'Incremental|(?:Second |\d+(?:st|nd|rd|th) )?Amendment|Convertible|Promissory|Class\b|Series\b|'
    r'(?:First|Second|Third|Fourth|Last)[- ]Out|Second Lien|Common Equity|(?:Super )?Senior Preferred|Preferred))',
    re.IGNORECASE,
)
# The first heading names the relationship and nothing else: "Investments in
# Non-Controlled, Non-Affiliated Portfolio Companies", "Control investments",
# GSBD's "Investment Debt Investments - United States". Without that condition
# a company and loan up to its first coupon read as a heading ("Non-controlled/
# Non-Affiliated Investments High Tech Industries LogRhythm, Inc. First Lien
# Senior Secured Loan SOFR Floor 1.00%", BCSF). PNNT's "Related Party PSLF First
# Lien Secured Debt - 1002.1%" heads its joint venture's portfolio, which is not
# PNNT's own: naming those rows after the borrower would merge them with PNNT's
# direct positions.
_PERCENT_HEADED_FIRST_WORDS = _HEADING_WORDS | {'in', 'companies', 'united', 'states'}


def _is_percent_first_heading(heading: str) -> bool:
    words = re.findall(r'[A-Za-z]+', heading.lower())
    return (bool({'investment', 'investments'} & set(words))
            and all(word in _PERCENT_HEADED_FIRST_WORDS for word in words))


def _percent_headings(identifier: str) -> tuple[list[str], str]:
    """The leading "<heading> - NN.N%" segments and the text after them. Only the
    first heading may hold a spaced dash (GSBD's "Investment Debt Investments -
    United States"): a later one that holds a dash or a field name is SAR's
    "<Company> - <Industry> - <Loan> 9.30% PIK" or GSBD's "<Company> Industry ...
    Interest Rate 10.17%", which a coupon ends."""
    headings: list[str] = []
    position = 0
    while match := _PERCENT_HEADING_RE.match(identifier, position):
        heading = match.group('heading').strip(' -–—')
        if headings and (re.search(r'\s[-–—]\s', heading) or _PERCENT_HEADED_FIELD_RE.search(heading)
                         or re.search(r'\bIssuer\b', heading)):
            break
        headings.append(heading)
        position = match.end()
    return headings, identifier[position:].strip(' ,-–—')


def _instrument_headings(headings: list[str], rest: str) -> tuple[list[str], str]:
    """The instrument headings after the first, and *rest* without an unmarked one.

    PNNT prints a company before an instrument heading ("Walker Edison Furniture
    Company LLC First Lien Secured Debt - 0.4%"), so the heading is cut to the
    instrument. GSBD once omits the instrument's percent: "... 204.2% 2nd
    Lien/Senior Secured Debt - Tiger Acquisition, LLC (dba Sabre Industries)
    Industry ...".
    """
    instruments = []
    for heading in headings[1:]:
        matches = _known_investment_type_matches(heading)
        if matches:
            instruments.append(re.sub(r'\s*\(\d+\)$', '', heading[min(match.start() for match in matches):]))
    unmarked = re.match(r'(?P<heading>[^-–—]+?)\s+[-–—]\s+', rest)
    if unmarked and any(match.start() == 0 for match in _known_investment_type_matches(unmarked.group('heading'))):
        instruments.append(unmarked.group('heading'))
        rest = rest[unmarked.end():]
    return instruments, rest


def _field_led_company(rest: str, field: re.Match, member_candidates: tuple[str, ...]) -> str:
    """The company in PNNT's, PFLT's and GSBD's "[Issuer[ Name] ]<Company>[ - <facility>] <Field> ..."."""
    company_name = re.sub(r'^.*?\bIssuer(?: Name)?\s+', '', rest[:field.start()]).strip()
    facility = _PERCENT_HEADED_FACILITY_RE.search(company_name)
    if facility and facility.start() > 0:
        company_name = company_name[:facility.start()]
    company_name = _DUPLICATE_COUNTER_RE.sub(r'\1', company_name.strip(' ,-'))
    # GSBD leaves out the "Industry" field name once: "Altitude US Buyer, LLC
    # (dba Avantus Aerospace) Aerospace & Defense Interest Rate ...". With the
    # field name there ("UniVista Insurance Industry ...") or a name that ends
    # in its "(dba Quorum Software)", no industry trails the name.
    if field.group() != 'Industry':
        company_name = _bound_by_leading_member_candidate(company_name, member_candidates)
        if not company_name.endswith(')'):
            company_name = _strip_trailing_member_candidate(company_name, member_candidates)
    return company_name


def _dash_led_fields(rest: str, instruments: list[str]) -> Optional[tuple[str, str]]:
    """SAR's "<Company> - <Industry> - <Instrument>[ - <detail>]", or "<Company> -
    <Instrument>"; "Artemis Wax Corp.- Consumer Services" drops a space."""
    parts = [part.strip() for part in re.split(r'\s*[-–—]\s+', rest)]
    if len(parts) < 2:
        return None
    heading_type = instruments[-1] if instruments else None
    instrument_matches = _known_investment_type_matches(' - '.join(parts[1:] if len(parts) == 2 else parts[2:]))
    if instrument_matches:
        return parts[0], min(instrument_matches, key=lambda m: m.start()).group().strip()
    if len(parts) == 2:
        # PFLT: "Common Equity/Warrants - 15.1% Magnolia Topco LP - Class B"
        return (parts[0], heading_type) if heading_type else None
    # "Revolving Credit Facility (1M USD TERM SOFR+6.25%), 10.06% Cash, ..."
    investment_type = heading_type or re.split(r'\s*[(,]', parts[2])[0]
    if not investment_type:
        # No issuer: "Custom Millwork Software - First Lien Term Loan - (3M USD TERM SOFR+7.29%), ..."
        # puts the instrument second and only its rate third.
        instrument_matches = _known_investment_type_matches(parts[1])
        investment_type = (min(instrument_matches, key=lambda m: m.start()).group().strip()
                           if instrument_matches else 'Unclassified')
    return parts[0], investment_type


def _percent_headed_fields(
    identifier: str,
    member_candidates: tuple[str, ...] = (),
) -> Optional[tuple[str, str]]:
    """Company and investment type from an identifier that opens with
    "<heading> - NN.N%" segments, or None for any other identifier and for the
    filer's subtotals and roll-ups ("Related Party PSLF Investments - 1004.3%",
    "... - 299.4% - Total Consumer Services"), which keep their current names."""
    headings, rest = _percent_headings(identifier)
    if not headings or not _is_percent_first_heading(headings[0]):
        return None
    rest = re.sub(r'^(?:\([a-z0-9]{1,2}\)\s*)+[-–—]\s*', '', rest, flags=re.IGNORECASE)
    if not rest or re.search(r'(?:^|[-–—]\s)Total\b', rest):
        return None

    instruments, rest = _instrument_headings(headings, rest)
    field = _PERCENT_HEADED_FIELD_RE.search(rest)
    if not field:
        return _dash_led_fields(rest, instruments)
    company_name = _field_led_company(rest, field, member_candidates)
    return (company_name, instruments[-1] if instruments else 'Unclassified') if company_name else None


_POSITION_TYPE_RE = re.compile(
    r'^(?:First|Second|Third) Lien\b|'
    r'^(?:Subordinated|Debt|Equity|Preferred|Common|Bond|Private Equity|Trade Claim|'
    r'Bridge Loan|Escrow Receivable|Earn-?out(?: Receivable| Interest)?|JV Equity|'
    r'Institutional Shares|Interests|Shares|Tranche [A-Z] (?:Term )?Loan|'
    r'Class [A-Z0-9-]+(?: [A-Za-z]+)* (?:Units|Interests|Stock|Shares|Loans?)|'
    r'Preferred [A-Z] Units|Senior Term Loan|Structured Secured Note)'
    r'(?:$|\s|[-–])',
    re.IGNORECASE,
)


def _position_type(segment: str) -> Optional[str]:
    """Recognize an instrument in an explicitly delimited schedule field."""
    segment = segment.strip()
    if ('|' in segment or segment.casefold().startswith('equity real estate investment trusts')
            or _industry_key(re.sub(r'\s+\d+$', '', segment)) in _sector_vocabulary()):
        return None
    if _POSITION_TYPE_RE.match(segment) or _starts_with_instrument(segment):
        return segment
    return None


def _industry_delimited_position(identifier: str, member_candidates: tuple[str, ...]) -> Optional[tuple[str, str]]:
    """An explicit industry field between the issuer and its security."""
    parts = [part.strip() for part in identifier.split('|')]
    if len(parts) == 3 and (_industry_key(parts[1]) in _sector_vocabulary()
                            or _normalize_member_text(parts[1]) in member_candidates and _looks_like_industry(parts[1])):
        investment_type = _position_type(parts[2])
        if investment_type:
            return parts[0], re.sub(r'\s+\d+$', '', investment_type)
    before_type, separator, detail = identifier.rpartition(', ')
    if separator and _position_type(detail):
        # Industry names may themselves contain commas ("Hotels, Resorts &
        # Cruise Lines"). Match the full industry suffix from the taxonomy.
        for delimiter in re.finditer(r',\s+', before_type):
            industry = before_type[delimiter.end():]
            if (_industry_key(industry) in _sector_vocabulary()
                    or _normalize_member_text(industry) in member_candidates and _looks_like_industry(industry)):
                return before_type[:delimiter.start()], re.sub(r'\s+\d+$', '', detail)
    return None


def _delimited_position(identifier: str, member_candidates: tuple[str, ...]) -> Optional[tuple[str, str]]:
    # OCSL and PSEC put an industry between the issuer and its instrument.
    # ARCC, BBDC and NMFC also use pipes for an instrument and/or affiliation.
    if '|' in identifier:
        parts = [part.strip() for part in identifier.split('|') if part.strip()]
        # BXSL's annual and quarterly affiliation fields sometimes have an
        # empty pipe segment. Company names may include the word Acquisition.
        if len(parts) == 2 and re.search(r'\bAffiliated Issuer$', parts[-1], re.IGNORECASE):
            if re.fullmatch(r'(?:Other )?Cash and Cash Equivalents', parts[0], re.IGNORECASE):
                return parts[0], 'Cash and Cash Equivalents'
            company, separator, detail = parts[0].rpartition(' - ')
            if separator and _position_type(detail):
                return company, detail
            return parts[0], 'Unclassified'
        if _STRUCTURED_FIELD_RE.search(identifier):
            return None
        if len(parts) >= 2 and not _is_schedule_heading(parts[0]):
            # FSK puts the security before the industry pipe.
            company, separator, detail = parts[0].rpartition(', ')
            if separator and _position_type(detail):
                return company, detail
            for position in range(1, len(parts)):
                investment_type = _position_type(parts[position])
                if investment_type:
                    # The original identifier retains the tranche counter.
                    return parts[0], re.sub(r'\s+\d+(?:\.\d+)*$', '', investment_type)
        return None

    # FSK repeats some securities without the industry pipe, for example in
    # its affiliate roll-forward. Parse the same issuer in both schedules.
    company, separator, detail = identifier.rpartition(', ')
    if separator and re.fullmatch(
        r'(?:Trade Claim|Preferred Stock [A-Z]|Private Equity|Bond|Debt|Equity)(?:\s+\d+)?',
        detail.strip(), re.IGNORECASE,
    ):
        return company.rstrip(' ,'), re.sub(r'\s+\d+$', '', detail.strip())

    # GAIN and GLAD use a dash between the issuer and the security.
    dash = re.fullmatch(r'(?P<company>.+?)\s*[-–—]\s+(?P<type>.+)', identifier)
    if dash and not re.match(r'^\d+(?:\.\d+)?%', identifier):
        detail = dash.group('type')
        # RAND includes the principal or share count before the instrument.
        amount = re.match(r'\$?[\d,]+(?:\.\d+)?%?\s+(?P<type>.+)', detail)
        if amount and not re.search(r'\b(?:Note|Units?|Preferred|Common|Interest|Shares|Warrants?|Stock)\b',
                                    amount.group('type'), re.IGNORECASE):
            amount = None
        if (re.search(r'\bInvestments?\b', dash.group('company'), re.IGNORECASE)
                or re.search(r'\b(?:Interest Rate|Maturity Date|Acquisition Date|Investment Type)\b', identifier)
                or _PAIRED_INVESTMENT_TYPE_RE.search(identifier)):
            return None
        if amount:
            security = re.split(r',?\s+\$?[\d,]+\s+(?:at|in principal)|\s+at\s+\d|,?\s+due\s+', amount.group('type'), maxsplit=1)[0]
            return dash.group('company').strip(), security.rstrip(', ')
        if (_position_type(detail) and not _is_schedule_heading(dash.group('company'))
                and not _known_investment_type_matches(dash.group('company')) and '%' not in detail):
            return dash.group('company').strip(), detail

    # WHF's instrument is the final phrase, without a field delimiter.
    suffix = re.search(
        r'\s*,?\s+(?P<type>(?:First|Second) Lien Secured (?:Term|Revolving|Delayed Draw) Loan|'
        r'Subordinated Note|Class [A-Z] LLC Interests)'
        r'(?:,?\s+(?:One|Two|Three|Four|Five|[A-Z]|\d+))?$', identifier, re.IGNORECASE,
    )
    if suffix:
        return identifier[:suffix.start()].rstrip(' ,'), suffix.group('type')
    # A company with a legal name (including an alias) followed by a security
    # name, as in WhiteHorse and the abbreviated equity labels of BXSL.
    suffix = re.fullmatch(
        r'(?P<company>.+?\b(?:LLC|LP|Inc\.?|Corp\.?|Limited|Corporation|Ltd\.?)'
        r'(?:\s*\([^)]*\))?)\s*,?\s+(?P<type>(?:Class [A-Z0-9-]+ )?'
        r'(?:(?:Senior )?Preferred |Common )?(?:Units|Stock|Shares|Interests|Warrants))',
        identifier, re.IGNORECASE,
    )
    if suffix:
        return suffix.group('company'), suffix.group('type')
    joint_venture_note = re.fullmatch(r'(?P<company>.+\bJV(?:\s+\d+)?)\s+Notes', identifier)
    if joint_venture_note:
        return joint_venture_note.group('company'), 'Notes'
    return None


def _industry_prefixed_company(window: str, member_candidates: tuple[str, ...]) -> Optional[str]:
    """Remove a filed industry prefix from a window bounded by a security field."""
    normalized = _normalize_member_text(window)
    if (re.search(r'\(["\'][^"\']+["\']\)', window)
            or any(normalized.endswith(f' {candidate}') and not _GENERIC_COMPANY_MEMBER_RE.fullmatch(candidate)
                   and not _looks_like_industry(candidate) for candidate in member_candidates)):
        company = _match_company_candidate(window, member_candidates)
        if company:
            return company
    tokens = list(re.finditer(r'[A-Za-z0-9]+', window))
    for count in range(len(tokens) - 1, 0, -1):
        prefix = window[:tokens[count - 1].end()]
        if (_normalize_member_text(prefix) in member_candidates
                or _industry_key(prefix) in _sector_vocabulary()) and _looks_like_industry(prefix):
            return window[tokens[count].start():].strip()
    return _match_company_candidate(window, member_candidates)


def _industry_led_position(identifier: str, member_candidates: tuple[str, ...]) -> Optional[tuple[str, str]]:
    """CCAP, PSBD, TRIN and TCPC write the geography/industry before the issuer."""
    heading = re.match(
        r'^(?:Investments?\s+)?(?:United States|US|United Kingdom|Canada|Australia|'
        r'Switzerland|Belgium|France|Germany|Ireland|Netherlands|Luxembourg|Sweden)'
        r'\s+(?:(?:Debt|Equity) Investments\s+)?|'
        r'^Portfolio Company (?:Debt|Equity) Investments\s+|'
        r'^(?:Debt|Equity) Investments\s+(?=.+\bInvestment Type\b.+\bInterest Term\b)|'
        r'^(?:Debt Investments|Equity Securities)\s+(?=.+\b(?:Ref|Total Coupon)\b)',
        identifier, re.IGNORECASE,
    )
    if not heading:
        return None
    body = identifier[heading.end():]
    field = re.search(r'\s+(?:Investment Type|Type of Investment)\s+(?P<type>.+?)'
                      r'(?=\s+Investment Date|\s+Interest Term|\s+Interest Rate|\s+Maturity|\s+IR\b|$)', body)
    if not field:
        field = re.search(r'\s+IT\s+(?P<type>(?:Senior Secured|Unitranche) .+?)'
                          r'(?=\s+Interest Term|\s+Interest Rate|\s+Maturity|\s+IR\b|$)', body)
    if not field and identifier.startswith('Portfolio Company '):
        field = re.search(r'\s+Investment\s+(?P<type>(?:First|Second) Lien.+?|'
                          r'Class [A-Z0-9-]+ .+?|Common .+?|Preferred .+?|'
                          r'Delayed Draw|Corporate Bonds?|Structured Note|Collateralized Loan Obligation)'
                          r'(?=\s+Interest Rate|\s+Maturity Date|$)', body)
    if field:
        window, investment_type = body[:field.start()], field.group('type')
    else:
        security = re.search(
            r'\s+(?:Investment\s+)?(?P<type>Senior Secured First Lien (?:Delayed Draw Term Loan|Term Loan|Revolver)|'
            r'(?:First|Second) Lien(?: Sr Secured| Senior Secured)?'
            r'(?: Delayed Draw Term Loan| Term Loan| Revolver| Revolving Loan| Senior Secured Loan| Loan)|'
            r'First Lien Senior Secured (?:Revolving Loan|Loan)|Secured Loan|Equipment Financing|'
            r'Senior Note|Preferred Stock|Common Stock|Corporate Bond|Collateralized Loan Obligation)'
            r'(?=\s+(?:Investment Date|Interest Term|Interest Rate|Maturity|Ref|\()|$)',
            body, re.IGNORECASE,
        )
        if not security:
            return None
        window, investment_type = body[:security.start()], security.group('type')
    company = _industry_prefixed_company(window, member_candidates)
    if company:
        return company, investment_type
    return None


def _abbreviated_position(identifier: str) -> Optional[tuple[str, str]]:
    # PennantPark Floating Rate uses FLSD, PE and SD in its shortened labels.
    pp = re.match(
        r'^Inv in NCNA Prtfl Comp\s+(?:(?P<type>FLSD|PE|SD|Common Equity/Warrants)\s+)?'
        r'(?P<company>.+?)(?=\s+Acquisition\s+\d|$)', identifier,
    )
    if pp:
        company, _, detail = pp.group('company').partition(' - ')
        company = re.sub(r'^(?:Issuer(?: Name)?\s+)+', '', company, flags=re.IGNORECASE)
        investment_type = {'FLSD': 'First Lien Secured Debt', 'PE': 'Preferred Equity',
                           'SD': 'Subordinated Debt', 'Common Equity/Warrants': 'Common Equity/Warrants',
                           None: 'Unclassified'}[pp.group('type')]
        if detail:
            investment_type = detail
        return company, investment_type

    # OFS abbreviates security types inside otherwise prose identifiers.
    ofs = re.match(
        r'^Portfolio Company Investment Type (?:AI|NCNA(?: Inv\.)? '
        r'(?:Debt and Equity Inv\.|Structured Finance Securities))\s+'
        r'(?P<body>.+?)(?=\s+(?:Industry|IR|IAD)\b|$)',
        identifier,
    )
    if ofs:
        types = {'FLD': 'First Lien Debt', 'FDL': 'First Lien Debt',
                 'FLDR': 'First Lien Debt - Revolver', 'FDLR': 'First Lien Debt - Revolver',
                 'FLDDD': 'First Lien Debt - Delayed Draw', 'FDLDD': 'First Lien Debt - Delayed Draw',
                 'SLD': 'Second Lien Debt', 'CE': 'Common Equity', 'PE': 'Preferred Equity',
                 'SN': 'Subordinated Note', 'Warrant': 'Warrants',
                 'Warrants': 'Warrants', None: 'Unclassified'}
        body = ofs.group('body')
        instrument = re.search(r'\s+(?P<type>FLD|FDL|FLDR|FDLR|FLDDD|FDLDD|SLD|CE|PE|SN|Warrants?)\b'
                               r'(?:\s*\([^)]*\).*)?$', body)
        if instrument:
            return body[:instrument.start()], types[instrument.group('type')]
        return body, 'Unclassified'
    return None


def _compact_member_words(value: str) -> str:
    value = re.sub(r'(?<=[A-Z])(?=(?:LLC|LLP|LP)$)', ' ', value)
    return re.sub(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', ' ', value)


def _compact_member_position(identifier: str) -> Optional[tuple[str, str]]:
    """Horizon files compact typed members with a sector, company and instrument."""
    match = re.fullmatch(
        r'(?:Nonaffiliate|NoncontrolledAffiliate|ControlledAffiliate|CRFHJointVenture)'
        r'(?P<category>DebtInvestments|WarrantInvestments|Warrants|OtherInvestments|Equity)'
        r'(?:LifeScience|Healthcare|Technology|Sustainability)?'
        r'(?P<company>.+?)(?:Software|MedicalDevices?|Biotechnology|'
        r'Consumer[Rr]elatedTechnolog(?:ies|y)|OtherHealthcare(?:Services)?|OtherSustainability|'
        r'AlternativeEnergy|EnergyEfficiency|Communications?|InternetandMedia|'
        r'DataStorage|Networking|Diagnostics|InvestmentFunds)'
        r'(?P<type>CommonStockWarrants?|PreferredStockWarrants?|TermLoan|RevolverLoan|Revolver|CommonStock|'
        r'PreferredStock|RoyaltyAgreement|OtherInvestment)?'
        r'(?:One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten)?Member',
        identifier, re.IGNORECASE,
    )
    if match:
        return (_compact_member_words(match.group('company')),
                _compact_member_words(match.group('type') or re.sub(r'Investments$', '', match.group('category'), flags=re.IGNORECASE)))
    cash = re.fullmatch(r'(?:CRFHJointVenture)?Shortterm(?:Unrestricted|Restricted)Investments'
                        r'(?P<company>.+?)MoneyMarketDepositAccount(?:One|Two)?(?:Member)?', identifier, re.IGNORECASE)
    if cash:
        return _compact_member_words(cash.group('company')), 'Money Market Deposit Account'
    company = re.fullmatch(r'(?:NoncontrolledAffiliate|ControlledAffiliate)(?P<company>.+?(?:Inc|LLC|Corp))Member',
                           identifier, re.IGNORECASE)
    if company:
        return _compact_member_words(company.group('company')), 'Unclassified'
    return None


def _is_explicit_schedule_total(identifier: str) -> bool:
    """Recognize filed subtotal captions which contain no individual position."""
    if re.fullmatch(
        r'(?:Sub\s*Total\s+(?:Non-control/Non-affiliate|Affiliate|Affiliated|Control|Controlled) investments|'
        r'Total (?:non-controlled/(?:non-)?affiliated|controlled/affiliated) - (?:debt|equity) commitments'
        r'(?:\s*\|\s*Non[- ]Affiliated Issuer)?|Investments|Non-Controlled/Non-Affiliated Investments|'
        r'Non-Controlled/Affiliated Investments|Controlled Investments|Affiliated Investments|'
        r'Investment in non-controlled, Affiliated Investment|'
        r'Non Controlled Affiliated(?: and Controlled)? Investments \[Member\]|'
        r'(?:CRFHJointVenture)?(?:Shortterm(?:Unrestricted|Restricted)|Debt|Warrant)Investments'
        r'(?:LifeScience|Healthcare|Technology|Sustainability)?Member|'
        r'Investments in Securities(?: and Cash Equivalents)?|Total Investments in Securities|Total Preferred Stock|'
        r'Total Investments\s*[-–—]\s*\d+(?:\.\d+)?%+)',
        identifier, re.IGNORECASE,
    ):
        return True
    path = _RELATIONSHIP_PERCENT_PATH_RE.fullmatch(identifier)
    if path:
        parts = re.split(r'\s*[-–—]\s+', path.group('body'))
        if len(parts) >= 2 and parts[-1].casefold() == f'total {parts[-2].casefold()}':
            return True
    group = re.fullmatch(
        r'(?:Senior Secured Notes|Collateralized Loan Obligation - Equity Investments|'
        r'Equity and Other Investments|Common Stock|Preferred Stock|Cash Equivalents|Warrants)'
        r'(?:\s+-\s+(?:United States|Canada))?(?:\s+-\s+(?P<industry>[^-]+))?',
        identifier, re.IGNORECASE,
    )
    if not group:
        return False
    industry = (group.group('industry') or '').removeprefix('Total ')
    return not industry or industry in ('IT Consulting', 'IT Software') or _industry_key(industry) in _sector_vocabulary()


def _parse_additional_identifier(identifier: str, member_candidates: tuple[str, ...]) -> Optional[tuple[str, str]]:
    if _is_explicit_schedule_total(identifier):
        return identifier, 'Unknown'
    cash = re.match(r'^Portfolio Company Short-Term Investments\s+(?P<company>.+?)(?:,\s*\d+(?:\.\d+)?%)?$', identifier)
    if cash:
        return cash.group('company'), 'Short-Term Investments'
    affiliate_fund = re.match(r'^Non-Controlled Affiliates\s+(?P<company>.+?)\s+-\s+(?P<type>Institutional Shares)$', identifier)
    if affiliate_fund:
        return affiliate_fund.group('company'), affiliate_fund.group('type')
    affiliate = re.match(r'^Non-Controlled Affiliates\s+(?P<company>.+)$', identifier)
    if affiliate:
        return affiliate.group('company'), 'Unclassified'
    relationship = _RELATIONSHIP_LED_RE.match(identifier)
    if relationship and not re.search(r'\s*[-–—]\s+', relationship.group('body')):
        return relationship.group('body'), 'Unclassified'
    # KBDC and OXSQ explicitly delimit each schedule level.
    dash_path = re.match(
        r'^(?:Debt Investments|Equity Investments|Senior Secured Notes(?:\s+-\s+(?:United States|Canada))?|'
        r'Collateralized Loan Obligation\s+-\s+Equity Investments(?:\s+-\s+(?:United States|Canada))?|'
        r'Common Stock(?:\s+-\s+Simple Agreements for Future Equity \("SAFE"\))?|Preferred Stock|Warrants)'
        r'\s*-\s+(?P<industry>.+?)\s*-\s*(?P<company>(?:\([^)]*\)|[^()])+?)(?:\s*-\s+|\s+-\s*)'
        r'(?P<type>.+?)(?=\s+-\s*(?:Interest Rate|Maturity Date|Acquisition Date)|$)',
        identifier, re.IGNORECASE,
    )
    if dash_path and (_position_type(dash_path.group('type'))
                      or re.match(r'^(?:Preferred|Class [A-Z] (?:Common|Preferred)|CLO (?:subordinated|income)|'
                                  r'Series [A-Z] .*Preferred Stock|SAFE Investment)\b', dash_path.group('type'), re.IGNORECASE)):
        return dash_path.group('company'), dash_path.group('type')
    cash = re.fullmatch(r'^Cash Equivalents\s+-\s+(?P<company>.+?)(?:\s+-\s+(?P<type>Class [A-Z] Shares))?',
                        identifier, re.IGNORECASE)
    if cash:
        return cash.group('company'), cash.group('type') or 'Cash Equivalents'
    # OXSQ's annual equity schedule sometimes omits the dash between its
    # industry and company, or uses the opening category as the security type.
    equity = re.fullmatch(r'(?P<type>Common Stock|Preferred Stock|Warrants)\s+-\s+(?P<body>.+)',
                          identifier, re.IGNORECASE)
    if equity:
        investment_type = equity.group('type')
        parts = re.split(r'\s+-\s+', equity.group('body'))
        if parts[0].startswith('Simple Agreements for Future Equity'):
            investment_type = 'SAFE Investment'
            parts = parts[1:]
        if len(parts) > 1 and (_position_type(parts[-1]) or re.match(
            r'^Series [A-Z] .*Preferred Stock$', parts[-1], re.IGNORECASE,
        )):
            investment_type = parts.pop()
        if len(parts) > 1 and (
            _industry_key(parts[0]) in _sector_vocabulary()
            or parts[0] in ('IT Consulting', 'IT Software', 'Artificial Intelligence')
        ):
            parts = parts[1:]
        company = ' - '.join(parts)
        company = re.sub(r'^(?:IT Consulting|IT Software)\s+', '', company)
        return company, investment_type
    convertible = re.fullmatch(r'[^-]+\s+-\s+(?P<company>.+?)\s+-\s+'
                               r'(?P<type>Unsecured convertible promissory note)', identifier, re.IGNORECASE)
    if convertible:
        return convertible.group('company'), convertible.group('type')
    # ICMB uses comma-delimited relationship, security category and industry.
    icmb = re.match(
        r'^Non-Controlled/(?:Non-)?Affiliated Investments, '
        r'(?:Senior Secured First Lien Debt Investments|Equity, Warrants and Other Investments), '
        r'(?P<body>.+?)\s*(?:\s+-\s+|\s+)(?P<type>Term Loan[^,]*|'
        r'Class [A-Z0-9-]+ Units|Preferred Units|Common Stock|Preferred Stock|'
        r'Equity Interest|Series [A-Z] Preferred|Warrants?)(?=,|\s+Initial Acquisition Date|$)',
        identifier, re.IGNORECASE,
    )
    if icmb:
        body = icmb.group('body')
        company = _industry_prefixed_company(body, member_candidates) or body.partition(', ')[2]
        if company:
            return company, icmb.group('type')
    return (
        _abbreviated_position(identifier)
        or _compact_member_position(identifier)
        or _industry_led_position(identifier, member_candidates)
        or _delimited_position(identifier, member_candidates)
    )


def _recover_relationship_issuers(investments: dict, all_facts, period: str) -> None:
    """Recover an omitted issuer from the comparative schedule in the same filing.

    SAR's August 2026 10-Q omits Innergy's name from two current members,
    although the February comparative members name it. Match the relationship,
    industry, instrument and maturity, and require a unique comparative issuer.
    """
    industries = set()
    for identifier in investments:
        path = _RELATIONSHIP_PERCENT_PATH_RE.fullmatch(identifier)
        if path:
            parts = re.split(r'\s*[-–—]\s+', path.group('body'))
            if parts[-1].casefold().startswith('total '):
                industries.add((path.group('relationship').casefold(), parts[-1][6:].casefold()))

    if not industries:
        return

    def facility_key(relationship, industry, facility):
        maturity = re.search(r'\b\d{1,2}/\d{1,2}/\d{4}\b', facility)
        if maturity:
            instrument = facility.split('(', 1)[0].strip(' -')
            return relationship.casefold(), industry.casefold(), instrument.casefold(), maturity.group()
        return None

    comparative_issuers = {}
    for fact in all_facts:
        if (fact.get('concept') != 'us-gaap:InvestmentOwnedAtFairValue'
                or not fact.get('period_instant') or fact['period_instant'] >= period):
            continue
        path = _RELATIONSHIP_PERCENT_PATH_RE.fullmatch(fact.get('dim_us-gaap_InvestmentIdentifierAxis') or '')
        if not path:
            continue
        parts = re.split(r'\s*[-–—]\s+', path.group('body'))
        if len(parts) >= 3 and not parts[-1].casefold().startswith('total '):
            key = facility_key(path.group('relationship'), parts[1], ' - '.join(parts[2:]))
            if key:
                comparative_issuers.setdefault(key, set()).add(parts[0])

    for identifier, investment in investments.items():
        path = _RELATIONSHIP_PERCENT_PATH_RE.fullmatch(identifier)
        if not path:
            continue
        parts = re.split(r'\s*[-–—]\s+', path.group('body'))
        if len(parts) < 2 or (path.group('relationship').casefold(), parts[0].casefold()) not in industries:
            continue
        if parts[-1].casefold().startswith('total '):
            continue
        key = facility_key(path.group('relationship'), parts[0], ' - '.join(parts[1:]))
        names = comparative_issuers.get(key, set())
        if len(names) == 1:
            investment['company_name'] = next(iter(names))
            investment['company_name_inferred'] = True
            if not investment.get('industry'):
                investment['industry'] = parts[0]
                investment['industry_source'] = 'identifier'


def _parse_known_identifier(
    dimension_label: str,
    member_candidates: tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """
    Parse the dimension label to extract company name and investment type.

    Handles multiple formats:
    1. ARCC format: "Company Name, First lien senior secured loan"
    2. HTGC format: "Debt Investments Software and Armis, Inc., Senior Secured, Maturity Date..."
    3. FDUS format: "Non-control/Non-affiliate Investments Company LLC Industry First Lien Debt ..."
    4. Structured format: "... Issuer Name Company LLC ... Maturity Date ..."
    5. Category rollups: "Debt Investments Software (52.80%)" - treated as Unknown type

    Args:
        dimension_label: The full dimension label, e.g.,
            "us-gaap:InvestmentIdentifierAxis: Company Name, First lien senior secured loan"

    Returns:
        Tuple of (identifier, company_name, investment_type)
    """
    # Strip the axis prefix, and only the axis prefix: SLRC ends its identifiers
    # with "Sector: Sub-sector" ("... | Auctane, Inc. | Transportation: Cargo"),
    # and cutting at any ": " returned "Cargo" as the company (GH #1372).
    identifier = dimension_label.strip()
    axis_prefix = re.match(r'\S+Axis:\s+', identifier)
    if axis_prefix:
        identifier = identifier[axis_prefix.end():].strip()
    identifier = re.sub(r'^Investment, Identifier \[Axis\]:\s*', '', identifier)

    # Check for category rollup pattern (e.g., "Debt Investments Software (52.80%)")
    # These should be excluded as they're not individual investments
    if re.search(r'\(\d+\.\d+%\)\s*$', identifier):
        return identifier, identifier, "Unknown"
    if re.fullmatch(
        r'(?:Control|Affiliate|Control and Affiliate) Investments',
        identifier,
        re.IGNORECASE,
    ):
        return identifier, identifier, "Unknown"
    if re.fullmatch(
        r'(?:Prime Rate|(?:SOFR|CORRA) \d+-Month Term Rate|Bank of England Base Rate|'
        r'Foreign Currency Forward Contracts Counterparty|Formation Transactions)',
        identifier,
        re.IGNORECASE,
    ):
        return identifier, identifier, "Unknown"
    if re.fullmatch(
        r'Non Controlled Affiliated(?: and Controlled)? Investments \[Member\]',
        identifier,
        re.IGNORECASE,
    ):
        return identifier, identifier, "Unknown"

    percent_headed = _percent_headed_fields(identifier, member_candidates)
    if percent_headed:
        return identifier, *percent_headed

    company_name = identifier
    investment_type = "Unknown"

    # Some FDUS labels leak relationship-prefix fragments into the company
    # name, e.g. "Investmnts Suited Connector LLC" or
    # "InvesAffiliate Investments Medsurant Holdings LLC".
    normalized_identifier = re.sub(
        r'^(?:InvesAffiliate Investments|Investmnts)\s+',
        '',
        identifier,
        flags=re.IGNORECASE,
    )

    # Try FDUS prose format:
    # "Non-control/Non-affiliate Investments Company Name LLC Industry First Lien Debt ..."
    # Some labels omit the trailing "Investments" and some use bare "Subordinated".
    fdus_match = None
    if not re.search(
        r'(?:Investment Type|\b(?:Type of Investment|Facility Type))\b',
        normalized_identifier,
        re.IGNORECASE,
    ):
        fdus_match = re.match(
            r'^(?P<prefix>'
            r'Non-control/Non-affiliate(?: Investments| Investmnts)?|'
            r'Affiliate(?: Investments| InvesAffiliate Investments)?|'
            r'Control(?: Investments)?'
            r')\s+'
            r'(?P<body>.+?)\s+'
            r'(?P<instrument>'
            r'First Lien Debt|Second Lien Debt|Subordinated Debt|Subordinated|'
            r'Revolving Loan|Term Loan|Unsecured Debt|Unsecured Loan|'
            r'Common Equity|Preferred Equity|Warrant|Warrants'
            r')\b',
            normalized_identifier,
            re.IGNORECASE,
        )
    if fdus_match:
        company_name = normalized_identifier
        investment_type = fdus_match.group('instrument').strip()
        body = fdus_match.group('body').strip()

        if re.match(
            r'^.*\b('
            r'LLC|L\.L\.C\.|LLP|L\.P\.|LP|Ltd|Limited|Inc|Corp|Co|'
            r'Corporation|Company|Holdings|Partners|Group|PLC'
            r')\.?(?:\s*\([^)]*\))?$',
            body,
            re.IGNORECASE,
        ):
            return identifier, body, investment_type

        # FDUS places an industry label between the company name and instrument.
        # Prefer a company-like prefix ending in a legal suffix, followed by one
        # or more title-cased industry words.
        entity_match = re.match(
            r'^(?P<company>.*\b(?:'
            r'LLC|L\.L\.C\.|LLP|L\.P\.|LP|Ltd|Limited|Inc|Corp|Co|'
            r'Corporation|Company|Holdings|Partners|Group|PLC'
            r')\.?(?:\s*\([^)]*\))?)'
            r'(?:\s+[A-Z&][A-Za-z&:/-]*)+$',
            body,
            re.IGNORECASE,
        )
        if entity_match:
            company_name = entity_match.group('company').strip()
        else:
            company_name = re.sub(
                r'\s+[A-Z][A-Za-z&:/-]*(?:\s+[A-Z][A-Za-z&:/-]*){0,3}$',
                '',
                body,
            ).strip()
            if not company_name:
                company_name = body
        return identifier, company_name, investment_type

    category_led = _category_led_fields(identifier)
    if category_led:
        return identifier, *category_led

    relationship_investment = None
    if not _STRUCTURED_FIELD_RE.search(identifier):
        relationship_investment = re.match(
            r'^(?:Affiliated|Controlled) Investments\s+(?P<company>.+),\s*(?P<type>[^,]+)$',
            identifier,
            re.IGNORECASE,
        )
    if relationship_investment:
        return (
            identifier,
            relationship_investment.group('company').strip(),
            relationship_investment.group('type').strip(),
        )

    descriptor_pipe = re.fullmatch(
        r'(?P<company>.+?)\s+\|\s+[^|]*?\b(?P<type>Debt|Equity)\s+Investment'
        r'(?:\s+\d+(?:\.\d+)*)?(?:\s*\|\s*.+)?',
        identifier,
        re.IGNORECASE,
    )
    if descriptor_pipe:
        # Title-cased because the match is case-insensitive and the label's own
        # casing varies: OBDC writes "Specialty finance equity investment", so
        # returning the captured span verbatim yielded 'equity' and 'debt' — the
        # only lowercase-initial types in the vocabulary, sitting beside
        # 'Preferred Equity' and 'Secured Debt' from every other branch. Grouping
        # by investment_type then splits the same concept across two buckets,
        # which is the thing this parsing work is meant to make reliable.
        return (
            identifier,
            descriptor_pipe.group('company').strip(),
            descriptor_pipe.group('type').strip().title(),
        )

    if ' | ' in identifier:
        for inv_type in sorted(INVESTMENT_TYPES, key=len, reverse=True):
            pipe_investment = _compiled(
                rf'(?P<company>.+?)\s+\|\s+(?P<type>{re.escape(inv_type)})'
                r'(?P<facility>\s+\([^)]*\))?'
                r'(?P<detail>\s+-\s+.+?)?(?:\s+\d+(?:\.\d+)*)?',
                re.IGNORECASE,
            ).fullmatch(identifier)
            if pipe_investment:
                investment_type = pipe_investment.group('type')
                facility = pipe_investment.group('facility')
                if facility:
                    investment_type = f'{investment_type}{facility}'
                detail = pipe_investment.group('detail')
                if detail:
                    investment_type = f'{investment_type}{detail}'
                return (
                    identifier,
                    pipe_investment.group('company').strip(),
                    investment_type,
                )

    # Prefer an explicit trailing delimiter over taxonomy-derived company spans.
    for inv_type in INVESTMENT_TYPES:
        trailing_type = _compiled(
            rf'(?P<company>.+),\s*(?P<type>{re.escape(inv_type)})'
            r'(?:\s+\d+(?:\.\d+)*)?',
            re.IGNORECASE,
        ).fullmatch(identifier)
        if trailing_type:
            company_name = trailing_type.group('company').strip()
            company_name = re.sub(
                r'\s*\|\s*(?=(?:LLC|L\.L\.C\.|LP|L\.P\.|Inc\.?|Corp\.?)\b)',
                ', ',
                company_name,
                flags=re.IGNORECASE,
            )
            return identifier, company_name, trailing_type.group('type').strip()

    if identifier.count('|') == 1 and ' | ' in identifier:
        company, separator, detail = identifier.split(' | ', 1)[0].rpartition(', ')
        if separator and _position_type(detail):
            return identifier, company, detail

    structured_result = _parse_structured_identifier(identifier, member_candidates)
    if structured_result:
        company_name, investment_type = structured_result
        return identifier, company_name, investment_type

    relationship_member = re.fullmatch(
        r'(?P<relationship>Control|Affiliate) Investments\s+(?P<company>.+)',
        identifier,
        re.IGNORECASE,
    )
    if relationship_member:
        return identifier, relationship_member.group('company').strip(), 'Unknown'

    # Try pipe-separated format (e.g., "Company | Type" or "Company, Type | Industry")
    # Some BDCs (Blue Owl) put instrument type after pipe; others (FSK) put GICS
    # industry category after pipe. We check if the pipe-right matches a known
    # instrument type — if not, it's an industry label and we parse the left side.
    if ' | ' in identifier:
        pipe_parts = [p.strip() for p in identifier.split(' | ')]
        if len(pipe_parts) >= 2:
            right_side = pipe_parts[1]
            # Strip numeric suffix for matching (e.g., "Software & Services 1" → "Software & Services")
            right_base = re.sub(r'\s*\d+\s*$', '', right_side)
            right_is_instrument = any(
                _compiled(
                    rf'{re.escape(inv_type)}(?:\s*\([^)]*\)|\s*[\d.]*)?',
                    re.IGNORECASE,
                ).fullmatch(right_base)
                for inv_type in INVESTMENT_TYPES
            )
            if right_is_instrument:
                company_name = pipe_parts[0]
                investment_type = re.sub(r'\s+\d+(?:\.\d+)*$', '', right_side)
                return identifier, company_name, investment_type
            else:
                # Right side is an industry category (FSK pattern).
                # Parse the left side for comma-separated instrument type.
                left_side = pipe_parts[0]
                for inv_type in INVESTMENT_TYPES:
                    pattern = rf',\s*{re.escape(inv_type)}(\s*[\d.]*)?$'
                    match = _compiled(pattern, re.IGNORECASE).search(left_side)
                    if match:
                        company_name = left_side[:match.start()].strip()
                        investment_type = left_side[match.start() + 1:].strip()
                        return identifier, company_name, investment_type
                # No instrument type found in left side either — bare company name
                company_name = left_side
                # Fall through to remaining parsing logic

    # Try HTGC format: "Debt Investments [Industry] and [Company], Senior Secured, ..."
    # Look for ", Senior Secured" anywhere in the string
    htgc_match = re.search(r',\s*(Senior Secured)\s*,', identifier, re.IGNORECASE)
    if htgc_match:
        investment_type = "Senior Secured"
        # Extract company name - look for " and " before "Senior Secured"
        and_match = re.search(r'\s+and\s+(.+?)(?:,\s*Senior Secured)', identifier, re.IGNORECASE)
        if and_match:
            company_name = and_match.group(1).strip()
        return identifier, company_name, investment_type

    # Check for patterns like "Total [Company]" which are rollups
    if identifier.startswith('Total ') or identifier.startswith('Investments ') or \
       identifier.startswith('Investment Fund ') or identifier.startswith('Debt Investments (') or \
       identifier.startswith('Equity Investments ('):
        return identifier, identifier, "Unknown"

    # If we reach here with no match, this is a bare company name (e.g. HTGC's "Armis, Inc.")
    # or an unrecognized format — not a rollup. Mark as "Unclassified" so it can be
    # distinguished from rollup "Unknown" entries and retained in the portfolio.
    if investment_type == "Unknown":
        investment_type = "Unclassified"

    return identifier, company_name, investment_type


def _parse_investment_identifier(
    dimension_label: str,
    member_candidates: tuple[str, ...] = (),
) -> tuple[str, str, str]:
    identifier, company_name, investment_type = _parse_known_identifier(dimension_label, member_candidates)

    # These layouts explicitly delimit an industry between the issuer and the
    # security, or lead with schedule categories that the general parser can
    # mistake for part of the issuer. Give their fields precedence.
    specific = _industry_delimited_position(identifier, member_candidates)
    if not specific and re.match(
        r'^(?:Debt Investments|Equity Investments|Senior Secured Notes|Collateralized Loan Obligation|'
        r'Common Stock|Preferred Stock|Warrants|Cash Equivalents)\s*-\s+', identifier, re.IGNORECASE,
    ):
        specific = _parse_additional_identifier(identifier, member_candidates)
    if not specific and re.match(r'^Debt Investments .+ (?:Ref|Interest Term)\b', identifier):
        specific = _industry_led_position(identifier, member_candidates)
    if not specific and company_name.startswith('Investments,') and identifier.startswith('Non-Controlled/'):
        specific = _parse_additional_identifier(identifier, member_candidates)
    if not specific and identifier.startswith('Total ') and re.search(r'\b(?:LLC|Inc\.?|Corp\.?)\s*[-–—]\s+', identifier):
        specific = _delimited_position(identifier, member_candidates)
    if specific:
        return identifier, *specific

    if investment_type in ('Unknown', 'Unclassified'):
        additional = _parse_additional_identifier(identifier, member_candidates)
        if additional:
            # A new fallback must not turn a previously retained position into
            # an unknown roll-up. Subtotals are separately recorded in excluded.
            if additional[1] == 'Unknown' and investment_type == 'Unclassified':
                return identifier, additional[0], investment_type
            return identifier, *additional
    return identifier, company_name, investment_type


# --- Industry recovered from the investment identifier ------------------------
#
# 37 of the 160 filings in the 2025Q2 DERA file tag no industry dimension at
# all, yet most of them write the industry into the Investment Identifier
# member: PennantPark labels it ("... Industry Financial Services Current
# Coupon ..."), Sixth Street and BlackRock prefix the schedule grouping ("Debt
# Investments Automotive Truck-Lite Co., LLC ..."), SLR and AB pipe-delimit it,
# Fidus and Saratoga put it between the company and the instrument. The
# company-name parser above already walks past these spans; identifier_industry
# is the one place that returns them, for both the per-filing XBRL path and the
# DERA data set path.

# The labelled fields and instrument words that end an industry span.
_INDUSTRY_STOP_WORDS = re.compile(
    r'^(?:first|second|third|1st|2nd|senior|sr|subordinated|sub|unsecured|secured|common|'
    r'preferred|pref|term|revolv\w*|delayed|draw|warrants?|mezzanine|equity|equities|'
    r'membership|class|series|units?|shares?|notes?|loans?|debt|bonds?|structured|clo|'
    r'investments?|investmnts|instrument|issuer|undrawn|unfunded|commitments?|total|net|cash|'
    r'acquisitions?|maturity|interest|reference|spread|floor|coupon|rate|due|par|pik|sofr|libor|'
    r'euribor|prime|fixed|variable|initial|original|type|security|securities|ref|yield|'
    r'exit|fee|expiration|settlement|basis|current|dated?|ordinary|subordinate|protective|advance|'
    r'junior|lien|related party|'
    r'inc|llc|corp|ltd|lp|plc|co|sas|gmbh|ag|nv|bv|aps|p\.c)\b',
    re.IGNORECASE,
)
# A stop word that is a legal form closes a company name, not an industry.
_POSITION_CLOSERS = re.compile(r'^(?:undrawn|unfunded|commitments?)\b', re.IGNORECASE)
_COMPANY_CLOSERS = re.compile(
    r'^(?:inc|llc|corp|ltd|lp|plc|co|sas|gmbh|ag|nv|bv|aps|clo|p\.c|sub|merger|'
    r'acquisitions?(?!\s+date))\b', re.IGNORECASE
)

# Text that is an instrument, a relationship category, a company or a number
# rather than an industry, whatever position it sits in.
_NOT_AN_INDUSTRY_RE = re.compile(
    r'\d|%|\$|'
    r'\b(?:loans?|debt|notes?|bonds?|equity|equities|stocks?|shares?|units?|warrants?|interests?|'
    r'lien|secured|unsecured|subordinated|senior|preferred|common|term|revolv\w*|'
    r'delayed|draw|mezzanine|clo|investments?|investmnts|securities|issuer|instrument|undrawn|'
    r'unfunded|commitments?|total|cash|money market|treasury|partnership|membership|class|series|'
    r'tranche|facility|affiliated?|controlled?|non-?\s?control\w*|portfolio company|net assets|'
    r'united states|canada|europe|dollar|currency|derivative|counterparty|forward|swap|'
    r'inc|llc|l\.l\.c|corp|corporation|co|ltd|limited|lp|l\.p|llp|plc|gmbh|s\.a|b\.v|p\.c|'
    r'(?<!multi-sector )holdings?|'
    r'holdco|bidco|topco|midco|finco|opco|acquisition|acquisitions|buyer|purchaser|parent|'
    r'intermediate|intermediateco|group|partners|aggregator|borrower|'
    r'sas|sarl|s\.a\.r\.l|ag|nv|n\.v|oy|pty|pte|spa|s\.p\.a|se|kg|bv|aps|a/s|ab|scsp|scs|sca|sicav|'
    r'super|incremental|last out|first out|second out|portfolio|assets?|liabilities|'
    r'funds?|obligations|member|sofr|libor|euribor|prime|one|two|three|ii|iii|iv|'
    r'north|south|east|west|usd|eur|gbp|cad|aud|government|protective|advance|subordinate|'
    r'receives|pays|corporate debt|company|related party|junior|middle)\b',
    re.IGNORECASE,
)

# Identifiers that are cash lines, not investments in a company.
_CASH_LINE_RE = re.compile(
    r'^(?:Cash|Money Market|Treasury|Short-Term Investments|Investments and Cash|'
    r'Restricted Cash|Cash Equivalents|Cash Collateral|Interest Rate Swap|Foreign Currency|'
    r'Forward|Derivative)\b',
    re.IGNORECASE,
)


# Cash-equivalent securities can carry a yield, a share balance or a tagged
# principal amount. The fund's name distinguishes them from loans.
_CASH_POSITION_RE = re.compile(
    r'\b(?:money market|liquidity)\b.*\b(?:funds?|portfolio|account|savings)\b|'
    r'\b(?:government|treasury)(?:\s+(?:obligations|institutional|liquid reserves|securities))*\s+(?:fund|portfolio)\b|'
    r'\bcash management fund\b|\b(?:cash equivalents?|cash collateral|cash management|money market|treasury)'
    r'(?:\s*\[Member\])?\s*$|^cash$',
    re.IGNORECASE,
)


# DERA cuts identifiers at this length; a span that runs to the end of one is
# a fragment ("Healthcare, Education and Childcare Cur"), not a label.
_TRUNCATED_LENGTH = 255

# What a schedule grouping puts in front of the industry: relationship
# categories, asset classes, instrument types, geographies and percentages.
_GROUPING_PREFIX_RE = re.compile(
    r'^(?:(?:'
    r'Investments?|Debt Investments?|Equity Investments?|Equity and Other Investments|'
    r'Other Investments|Debt Securities|Equity Securities|Warrants?|Preferred Equity|'
    r'Common Equity|Common Stocks?|First Lien Debt(?: Investments)?|Second Lien Debt|'
    r'Senior Secured(?: Loans?| Debt)?|Bank Debt/Senior Secured Loans|Senior loans|'
    r'Subordinated Debt|Unsecured Debt|\d(?:st|nd|rd) Lien/Senior Secured Debt|'
    r'First Lien/Senior Secured Debt|'
    r'Non-?\s?Control(?:led)?[/-]Non-?\s?Affiliated?(?: Investments)?|'
    r'Non-Controlled/Affiliated?(?: Investments)?|Controlled(?: Affiliated?s?)?(?: Investments)?|'
    r'Affiliated? [Ii]nvestments|Control Investments|Portfolio Company(?: Investments)?|'
    r'Portfolio Company (?:Debt Securities|Equity Investments|Warrant Investments)|'
    r'United States|Canada|Europe|Canadian Corporate Debt|US Corporate Debt|'
    r'in (?:Non-)?Controlled,? (?:Non-)?Affiliated Portfolio Companies'
    r')(?![A-Za-z])\s*|[-–—,]\s*|\d+(?:\.\d+)?%(?: of Net Assets)?\s*)+',
    re.IGNORECASE,
)

# Where a company name ends: a legal form, optionally a parenthetical alias,
# then the next capitalised word. Matched without consuming so every legal form
# in the identifier is tried.
_AFTER_LEGAL_FORM_RE = re.compile(
    r'\b(?:LLC|L\.L\.C\.|Inc\.?|Corp\.?|Corporation|Ltd\.?|Limited|L\.P\.|LP|LLP|PLC|GmbH|Co\.|'
    r'Company|S\.A\.|B\.V\.|Holdings|Group|Partners|SAS|SARL|AG|N\.V\.|NV|Oy|Pty|Pte|SpA|'
    r'S\.p\.A\.|SE|KG|BV|ApS|A/S|P\.C\.)(?:\s*\([^)]*\))?\s+(?:[-–—]\s+)?(?=[A-Z])'
)
_LABELED_INDUSTRY_RE = re.compile(
    r'\bIndustry(?: Classification)?\s*:?\s*(?P<industry>\S.*?)(?=\s*\||\s*$|'
    r'\s+(?:Security|Investment Type|Type of Investment|Facility Type|Investment Date|'
    r'Interest Rate|Reference Rate\w*|Spread above Index|Basis Point Spread|Spread|'
    r'Initial Acquisition Date|Acquisition Date|Acquisition|Original Purchase Date|'
    r'Maturity(?: Date)?|Current Coupon|Total Coupon|Coupon|Floor|Instrument|Issuer Name|'
    r'Due|PIK|SOFR|LIBOR|EURIBOR|Prime|Par|Net Assets|Rate|'
    r'(?:First|Second|1st|2nd) Lien|Senior Secured|Subordinated|Unsecured|Common (?:Stock|Equity|Units|Shares)|'
    r'Preferred (?:Stock|Equity|Units|Shares)|Term Loan|Revolv\w+|Warrants?|Delayed Draw|Mezzanine|\d)\b)',
    re.IGNORECASE,
)
_EDGE_CHARS = ' ,.;:-?|'
_SMALL_WORDS_RE = re.compile(r'(?:^(?:the|and|of|&)\s+)|(?:\s+(?:the|and|of|&))+$', re.IGNORECASE)
_NET_ASSETS_TAIL_RE = re.compile(r',?\s*%?\s*of Net Assets.*$', re.IGNORECASE)


def _industry_key(text: str) -> str:
    """Comparison key shared by the candidate vocabulary and identifier spans."""
    return ' '.join(
        token for token in _normalize_member_text(text).split()
        if token not in ('and', 'of', 'the')
    )


@lru_cache(maxsize=1)
def _sector_vocabulary() -> frozenset:
    from edgar.bdc.industry import SECTOR_ALIASES
    return frozenset(_industry_key(key) for key in SECTOR_ALIASES)


def _tidy_industry(text: str) -> str:
    """Strip the punctuation and dangling small words a span picks up at its edges."""
    text = text.strip(_EDGE_CHARS)
    for _ in range(3):
        stripped = _SMALL_WORDS_RE.sub('', text).strip(_EDGE_CHARS)
        if stripped == text:
            break
        text = stripped
    return text


def _looks_like_industry(text: str) -> bool:
    text = _tidy_industry(text)
    words = text.split()
    if not words or len(words) > 7:
        return False
    if _NOT_AN_INDUSTRY_RE.search(text):
        return False
    if text.count('(') != text.count(')') or text.count('"') % 2:
        return False
    if len(words) == 1 and len(re.sub(r'[^A-Za-z]', '', text)) < 4:
        return False
    return bool(re.search(r'[A-Za-z]{3}', text))


def _split_at_stop_word(text: str) -> tuple[str, Optional[str]]:
    """
    The words before the first stop word, and the text from that stop word on
    (None when the text runs out without one).
    """
    kept = []
    words = text.split()
    for index, word in enumerate(words):
        if _INDUSTRY_STOP_WORDS.match(word):
            return _tidy_industry(' '.join(kept)), ' '.join(words[index:])
        kept.append(word)
    return _tidy_industry(' '.join(kept)), None


def _longest_known_prefix(text: str, known: frozenset) -> Optional[str]:
    tokens = list(re.finditer(r'[A-Za-z0-9]+', text))
    for count in range(min(7, len(tokens)), 0, -1):
        span = text[:tokens[count - 1].end()]
        if _industry_key(span) in known:
            return _tidy_industry(span)
    return None


def _industry_from_label(identifier: str) -> Optional[str]:
    match = _LABELED_INDUSTRY_RE.search(identifier)
    if not match:
        return None
    industry, closer = _split_at_stop_word(match.group('industry'))
    if closer is None and len(identifier) >= _TRUNCATED_LENGTH and identifier.endswith(industry):
        return None
    return industry if _looks_like_industry(industry) else None


def _industry_from_pipes(identifier: str, known: frozenset) -> Optional[str]:
    segments = [segment.strip() for segment in identifier.split('|')]
    if len(segments) < 2:
        return None
    cleaned = [re.sub(r'\s+\d+(?:\.\d+)?\s*%?\s*$', '', segment).strip() for segment in segments]
    for segment in cleaned:
        if segment and _industry_key(segment) in known and _looks_like_industry(segment):
            return _tidy_industry(segment)
    for segment in cleaned[1:]:
        if _looks_like_industry(segment):
            return _tidy_industry(segment)
    return None


def _industry_before_company(
    identifier: str,
    company_name: Optional[str],
    strong: frozenset,
    known: frozenset,
) -> Optional[str]:
    """
    A schedule grouping that opens the identifier, ahead of the company.

    The grouping is recognised as the longest known industry spelling that
    opens the text after any category prefix. Without a category prefix a
    single-word match is only trusted when the filer's own groupings name it
    or an instrument follows it (a subtotal row like "Software First and
    Second Lien Debt"); otherwise "Service Logic Acquisition, Inc." would
    yield "Service".
    """
    prefix = _GROUPING_PREFIX_RE.match(identifier)
    remainder = identifier[prefix.end():] if prefix else identifier
    if not remainder.strip():
        return None
    span = _longest_known_prefix(remainder, known)
    if span:
        rest = remainder[len(span):].strip(_EDGE_CHARS) if remainder.startswith(span) else ''
        if not rest:
            rest = remainder[remainder.find(span) + len(span):].strip(_EDGE_CHARS)
        if not re.search(r'[A-Za-z]', rest):
            return None     # the identifier is the grouping itself, a subtotal row
        if not _looks_like_industry(span):
            return None
        if len(identifier) >= _TRUNCATED_LENGTH and identifier.endswith(span):
            return None
        trusted = (
            prefix is not None
            or len(span.split()) > 1
            or _industry_key(span) in strong
            or _INDUSTRY_STOP_WORDS.match(rest) is not None
        )
        # A taxonomy member can be the company itself ("Nordic Ferry
        # Infrastructure AS" is an ARCC member); a grouping is never the company.
        if trusted and not (company_name and issuer_key(span) == issuer_key(company_name)):
            return span
    if company_name and company_name not in (identifier, remainder):
        position = remainder.find(company_name)
        if position > 0:
            before = _tidy_industry(remainder[:position])
            if _looks_like_industry(before):
                return before
    return None


def _closed_span(tail: str, known: frozenset) -> Optional[str]:
    """
    The industry that opens ``tail``, if something closes it.

    A span is accepted when a labelled field, an instrument word, a dash, a
    pipe or a parenthesis follows it, or when it is a known industry spelling.
    A run of capitalised words that simply reaches the end of the identifier
    is more often a company name than an industry, and a span closed by a
    legal form ("Any Hour LLC") is one.
    """
    if re.match(r'^\s*Private Equity\b', tail, re.IGNORECASE):
        return None
    head = re.split(r'\s+[-–—]\s+|\s*[|(]', tail, maxsplit=1)
    span, closer = _split_at_stop_word(head[0])
    if closer and _COMPANY_CLOSERS.match(closer):
        return None
    if not span:
        return None
    known_prefix = _longest_known_prefix(span, known)
    if known_prefix and _looks_like_industry(known_prefix):
        return known_prefix
    if not _looks_like_industry(span):
        return None
    if closer or len(head) > 1:
        return span
    return None


def _industry_after_company(identifier: str, company_name: Optional[str], known: frozenset) -> Optional[str]:
    if company_name and company_name != identifier:
        position = identifier.find(company_name)
        if position >= 0:
            tail = identifier[position + len(company_name):]
            tail = re.sub(r'^\s*\([^)]*\)', '', tail).strip(' ,;:')
            tail = re.sub(r'^[-–—]\s*', '', tail)
            candidate = _closed_span(tail, known)
            if candidate:
                return candidate
    prefix = _GROUPING_PREFIX_RE.match(identifier)
    remainder = identifier[prefix.end():] if prefix else identifier
    for match in _AFTER_LEGAL_FORM_RE.finditer(remainder):
        candidate = _closed_span(remainder[match.end():], known)
        if candidate:
            return candidate
    return None


def grouping_industries(identifiers) -> tuple[str, ...]:
    """
    The industries a filer uses as schedule groupings, read from its identifiers.

    A grouping row is an identifier that is nothing but a category prefix, an
    industry and, at most, instrument words: "Debt Investments Automotive",
    "Non-Controlled/Non-Affiliated Investments, Entertainment, First Lien -
    Secured Debt", "Software First and Second Lien Debt". These are the
    strongest evidence for what the same filer wrote in front of its
    companies, so :func:`identifier_industry` takes them as ``candidates``.
    """
    found: dict[str, str] = {}
    for identifier in identifiers:
        if not isinstance(identifier, str) or _CASH_LINE_RE.match(identifier):
            continue
        prefix = _GROUPING_PREFIX_RE.match(identifier)
        remainder = identifier[prefix.end():] if prefix else identifier
        remainder = _NET_ASSETS_TAIL_RE.sub('', remainder)
        if '|' in remainder or not remainder.strip():
            continue
        span, closer = _split_at_stop_word(remainder)
        if not span or (closer and (_COMPANY_CLOSERS.match(closer) or _POSITION_CLOSERS.match(closer))):
            continue
        rest = remainder[remainder.find(span) + len(span):]
        leftover = [
            word for word in re.findall(r'[A-Za-z]+', rest)
            if not _INDUSTRY_STOP_WORDS.match(word) and word.lower() not in ('and', 'of', 'the')
        ]
        if leftover or not _looks_like_industry(span):
            continue
        vocabulary = _sector_vocabulary()
        if prefix is None and _industry_key(span) not in vocabulary:
            continue    # "Vitesse Systems, Secured Debt 1" is a position, not a grouping
        if _industry_key(span) not in vocabulary:
            # "Business Services Carestream Health" is a company subtotal under
            # its industry; keep the industry the vocabulary recognises, and a
            # spelling outside it only when it is short enough to be a label.
            known_prefix = _longest_known_prefix(span, vocabulary)
            if known_prefix:
                span = known_prefix
            elif closer is None and len(span.split()) > 4:
                continue
        found.setdefault(_industry_key(span), span)
    return tuple(found.values())


def identifier_industry(
    identifier: str,
    company_name: Optional[str] = None,
    candidates: tuple[str, ...] = (),
) -> Optional[str]:
    """
    The industry a filer wrote into an Investment Identifier member, or None.

    Four placements are recognised, in this order:

    1. A labelled field: ``"... Issuer Name JF Holdings Corp. Maturity 07/31/2026
       Industry Distribution Current Coupon 11.30% ..."`` -> ``"Distribution"``.
    2. A pipe-delimited segment: ``"AAH Topco., LLC | Diversified Consumer
       Services | S+525 | ..."`` -> ``"Diversified Consumer Services"``.
    3. A schedule grouping in front of the company: ``"Debt Investments
       Automotive Truck-Lite Co., LLC Investment First-lien loan ..."`` ->
       ``"Automotive"``. The grouping is recognised from ``candidates`` (the
       filer's own grouping rows, see :func:`grouping_industries`, or its
       taxonomy members) and the sector vocabulary, or from ``company_name``
       when the caller has parsed it. A bare grouping row such as ``"Debt
       Investments Automotive"`` is a subtotal, not an investment, and yields
       None.
    4. Between the company and the instrument: ``"... Donovan Food Brokerage,
       LLC Business Services First Lien Debt ..."`` -> ``"Business Services"``.

    Cash lines yield None.

    Args:
        identifier: The member text, with or without the axis prefix.
        company_name: The company as parsed from the same identifier, if known.
        candidates: Industry spellings this filer is known to use; compared with
            punctuation, case, plurals and "and" ignored.

    Returns:
        The industry as filed, never an empty string, or None.
    """
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    if ': ' in identifier and identifier.split(': ', 1)[0].endswith('Axis'):
        identifier = identifier.split(': ', 1)[1].strip()
    if _CASH_LINE_RE.match(identifier):
        return None
    strong = frozenset(_industry_key(candidate) for candidate in candidates)
    known = _sector_vocabulary() | strong

    industry = _industry_from_label(identifier)
    if industry is None and '|' in identifier:
        industry = _industry_from_pipes(identifier, known)
    if industry is None:
        industry = _industry_before_company(identifier, company_name, strong, known)
    if industry is None:
        industry = _industry_after_company(identifier, company_name, known)
    return industry or None


_ISSUER_END_RE = re.compile(
    r'^(?P<name>.+?\b(?:LLC|L\.L\.C\.|Inc\.?|Corp\.?|Corporation|Ltd\.?|Limited|L\.P\.|LP|LLP|PLC|'
    r'GmbH|Co\.|Company|S\.A\.|B\.V\.|SAS|SARL|AG|N\.V\.|NV|Oy|Pty|Pte|SpA|S\.p\.A\.|SE|KG|BV|ApS|'
    r'A/S|P\.C\.|PBC)(?:\s*\([^)]*\))?)(?![A-Za-z])'
)


def issuer_from_identifier(identifier: str) -> Optional[str]:
    """
    The issuer key an identifier names, without the full company parse.

    The DERA data sets carry 70,000 identifiers a quarter and the company
    parser takes milliseconds each, so cross-filer matching reads the company
    the cheap way: drop any schedule grouping and industry in front, then take
    the text up to and including the first legal form ("Truck-Lite Co., LLC"),
    or up to the first instrument word, comma, pipe or dash when there is
    none ("Acronis International"). Returns :func:`issuer_key` of that span,
    or None when nothing company-like is left.
    """
    if not isinstance(identifier, str) or _CASH_LINE_RE.match(identifier):
        return None
    if ': ' in identifier and identifier.split(': ', 1)[0].endswith('Axis'):
        identifier = identifier.split(': ', 1)[1].strip()
    prefix = _GROUPING_PREFIX_RE.match(identifier)
    text = identifier[prefix.end():] if prefix else identifier
    text = re.sub(r'^.*?\bIssuer Name\s+', '', text, count=1, flags=re.IGNORECASE)
    leading = _longest_known_prefix(text, _sector_vocabulary())
    if leading and _looks_like_industry(leading):
        text = text[text.find(leading) + len(leading):].lstrip(' ,:-')
        if not text.strip():
            return None
    if '|' in text:
        segments = [segment.strip() for segment in text.split('|')]
        text = next((segment for segment in segments if _ISSUER_END_RE.match(segment)), segments[0])
    match = _ISSUER_END_RE.match(text)
    if match:
        return issuer_key(match.group('name'))
    head = re.split(r'\s+[-\u2013\u2014]\s+|\s*[|(]|,\s', text, maxsplit=1)[0]
    span, _ = _split_at_stop_word(head)
    if not span or _NOT_AN_INDUSTRY_RE.search(span) and not re.search(r'[A-Za-z]{3}', span):
        return None
    return issuer_key(span)


def _fill_industries(investments: dict, member_candidates: tuple[str, ...] = ()) -> None:
    """
    Give every parsed investment an industry where one can be recovered.

    ``investments`` maps identifier -> field dict, as the constructors build
    it; entries the filer tagged (``industry_source`` 'axis' or 'enumeration')
    are left alone. The rest are read from the identifier text, with the
    filer's own grouping rows and taxonomy members as the vocabulary, and
    finally from a peer: another position in the same portfolio, for the same
    company, that did get an industry.
    """
    candidates = tuple(member_candidates) + grouping_industries(investments.keys())
    for identifier, fields in investments.items():
        if fields.get('industry'):
            continue
        company = fields.get('company_name')
        anchor = company if company and company != fields.get('identifier', identifier) else None
        industry = identifier_industry(fields.get('identifier', identifier), company_name=anchor, candidates=candidates)
        if industry:
            fields['industry'] = industry
            fields['industry_source'] = 'identifier'
            if company and company.startswith(industry + ' ') and len(company) > len(industry) + 1:
                # "Automotive Truck-Lite Co., LLC": the grouping was parsed as
                # part of the company because no taxonomy member bounded it
                fields['company_name'] = company[len(industry) + 1:].lstrip(' ,:-')

    by_company: dict[str, str] = {}
    for fields in investments.values():
        key = issuer_key(fields.get('company_name'))
        if (key and fields.get('industry') and key not in by_company
                and not is_multi_member_industry(fields['industry'], fields.get('industry_source'))):
            by_company[key] = fields['industry']
    for fields in investments.values():
        if fields.get('industry'):
            continue
        key = issuer_key(fields.get('company_name'))
        if key and key in by_company:
            fields['industry'] = by_company[key]
            fields['industry_source'] = 'peer'


class ParsedInvestmentIdentifier(NamedTuple):
    """What one Investment Identifier member says about the position."""
    identifier: str
    company_name: str
    investment_type: str
    industry: Optional[str]


def parse_investment_identifier(
    dimension_label: str,
    member_candidates: tuple[str, ...] = (),
) -> ParsedInvestmentIdentifier:
    """
    Parse an identifier into company, investment type and industry.

    The company and investment type come from :func:`_parse_investment_identifier`;
    the industry from :func:`identifier_industry`, anchored on the parsed company.
    """
    identifier, company_name, investment_type = _parse_investment_identifier(
        dimension_label, member_candidates=member_candidates,
    )
    anchor = company_name if company_name != identifier else None
    industry = identifier_industry(identifier, company_name=anchor, candidates=member_candidates)
    return ParsedInvestmentIdentifier(identifier, company_name, investment_type, industry)


@dataclass(frozen=True)
class DataQuality:
    """
    Data quality metrics for a PortfolioInvestments collection.

    Provides coverage percentages for each field to help users understand
    data completeness and reliability.
    """
    total_investments: int
    fair_value_coverage: float  # Percentage with fair value
    cost_coverage: float  # Percentage with cost
    principal_coverage: float  # Percentage with principal (debt only)
    interest_rate_coverage: float  # Percentage with interest rate (debt only)
    pik_rate_coverage: float  # Percentage with PIK rate
    spread_coverage: float  # Percentage with spread
    debt_count: int  # Number of debt investments
    equity_count: int  # Number of equity investments

    def __rich__(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Metric", style="dim")
        table.add_column("Value", justify="right")

        table.add_row("Total Investments", str(self.total_investments))
        table.add_row("Debt", str(self.debt_count))
        table.add_row("Equity", str(self.equity_count))
        table.add_row("", "")
        table.add_row("Fair Value Coverage", f"{self.fair_value_coverage:.0%}")
        table.add_row("Cost Coverage", f"{self.cost_coverage:.0%}")
        table.add_row("Principal Coverage", f"{self.principal_coverage:.0%}")
        table.add_row("Interest Rate Coverage", f"{self.interest_rate_coverage:.0%}")
        table.add_row("PIK Rate Coverage", f"{self.pik_rate_coverage:.0%}")
        table.add_row("Spread Coverage", f"{self.spread_coverage:.0%}")

        return Panel(
            table,
            title="Data Quality",
            border_style="green" if self.fair_value_coverage > 0.9 else "yellow",
            width=40
        )

    def __repr__(self):
        return repr_rich(self.__rich__())


@dataclass(frozen=True)
class PortfolioInvestment:
    """
    A single investment holding from a BDC's Schedule of Investments.

    Represents an individual investment in a portfolio company, including
    debt instruments (loans) and equity positions.
    """
    identifier: str  # Full investment identifier
    company_name: str  # Parsed company name
    investment_type: str  # Type of investment (loan, equity, etc.)
    fair_value: Optional[Decimal] = None
    cost: Optional[Decimal] = None
    principal_amount: Optional[Decimal] = None
    shares: Optional[int] = None
    interest_rate: Optional[float] = None
    pik_rate: Optional[float] = None  # Paid-in-kind interest rate
    spread: Optional[float] = None
    percent_of_net_assets: Optional[float] = None
    industry: Optional[str] = None  # As filed; None when the filing gives none
    industry_source: Optional[str] = None  # 'axis', 'enumeration', 'identifier', 'peer' or None
    company_name_inferred: bool = False  # Recovered from the comparative schedule

    def __post_init__(self):
        if self.industry is not None and not str(self.industry).strip():
            object.__setattr__(self, 'industry', None)
        if self.industry is None:
            object.__setattr__(self, 'industry_source', None)
        elif self.industry_source is not None and self.industry_source not in INDUSTRY_SOURCES:
            raise ValidationError(
                f"industry_source must be one of {INDUSTRY_SOURCES} when industry is set, "
                f"got {self.industry_source!r}",
                parameter='industry_source', invalid_value=self.industry_source,
                suggestions=list(INDUSTRY_SOURCES),
            )

    @property
    def sector(self) -> Optional[str]:
        """The normalized sector for ``industry`` ('Software Sector' -> 'Software'), or None.

        None for a holding classified under several enumeration members.
        """
        if is_multi_member_industry(self.industry, self.industry_source):
            return None
        return normalize_sector(self.industry)

    @property
    def unrealized_gain_loss(self) -> Optional[Decimal]:
        """Calculate unrealized gain/loss (fair value - cost)."""
        if self.fair_value is not None and self.cost is not None:
            return self.fair_value - self.cost
        return None

    @property
    def _is_cash(self) -> bool:
        return bool(_CASH_POSITION_RE.search(self.company_name or self.identifier)
                    or _CASH_POSITION_RE.search(self.investment_type))

    @property
    def is_debt(self) -> bool:
        """Check if this is a debt investment.

        A tagged rate identifies debt in structured credit when the filer
        omits principal. A yield alone can also belong to a fund or preferred stock.
        """
        type_lower = self.investment_type.lower()
        debt_keywords = ['loan', 'debt', 'mezzanine', 'note', 'one stop',
                         'revolver', 'revolving', 'senior secured', 'lien']
        if any(kw in type_lower for kw in debt_keywords):
            return True
        if self._is_cash:
            return False
        return self.principal_amount is not None or (
            type_lower == 'structured credit' and self.interest_rate is not None
        )

    @property
    def is_equity(self) -> bool:
        """Check if this is an equity investment.

        Uses a two-tier approach: first checks the investment type label for
        equity keywords, then falls back to XBRL data signals (shares count
        without principal implies equity).
        """
        if self._is_cash:
            return False
        type_lower = self.investment_type.lower()
        equity_keywords = ['equity', 'stock', 'shares', 'warrant', 'units',
                           'membership', 'interest', 'certificate', 'lp ']
        if any(kw in type_lower for kw in equity_keywords):
            return True
        # Data-driven fallback: shares without principal or interest rate
        if self.shares is not None and self.principal_amount is None and self.interest_rate is None:
            return True
        return False

    def __rich__(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Field", style="dim")
        table.add_column("Value")

        table.add_row("Type", self.investment_type)
        if self.industry is not None:
            table.add_row("Industry", f"{self.industry} [dim]({self.industry_source})[/dim]")

        if self.fair_value is not None:
            table.add_row("Fair Value", f"${self.fair_value:,.0f}")
        if self.cost is not None:
            table.add_row("Cost", f"${self.cost:,.0f}")
        if self.unrealized_gain_loss is not None:
            gain_loss = self.unrealized_gain_loss
            style = "green" if gain_loss >= 0 else "red"
            table.add_row("Unrealized G/L", f"[{style}]${gain_loss:,.0f}[/{style}]")
        if self.principal_amount is not None:
            table.add_row("Principal", f"${self.principal_amount:,.0f}")
        if self.shares is not None:
            table.add_row("Shares", f"{self.shares:,}")
        if self.interest_rate is not None:
            table.add_row("Interest Rate", f"{self.interest_rate:.2%}")
        if self.pik_rate is not None:
            table.add_row("PIK Rate", f"{self.pik_rate:.2%}")
        if self.spread is not None:
            table.add_row("Spread", f"{self.spread:.2%}")
        if self.percent_of_net_assets is not None:
            table.add_row("% of Net Assets", f"{self.percent_of_net_assets:.2%}")

        return Panel(
            table,
            title=self.company_name,
            subtitle=self.investment_type,
            border_style="blue",
            width=80
        )

    def __repr__(self):
        return repr_rich(self.__rich__())


class ExcludedInvestment(NamedTuple):
    """An identifier row left out of a portfolio because it restates others."""
    investment: PortfolioInvestment
    reason: str


def _reported_total_fair_value(all_facts, period: Optional[str]):
    """The filer's undimensioned total investments at fair value and its unit.

    Filers tag the same total at several precisions (ARCC: decimals -6 and -5);
    the most precise one is returned. ``(None, None)`` when there is none.
    """
    best = None
    for fact in all_facts:
        if (fact.get('concept') != 'us-gaap:InvestmentOwnedAtFairValue'
                or fact.get('period_instant') != period
                or any(key.startswith('dim_') and fact.get(key) for key in fact)):
            continue
        value = fact.get('numeric_value')
        if value is None or pd.isna(value):
            continue
        decimals = fact.get('decimals')
        precision = float('inf') if str(decimals).upper() == 'INF' else _as_float(decimals, -99)
        if best is None or precision > best[0]:
            best = (precision, Decimal(str(value)), fact.get('unit_ref'))
    return (best[1], best[2]) if best else (None, None)


# Investment-type members a filer uses to net unfunded commitments out of its
# totals: fsk:UnfundedSeniorSecuredLoansFirstLienMember, ...NettingMember
_NETTING_MEMBER_RE = re.compile(r'unfunded|netting|commitment', re.IGNORECASE)


def _unfunded_commitments_fair_value(all_facts, period: Optional[str]) -> Optional[Decimal]:
    """The fair value of unfunded commitments the filer nets out of its total, or None.

    Some filers report each holding's funded fair value on the schedule and carry
    unfunded commitments only as negative totals by investment type (FSK:
    -1,338.4M of first lien, -98.9M of asset based finance), so the balance-sheet
    total is net of an amount no row carries. Only facts dimensioned by
    ``InvestmentTypeAxis`` alone count, one per member, the most precise.
    """
    best: dict = {}
    for fact in all_facts:
        if fact.get('concept') != 'us-gaap:InvestmentOwnedAtFairValue' or fact.get('period_instant') != period:
            continue
        dims = {key: fact.get(key) for key in fact if key.startswith('dim_') and fact.get(key)}
        member = dims.get('dim_us-gaap_InvestmentTypeAxis')
        if len(dims) != 1 or not member or not _NETTING_MEMBER_RE.search(str(member)):
            continue
        value = fact.get('numeric_value')
        if value is None or pd.isna(value) or value >= 0:
            continue
        precision = _as_float(fact.get('decimals'), -99)
        if member not in best or precision > best[member][0]:
            best[member] = (precision, Decimal(str(value)))
    if not best:
        return None
    return sum((value for _, value in best.values()), Decimal(0))


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


DIM_EQUITY_SECURITIES_BY_INDUSTRY = 'dim_us-gaap_EquitySecuritiesByIndustryAxis'
REPORTED_INDUSTRY_COLUMNS = ['industry', 'fair_value', 'pct_of_reported_total', 'pct_of_net_assets']


def _industry_subtotal_member(fact, period: Optional[str]) -> Optional[str]:
    """The industry member of a fact dimensioned by ``EquitySecuritiesByIndustryAxis`` alone, else None."""
    if fact.get('period_instant') != period:
        return None
    dims = [key for key in fact if key.startswith('dim_') and fact.get(key)]
    if dims != [DIM_EQUITY_SECURITIES_BY_INDUSTRY]:
        return None
    return str(fact[DIM_EQUITY_SECURITIES_BY_INDUSTRY])


def _is_usd(fact) -> bool:
    return str(fact.get('unit_ref') or '').upper() == 'USD' or str(fact.get('currency') or '').upper() == 'USD'


def _reported_industry_rows(all_facts, period: Optional[str]) -> list:
    """The filer's own fair value subtotal per industry, as ``(industry, fair_value, pct_of_net_assets)``.

    ARCC tags none of its 1,417 holdings with an industry but files 23
    ``InvestmentOwnedAtFairValue`` facts dimensioned by
    ``EquitySecuritiesByIndustryAxis`` alone that sum to its reported total.
    Only USD facts at ``period`` count, one per member (the most precise, so
    identical duplicates count once). The percentage of net assets is the
    filed ``InvestmentOwnedPercentOfNetAssets`` on that member, never derived.
    """
    values: dict = {}
    percents: dict = {}
    labels: dict = {}
    for fact in all_facts:
        concept = fact.get('concept')
        if concept not in ('us-gaap:InvestmentOwnedAtFairValue', 'us-gaap:InvestmentOwnedPercentOfNetAssets'):
            continue
        member = _industry_subtotal_member(fact, period)
        value = fact.get('numeric_value')
        if member is None or value is None or pd.isna(value):
            continue
        if concept == 'us-gaap:InvestmentOwnedPercentOfNetAssets':
            percents.setdefault(member, float(value))
            continue
        if not _is_usd(fact):
            continue
        precision = _as_float(fact.get('decimals'), -99)
        if member not in values or precision > values[member][0]:
            values[member] = (precision, float(value))
            labels[member] = fact.get('dimension_member_label') or clean_industry_label(member)
    rows = [(labels[member], value, percents.get(member, float('nan')))
            for member, (_, value) in values.items()]
    return sorted(rows, key=lambda row: row[1], reverse=True)


# "Debt Investments Healthcare Services, Other and Total Marathon Health, LLC"
_COMPANY_TOTAL_RE = re.compile(r'\bTotal\s+(.+)$')

# A footnote marker on a member name: "AAM Series 2.1 Aviation Feeder, LLC(d)"
_FOOTNOTE_MARK_RE = re.compile(r'(?:\s*\([a-z0-9]{1,2}\))+\s*$', re.IGNORECASE)
_DBA_RE = re.compile(r'\(\s*(?:dba|d/b/a|fka|f/k/a)\s+([^)]+)\)', re.IGNORECASE)
# What follows a fund's name on a narrative row: "... Opportunities LLC (BOCSO 2025)"
_TRAILING_PAREN_RE = re.compile(r'\s*\([^()]*\)\s*$')
_NAME_SUFFIX_RE = re.compile(
    r'(?:\s+(?:inc|incorporated|corp|corporation|co|company|llc|l l c|lp|l p|ltd|limited|plc|holdings?))+$')


# Identifier facts with one of these dimensions too are not the filer's holdings.
# BCSF and NMFC list their senior loan programs' portfolios on the identifier axis
# under InvestmentCompanyNonconsolidatedSubsidiaryAxis (BCSF +90% above its
# balance sheet with them, exact without); SAR lists a non-consolidated CLO's
# under LegalEntityAxis; OBDC tags "investments ranging from $24.8M to $303.9M"
# with srt:RangeAxis.
_NON_HOLDING_AXES = (
    'dim_us-gaap_InvestmentCompanyNonconsolidatedSubsidiaryAxis',
    'dim_dei_LegalEntityAxis',
    'dim_srt_RangeAxis',
)


_RELATIONSHIP_TAIL_RE = re.compile(r'\s*\|\s*(?:Non\s*-\s*)?Affiliated Issuer\s*$', re.IGNORECASE)


def _strip_footnote_marks(identifier: str) -> str:
    return _FOOTNOTE_MARK_RE.sub('', identifier)


def _company_keys(inv: PortfolioInvestment) -> set:
    """Names a row's company goes by: its own, without suffix, and any "(dba X)"."""
    name = _strip_footnote_marks(inv.company_name or '')
    keys = {_DBA_RE.sub('', match).strip() for match in _DBA_RE.findall(name)}
    keys.add(_DBA_RE.sub('', name))
    normalized = set()
    for key in keys:
        key = re.sub(r'[^a-z0-9]+', ' ', key.lower()).strip()
        key = _NAME_SUFFIX_RE.sub('', key).strip()
        if key:
            normalized.add(key)
    return normalized


def _names_only_a_company(inv: PortfolioInvestment) -> bool:
    """The row's identifier is a company name with no instrument: "New PLI Holdings, LLC (dba PLI)"."""
    if inv.investment_type in (None, '', 'Unknown'):
        return True
    if inv.investment_type == 'Unclassified':
        relationship = _RELATIONSHIP_LED_RE.match(inv.identifier)
        if relationship and relationship.group('body') == inv.company_name:
            return True
        if inv.identifier.endswith('Member') and _compact_member_position(inv.identifier) == (inv.company_name, 'Unclassified'):
            return True
        # ARCC's affiliate roll-forward puts the relationship last:
        # "Ivy Hill Asset Management, L.P. | Affiliated Issuer".
        if _RELATIONSHIP_TAIL_RE.sub('', inv.identifier) == inv.company_name:
            return True
    return _strip_footnote_marks(inv.identifier).strip() == _strip_footnote_marks(inv.company_name or '').strip()


def _company_acronyms(inv: PortfolioInvestment) -> set[str]:
    """Uppercase initials (len >= 3) for each name key, skipping numeric tokens."""
    return {
        acronym
        for key in _company_keys(inv)
        if len(acronym := ''.join(w[0].upper() for w in key.split() if w[0].isalpha())) >= 3
    }


def _declared_rounding_tolerance(decimals: Optional[int]) -> Decimal:
    """Half the declared XBRL rounding unit (e.g. decimals=-5 -> $50,000)."""
    return Decimal(10) ** (-decimals) / 2 if decimals is not None and decimals < 0 else Decimal(0)


def _rounding_tolerance(value: Decimal) -> Decimal:
    """Half the unit a value was rounded to: 24,100,000 was reported to $0.1M."""
    unit = Decimal(1000)
    while unit < Decimal(1_000_000) and value % (unit * 10) == 0:
        unit *= 10
    return unit / 2


def _type_coupon_suffixed(inv: PortfolioInvestment, member_candidates: tuple[str, ...] = ()) -> PortfolioInvestment:
    """Type a row left Unknown only because its identifier ends in a bracketed percent.

    The suffix marks a category roll-up ("Debt Investments Software (52.80%)",
    HTGC) or a position's own coupon ("... Delayed Draw Term Loan (14.00%)",
    PFX). A position states a principal amount; none of HTGC's roll-ups does,
    though they state cost (GH #1504).
    """
    if (inv.investment_type != "Unknown" or inv.principal_amount is None
            or not re.search(r'\(\d+\.\d+%\)\s*$', inv.identifier)):
        return inv
    stripped = re.sub(r'\s*\(\d+\.\d+%\)\s*$', '', inv.identifier)
    _, company_name, investment_type = _parse_investment_identifier(stripped, member_candidates)
    return replace(inv, company_name=company_name, investment_type=investment_type)


def _exclude_restated_rows(
    rows: list[PortfolioInvestment],
    reported_total: Optional[Decimal] = None,
    fv_decimals: Optional[dict[str, int]] = None,
):
    """Split identifier rows into holdings and rows that restate holdings already counted.

    ``InvestmentIdentifierAxis`` members carry no hierarchy, so a filer's
    subtotals and second-schedule copies look like holdings. Measured against
    each filer's own balance-sheet total, the rows summed high on every BDC
    checked (FSK +48%, HTGC +21%, ARCC +16%, MAIN +14%). Explicit schedule
    subtotals are excluded by their captions. Other restatements are matched
    against the amounts and identifiers of the holding rows:

    - a company total ("... and Total Marathon Health, LLC", HTGC) equal to the
      sum of the rows naming that company;
    - a parent equal to the sum of the rows whose identifier extends it
      ("Bolder Panther Group, LLC | Secured Debt" = tranches "... 1.1", "1.2",
      "1.3" on MAIN; "Ivy Hill Asset Management, L.P." = its instruments on ARCC);
    - the same identifier spelled differently with the same fair value
      ("ITA HOLDINGS GROUP, LLC" / "ITA Holdings Group, LLC", CSWC);
    - a row with no cost whose fair value equals a costed row's: the affiliate
      roll-forward restating a holding under its own member name
      ("Blue Owl Credit SLF LLC(c)", OBDC; "Production Resource Group LLC 8", FSK);
    - a row with no cost equal to the sum of the rows for the same company, by
      name without footnote marks or suffix, or by a shared "(dba X)": OBDC's
      "New PLI Holdings, LLC (dba PLI)" = its units plus "Swipe Acquisition
      Corporation (dba PLI)"'s loans;
    - consecutive rows with no cost, naming companies listed nowhere else, that
      add up to one costed row: a footnote's breakdown of a holding (OBDC's eight
      "... Custom Windows" entities, $0.1M precision, = "Windows Entities | LLC Units").

    Returns ``(kept, excluded)``.
    """
    excluded: list[ExcludedInvestment] = []
    kept = list(rows)

    def fv(inv) -> Decimal:
        return inv.fair_value or Decimal(0)

    def tolerance(n: int) -> Decimal:
        # Each row is rounded to the filer's precision, typically thousands
        return Decimal(1000) * max(n, 1)

    def drop(inv, reason):
        kept.remove(inv)
        excluded.append(ExcludedInvestment(inv, reason))

    # Narrative footnotes can tag an unconsolidated fund's portfolio total at far
    # coarser precision than the schedule (OBDC's BOCSO 2025/2026 at decimals=-7).
    # The filer's own stake in that fund is a costed row at schedule precision; without
    # one the coarse row may be the only disclosure of a holding, so it stays.
    if fv_decimals:
        costed_decs = [fv_decimals[i.identifier] for i in kept if i.cost is not None and i.identifier in fv_decimals]
        if costed_decs:
            coarse = Counter(costed_decs).most_common(1)[0][0] - 3
            stakes = {key for o in kept if o.cost is not None and fv_decimals.get(o.identifier, coarse + 1) > coarse
                      for key in _company_keys(o)}
            for inv in list(kept):
                dec = fv_decimals.get(inv.identifier)
                if (dec is not None and dec <= coarse and inv.fair_value and _names_only_a_company(inv)
                        and inv.principal_amount is None and inv.shares is None
                        and inv.interest_rate is None and inv.percent_of_net_assets is None):
                    fund = replace(inv, company_name=_TRAILING_PAREN_RE.sub('', inv.company_name or ''))
                    if stakes & (_company_keys(inv) | _company_keys(fund)):
                        drop(inv, 'narrative summary rounded far coarser than schedule')

    for inv in list(kept):
        if _is_explicit_schedule_total(inv.identifier):
            # Category captions may be the only disclosure of a holding.
            # If itemized holdings exist, report the category as excluded even
            # when it does not reconcile. SAFE investments form a separate group.
            if re.match(r'^(?:Cash Equivalents|Common Stock|Preferred Stock|Warrants|Senior Secured Notes|'
                        r'Collateralized Loan Obligation - Equity Investments)(?:$| - )', inv.identifier, re.IGNORECASE):
                prefix = inv.identifier.replace(' - Total ', ' - ')
                parts = [row for row in rows if row is not inv and row.identifier.startswith(prefix + ' ')
                         and not _is_explicit_schedule_total(row.identifier)
                         and not (prefix.startswith('Common Stock') and row.investment_type == 'SAFE Investment')]
                if not parts and (inv.fair_value or inv.cost):
                    kept[kept.index(inv)] = replace(inv, investment_type='Unclassified')
                    continue
                if parts:
                    matching_value = abs(sum(map(fv, parts)) - fv(inv)) <= tolerance(len(parts))
                    matching_cost = (inv.cost is None or abs(sum(row.cost or Decimal(0) for row in parts)
                                                             - inv.cost) <= tolerance(len(parts)))
                    if not matching_value or not matching_cost:
                        drop(inv, 'schedule subtotal does not reconcile to itemized holdings')
                        continue
            drop(inv, 'schedule subtotal')
        elif inv.cost is None and inv.principal_amount is None and inv.shares is None and inv.interest_rate is None:
            commitment = re.fullmatch(r'(?P<company>.+?)(?:,|\|)\s*(?:Total\s+)?Commitment(?:\s*[,|]\s*Funded)?', inv.identifier)
            if commitment:
                company = commitment.group('company').strip()
                if '|' not in inv.identifier or any(
                    re.fullmatch(re.escape(company) + r'\s*\|\s*Total Commitment\s*\|\s*Funded', row.identifier)
                    for row in rows
                ):
                    drop(inv, 'commitment subtotal')

    # A two-field industry/security caption is a subtotal when the schedule
    # also names issuers under that industry and security family. For example,
    # a convertible-notes total can omit the issuer and the specific note type.
    for inv in list(kept):
        caption = re.fullmatch(r'(?P<industry>[^-]+) - (?:Convertible Notes?|Unsecured convertible promissory note)',
                               inv.identifier, re.IGNORECASE)
        if not caption:
            continue
        industry = caption.group('industry')
        parts = [row for row in kept if row is not inv and row.identifier.startswith(industry + ' - ')
                 and row.identifier.count(' - ') >= 2 and row.industry
                 and _industry_key(row.industry) == _industry_key(industry)
                 and re.search(r'\bconvertible\b.*\bnotes?\b', row.investment_type, re.IGNORECASE)]
        if parts:
            matching_value = abs(sum(map(fv, parts)) - fv(inv)) <= tolerance(len(parts))
            matching_cost = inv.cost is None or abs(sum(row.cost or Decimal(0) for row in parts) - inv.cost) <= tolerance(len(parts))
            drop(inv, 'schedule subtotal' if matching_value and matching_cost
                 else 'schedule subtotal does not reconcile to itemized holdings')

    # SAR's annual schedule labels its industry subtotals without "Total":
    # the industry is the only segment after the relationship percentage.
    # Identify those captions by the industry's presence in the filed
    # company/instrument rows under the same heading. This also distinguishes
    # an issuer-only caption from an industry caption.
    paths = {}
    industries = set()
    for inv in kept:
        path = _RELATIONSHIP_PERCENT_PATH_RE.fullmatch(inv.identifier)
        if path:
            heading = path.group('heading').casefold().rstrip('%')
            parts = re.split(r'\s*[-–—]\s+', path.group('body'))
            paths[inv.identifier] = (heading, parts)
            if len(parts) >= 3 and parts[0] == inv.company_name:
                industries.add((heading, parts[1]))
    for inv in list(kept):
        if inv.identifier not in paths:
            continue
        heading, parts = paths[inv.identifier]
        industry = parts[0].removeprefix('Total ') if len(parts) == 1 else parts[0]
        if (heading, industry) not in industries or inv.principal_amount is not None or inv.shares is not None:
            continue
        if len(parts) == 1:
            drop(inv, 'industry subtotal')
        elif len(parts) == 2 and inv.fair_value is None and inv.cost is None:
            # A rate-only row under an industry caption has no issuer or
            # balance (SAR's Dental Practice Management revolver).
            drop(inv, 'issuerless schedule row')

    # A company subtotal may repeat the instrument caption of its first
    # holding, as C2 Educational Systems does in the August SAR 10-Q.
    company_positions = {}
    for inv in kept:
        if inv.identifier in paths:
            heading, parts = paths[inv.identifier]
            if len(parts) >= 3 and parts[0] == inv.company_name:
                company_positions.setdefault((heading, parts[0], parts[1]), []).append(inv)
    for inv in list(kept):
        if (inv.identifier not in paths or inv.fair_value is None or inv.cost is None
                or inv.principal_amount is not None or inv.shares is not None or inv.interest_rate is not None):
            continue
        heading, parts = paths[inv.identifier]
        if len(parts) < 3:
            continue
        positions = [row for row in company_positions.get((heading, parts[0], parts[1]), [])
                     if row is not inv and row in kept]
        if (len(positions) > 1 and all(row.cost is not None for row in positions)
                and sum(map(fv, positions)) == inv.fair_value
                and sum(row.cost for row in positions) == inv.cost):
            drop(inv, 'company subtotal with identical schedule amounts')

    # Company totals
    for inv in list(kept):
        match = _COMPANY_TOTAL_RE.search(inv.identifier)
        if not match or not inv.fair_value:
            continue
        # Only rows under the same heading: HTGC's "Debt Investments ... Total X"
        # covers X's debt rows, not X's warrants filed under another heading
        name = match.group(1).strip()
        heading = inv.identifier[:match.start()]
        parts = [o for o in kept if o is not inv and o.identifier.startswith(heading)
                 and name in o.identifier and not _COMPANY_TOTAL_RE.search(o.identifier)]
        if match.start() == 0 and inv.company_name and inv.company_name.startswith('Total '):
            # A caption can append a security type to the total of an issuer.
            # Preserve companies whose actual name starts with Total unless the
            # corresponding issuer and security rows account for the amount.
            company = issuer_key(inv.company_name.removeprefix('Total '))
            if company:
                parts = [o for o in kept if o is not inv and issuer_key(o.company_name) == company
                         and o.investment_type.casefold().startswith(inv.investment_type.casefold())] or parts
        if parts and abs(sum(map(fv, parts)) - fv(inv)) <= tolerance(len(parts)):
            drop(inv, f"company total of {len(parts)} holding(s)")

    # Run-together member identifiers (Remora) all end in the same taxonomy
    # ending, so a parent has no separator after its name. Compare the stems
    # with the shared ending removed. Only a domain suffix longer than the
    # generic "Member" ending qualifies; ordinary FooMember/FooBarMember
    # identifiers share nothing but "Member" and must not enable this branch.
    member_identifiers = [
        _strip_footnote_marks(o.identifier) for o in kept
        if _strip_footnote_marks(o.identifier).endswith('Member')
    ]
    shared_member_ending = ''
    if len(member_identifiers) > 1:
        shortest_member = min(member_identifiers, key=len)
        for length in range(1, len(shortest_member) + 1):
            suffix = shortest_member[-length:]
            if all(identifier.endswith(suffix) for identifier in member_identifiers):
                shared_member_ending = suffix
            else:
                break
    if len(shared_member_ending) <= len('Member'):
        shared_member_ending = ''

    # Parents of their own tranches or instruments, deepest first
    for inv in sorted(kept, key=lambda i: -len(i.identifier)):
        if not inv.fair_value:
            continue
        ident = _strip_footnote_marks(inv.identifier)
        parts = [o for o in kept if o is not inv and o.identifier.startswith(ident)
                 and len(o.identifier) > len(ident) and not o.identifier[len(ident)].isalnum()]
        if (not parts and shared_member_ending and ident.endswith(shared_member_ending)
                and inv.principal_amount is None and inv.shares is None
                and inv.interest_rate is None and inv.pik_rate is None and inv.spread is None
                and inv.percent_of_net_assets is None):
            parent_stem = ident[:-len(shared_member_ending)]
            if parent_stem and inv.cost is not None:
                run_together_parts = []
                for o in kept:
                    if o is inv:
                        continue
                    other = _strip_footnote_marks(o.identifier)
                    if not other.endswith(shared_member_ending):
                        continue
                    stem = other[:-len(shared_member_ending)]
                    if len(stem) > len(parent_stem) and stem.startswith(parent_stem):
                        run_together_parts.append(o)
                if (run_together_parts and all(o.cost is not None for o in run_together_parts)
                        and abs(sum(o.cost for o in run_together_parts) - inv.cost)
                        <= tolerance(len(run_together_parts))):
                    parts = run_together_parts
        if parts and abs(sum(map(fv, parts)) - fv(inv)) <= tolerance(len(parts)):
            # A row with its own cost over one row is a holding unless the row
            # repeats that cost under a longer label. ARCC's "Proofpoint, Inc. |
            # Second lien senior secured loan" (cost 52.6M) and "... loan 1"
            # (cost 51.6M) are both worth 50.5M (GH #1505); ARCC's "... loan" and
            # "... loan 1" pairs that share a cost differ only by a counter. PFX's
            # company subtotals repeat their holding's cost (GH #1583).
            if inv.cost is not None and len(parts) == 1:
                part = parts[0]
                restated = (part.cost is not None and abs(part.cost - inv.cost) <= tolerance(1)
                            and not re.fullmatch(r' \w+', part.identifier[len(ident):]))
                if not restated:
                    continue
            drop(inv, f"total of {len(parts)} row(s) that extend it")

    if shared_member_ending:
        def run_together_stem(inv) -> Optional[str]:
            identifier = _strip_footnote_marks(inv.identifier)
            if not identifier.endswith(shared_member_ending):
                return None
            return identifier[:-len(shared_member_ending)]

        def has_no_investment_balance(inv) -> bool:
            return (inv.principal_amount is None and inv.shares is None
                    and inv.interest_rate is None and inv.pik_rate is None
                    and inv.spread is None)

        namespace_rows = [o for o in kept if run_together_stem(o) is not None]
        percent_led = (len(namespace_rows) > 1
                       and 4 * sum(o.percent_of_net_assets is not None for o in namespace_rows)
                       >= 3 * len(namespace_rows))

        # Run-together parents that carry a percentage of net assets are still
        # totals: their children's percentages (or amounts, when available) sum
        # to the parent's. Remora's Healthcare Providers & Services total only
        # reconciles by percentage because two child rows are mis-scaled.
        for inv in sorted(kept, key=lambda i: -len(i.identifier)):
            stem = run_together_stem(inv)
            if (stem is None or not has_no_investment_balance(inv)
                    or inv.percent_of_net_assets is None or not percent_led):
                continue
            descendants = [
                o for o in kept if o is not inv
                and (other_stem := run_together_stem(o)) is not None
                and len(other_stem) > len(stem) and other_stem.startswith(stem)
            ]
            if not descendants:
                continue
            child_percents = [o.percent_of_net_assets for o in descendants
                              if o.percent_of_net_assets is not None]
            percent_matches = (
                bool(child_percents)
                and abs(sum(child_percents) - inv.percent_of_net_assets)
                <= 0.0001 * (len(descendants) + 1)
            )
            cost_matches = (
                inv.cost is not None and all(o.cost is not None for o in descendants)
                and abs(sum(o.cost for o in descendants) - inv.cost)
                <= tolerance(len(descendants))
            )
            value_matches = abs(sum(map(fv, descendants)) - fv(inv)) <= tolerance(len(descendants))
            zero_values = not fv(inv) and not inv.cost and all(
                not fv(o) and not o.cost for o in descendants)
            if percent_matches or zero_values or (cost_matches and value_matches and child_percents):
                drop(inv, f"total of {len(descendants)} row(s) that extend it")

        # Rows with no balance or rate fields in the run-together namespace are
        # schedule totals, not positions. Drop the ones carrying no value, the
        # duplicate total copies, the reported-total rows, and the grand total
        # that combines those copies.
        for inv in list(kept):
            if (run_together_stem(inv) is not None
                    and has_no_investment_balance(inv)
                    and not inv.fair_value and not inv.cost):
                drop(inv, 'run-together total with no invested balance')

        duplicate_groups: dict = {}
        for inv in list(kept):
            if (run_together_stem(inv) is None or not has_no_investment_balance(inv)
                    or not inv.fair_value or inv.cost is None):
                continue
            key = (inv.fair_value, inv.cost, inv.percent_of_net_assets)
            duplicate_groups.setdefault(key, []).append(inv)
        total_components = []
        for group in duplicate_groups.values():
            if len(group) > 1:
                total_components.append(group[0])
                for inv in group:
                    drop(inv, 'run-together schedule total')

        if reported_total:
            for inv in list(kept):
                if (run_together_stem(inv) is not None and has_no_investment_balance(inv)
                        and inv.fair_value == reported_total
                        and any(o is not inv and not has_no_investment_balance(o) for o in kept)):
                    drop(inv, 'run-together schedule total')

        for inv in list(kept):
            if (run_together_stem(inv) is None or not has_no_investment_balance(inv)
                    or not inv.fair_value):
                continue
            composite_total = (
                reported_total is not None and inv.fair_value > reported_total
                and any(o is not inv and o.fair_value == inv.fair_value - reported_total for o in rows)
            ) or (
                bool(total_components)
                and inv.cost is not None
                and sum(c.fair_value for c in total_components) == inv.fair_value
                and sum(c.cost for c in total_components if c.cost is not None) == inv.cost
            )
            if composite_total:
                drop(inv, 'run-together schedule grand total')

    # One identifier spelled two ways
    seen: dict = {}
    for inv in list(kept):
        if not inv.fair_value:
            continue
        key = (re.sub(r'\W+', ' ', inv.identifier).strip().lower(), inv.fair_value)
        other = seen.get(key)
        if other is None:
            seen[key] = inv
            continue
        # Keep the row that carries more of the schedule's fields
        loser = inv if _field_count(inv) <= _field_count(other) else other
        if loser is other:
            seen[key] = inv
        drop(loser, "same identifier and fair value as another row")

    # Cost-less copies from another schedule
    costed = {inv.fair_value for inv in kept if inv.cost is not None and inv.fair_value}
    for inv in list(kept):
        if inv.fair_value and inv.cost is None and inv.fair_value in costed:
            drop(inv, "no cost, fair value equal to a costed row")

    # PFX tags company totals in the affiliate roll-forward too, including a
    # few combined borrowers. Their balances and cost agree with the schedule.
    # A bare FlexFIN, LLC member repeats all the amounts of its equity interest.
    relationship_positions = [
        row for row in kept
        if _RELATIONSHIP_LED_RE.match(row.identifier) and row.investment_type not in ('Unknown', 'Unclassified')
    ]
    for inv in list(kept):
        if inv.investment_type not in ('Unknown', 'Unclassified') or inv.cost is None or not inv.fair_value:
            continue
        relationship = _RELATIONSHIP_LED_RE.match(inv.identifier)
        if relationship:
            names = {issuer_key(name) for name in relationship.group('body').split(' - ')}
            parts = [row for row in relationship_positions if issuer_key(row.company_name) in names]
            if (len(parts) > 1 and all(row.cost is not None or not fv(row) for row in parts)
                    and abs(sum(map(fv, parts)) - fv(inv)) <= tolerance(len(parts))
                    and abs(sum(row.cost or Decimal(0) for row in parts) - inv.cost) <= tolerance(len(parts))):
                drop(inv, f"combined company subtotal of {len(parts)} holdings")
                continue
            # The annual schedule labels some combined subtotals after only
            # the last issuer (Fairlong RFV Holdings LLC). Its preceding
            # holdings account for both the exact fair value and cost.
            heading = inv.identifier[:relationship.start('body')]
            preceding = []
            for row in reversed(kept[:kept.index(inv)]):
                if (not row.identifier.startswith(heading)
                        or row.investment_type in ('Unknown', 'Unclassified')
                        or (row.cost is None and fv(row))):
                    break
                preceding.append(row)
                if (len(preceding) > 1 and any(issuer_key(row.company_name) in names for row in preceding)
                        and sum(map(fv, preceding)) == fv(inv)
                        and sum(row.cost or Decimal(0) for row in preceding) == inv.cost):
                    drop(inv, f"combined company subtotal of {len(preceding)} consecutive holdings")
                    break
        elif _names_only_a_company(inv):
            if any(issuer_key(row.company_name) == issuer_key(inv.company_name)
                   and row.fair_value == inv.fair_value and row.cost == inv.cost
                   and row.principal_amount == inv.principal_amount and row.shares == inv.shares
                   for row in relationship_positions):
                drop(inv, "company total with identical schedule amounts")

    # Cost-less company totals, matched by name rather than by identifier prefix.
    # A total names a company and no instrument; without that condition a filer
    # that tags no cost loses a first lien equal to its second.
    for inv in list(kept):
        if inv.cost is not None or not inv.fair_value or inv.fair_value <= 0 or not _names_only_a_company(inv):
            continue
        keys = _company_keys(inv)
        parts = [o for o in kept if o is not inv and keys & _company_keys(o)]
        if inv.company_name and ' / ' in inv.company_name:
            # NMFC also files combined issuer totals, e.g. New Benevis Topco
            # and New Benevis Holdco. Require the exact sum of their positions.
            combined_keys = {issuer_key(name) for name in inv.company_name.split(' / ')}
            parts = [o for o in kept if o is not inv and (keys & _company_keys(o)
                     or not _names_only_a_company(o) and issuer_key(o.company_name) in combined_keys)]
        declared_tol = _declared_rounding_tolerance(fv_decimals.get(inv.identifier)) if fv_decimals else Decimal(0)
        if parts and abs(sum(map(fv, parts)) - fv(inv)) <= max(tolerance(len(parts)), declared_tol):
            drop(inv, f"no cost, total of {len(parts)} row(s) for the same company")
            continue
        bare_name = _strip_footnote_marks(inv.company_name or '').strip()
        if re.fullmatch(r'[A-Z]{3,}', bare_name):
            matches = [o for o in kept if o is not inv and o.cost is not None and bare_name in _company_acronyms(o)]
            if matches and (
                abs(sum(map(fv, matches)) - fv(inv)) <= max(tolerance(len(matches)), declared_tol)
                or sum(abs(fv(o) - fv(inv)) <= max(tolerance(1), declared_tol) for o in matches) == 1
            ):
                drop(inv, "no cost, acronym total of a costed holding")

    # Cost-less breakdowns of one costed row, listed consecutively. Only orphans:
    # a breakdown names entities the schedule lists nowhere else, and without
    # that condition unrelated rows match by coincidence (GBDC's "G & H Wire",
    # "IMPLUS Footcare" and "Reaction Biology" company rows summed to a fourth).
    targets = sorted(inv.fair_value for inv in kept if inv.cost is not None and inv.fair_value)
    key_counts: dict = {}
    for inv in kept:
        for key in _company_keys(inv):
            key_counts[key] = key_counts.get(key, 0) + 1

    def orphan(inv) -> bool:
        return all(key_counts.get(key, 0) == 1 for key in _company_keys(inv))

    run: list = []
    runs = []
    for inv in kept + [None]:
        if (inv is not None and inv.cost is None and inv.fair_value and inv.fair_value > 0
                and orphan(inv)):
            run.append(inv)
            continue
        if len(run) >= 2:
            runs.append(run)
        run = []
    for run in runs:
        for start in range(len(run)):
            if run[start] not in kept:
                continue
            total = Decimal(0)
            slack = Decimal(0)
            last = None
            for end in range(start, len(run)):
                total += run[end].fair_value
                slack += _rounding_tolerance(run[end].fair_value)
                # Take the longest run that fits: a shorter one can land on an unrelated
                # holding, even closer than the whole breakdown does to its own row.
                if end > start and any(abs(total - t) <= slack for t in targets):
                    last = end
            if last is not None:
                for part in run[start:last + 1]:
                    if part in kept:
                        drop(part, f"no cost, one of {last - start + 1} rows that add up to a costed row")

    # Some filings tag a loan fund's own schedule on the same identifier axis.
    # Distinguish the relationship-labelled direct portfolio from the second
    # schedule's issuer/acquisition fields, and require the direct rows to
    # reconcile to the reported portfolio within the rounding of the rows.
    if reported_total:
        direct = [inv for inv in kept if re.match(
            r'^(?:Inv in NCNA Prtfl Comp|Investments in .+? Portfolio Companies)\s+',
            inv.identifier, re.IGNORECASE,
        )]
        direct_identifiers = {inv.identifier for inv in direct}
        separate = [inv for inv in kept if inv.identifier not in direct_identifiers]
        issuer_fields = re.compile(r'\bIssuer Name\s+\S', re.IGNORECASE)
        if (direct and any(issuer_fields.search(inv.identifier) for inv in separate)
                and all(issuer_fields.search(inv.identifier) or inv.cost is None and _names_only_a_company(inv)
                        for inv in separate)):
            rounding = Decimal(500) * (len(direct) + 1) if all(fv(inv) % 1000 == 0 for inv in direct) else Decimal(0)
            if abs(sum(map(fv, direct)) - reported_total) <= rounding:
                for inv in separate:
                    drop(inv, 'separate schedule outside the consolidated portfolio')

    return kept, excluded


def _field_count(inv: PortfolioInvestment) -> int:
    return sum(value is not None for value in (
        inv.fair_value, inv.cost, inv.principal_amount, inv.shares, inv.interest_rate))


class PortfolioInvestments:
    """
    A collection of portfolio investments from a BDC's Schedule of Investments.

    Provides filtering, aggregation, and display capabilities for BDC holdings.

    Attributes:
        period: The date of the data (e.g., '2024-12-31')
        data_quality: Coverage metrics for data completeness
    """

    def __init__(
        self,
        investments: list[PortfolioInvestment],
        period: Optional[str] = None,
        nonaccrual_fair_value: Optional[Decimal] = None,
        reported_total_fair_value: Optional[Decimal] = None,
        excluded: Optional[list['ExcludedInvestment']] = None,
        unfunded_commitments_fair_value: Optional[Decimal] = None,
        reported_industry_rows: Optional[list] = None,
    ):
        self._investments = investments
        self._period = period
        self._nonaccrual_fair_value = nonaccrual_fair_value
        self._reported_total_fair_value = reported_total_fair_value
        self._excluded = excluded or []
        self._unfunded_commitments_fair_value = unfunded_commitments_fair_value
        self._reported_industry_rows = reported_industry_rows or []

    def __len__(self) -> int:
        return len(self._investments)

    def __getitem__(self, item) -> PortfolioInvestment:
        return self._investments[item]

    def __iter__(self):
        return iter(self._investments)

    @property
    def period(self) -> Optional[str]:
        """The period date for this data (e.g., '2024-12-31')."""
        return self._period

    @property
    def data_quality(self) -> DataQuality:
        """Data quality metrics showing coverage for each field."""
        total = len(self._investments)
        if total == 0:
            return DataQuality(
                total_investments=0,
                fair_value_coverage=0.0,
                cost_coverage=0.0,
                principal_coverage=0.0,
                interest_rate_coverage=0.0,
                pik_rate_coverage=0.0,
                spread_coverage=0.0,
                debt_count=0,
                equity_count=0,
            )

        debt_investments = [i for i in self._investments if i.is_debt]
        debt_count = len(debt_investments)
        equity_count = sum(1 for i in self._investments if i.is_equity)

        return DataQuality(
            total_investments=total,
            fair_value_coverage=sum(1 for i in self._investments if i.fair_value is not None) / total,
            cost_coverage=sum(1 for i in self._investments if i.cost is not None) / total,
            principal_coverage=(
                sum(1 for i in debt_investments if i.principal_amount is not None) / debt_count
                if debt_count > 0 else 0.0
            ),
            interest_rate_coverage=(
                sum(1 for i in debt_investments if i.interest_rate is not None) / debt_count
                if debt_count > 0 else 0.0
            ),
            pik_rate_coverage=(
                sum(1 for i in debt_investments if i.pik_rate is not None) / debt_count
                if debt_count > 0 else 0.0
            ),
            spread_coverage=(
                sum(1 for i in debt_investments if i.spread is not None) / debt_count
                if debt_count > 0 else 0.0
            ),
            debt_count=debt_count,
            equity_count=equity_count,
        )

    @property
    def total_fair_value(self) -> Decimal:
        """Total fair value of all investments."""
        return sum(
            (inv.fair_value for inv in self._investments if inv.fair_value is not None),
            Decimal(0)
        )

    @property
    def reported_total_fair_value(self) -> Optional[Decimal]:
        """The total investments at fair value the filer reports on its balance sheet.

        This is the filing's own figure (``us-gaap:InvestmentOwnedAtFairValue``
        with no dimension), the ground truth ``total_fair_value`` should agree
        with. None when the filing does not report it, or for a filtered subset.
        """
        return self._reported_total_fair_value

    @property
    def reconciliation_gap(self) -> Optional[float]:
        """How far ``total_fair_value`` is from the filer's reported total, as a fraction.

        ``0.02`` means the rows sum 2% above the balance sheet. Some filers tag
        a holding in more than one schedule under different identifiers, and not
        every restatement can be recognised, so check this before relying on a
        total or a share of the portfolio. None when there is no reported total.
        """
        reported = self._reported_total_fair_value
        if not reported:
            return None
        return float(self.total_fair_value / (reported - self._unitemized_netting()) - 1)

    @property
    def unfunded_commitments_fair_value(self) -> Optional[Decimal]:
        """The negative fair value of unfunded commitments the filer nets out of its total.

        FSK reports -1,448.1M this way for 2025: its schedule rows are funded
        positions and its 13,008.6M balance-sheet total is net of this, so
        ``reconciliation_gap`` adds back whatever no row carries. None when the
        filer tags no such total, or for a filtered subset.
        """
        return self._unfunded_commitments_fair_value

    def _unitemized_netting(self) -> Decimal:
        """The part of the netting that no row carries (OBDC itemizes its -3.4M)."""
        netting = self._unfunded_commitments_fair_value
        if netting is None:
            return Decimal(0)
        itemized = sum((inv.fair_value for inv in self._investments
                        if inv.fair_value is not None and inv.fair_value < 0), Decimal(0))
        return min(Decimal(0), netting - itemized)

    @property
    def excluded(self) -> list['ExcludedInvestment']:
        """Identifier rows left out because they restate holdings already counted.

        Each entry holds the ``investment`` and the ``reason``: a company or
        tranche total, or a second schedule's copy of a row.
        """
        return list(self._excluded)

    @property
    def total_cost(self) -> Decimal:
        """Total cost basis of all investments."""
        return sum(
            (inv.cost for inv in self._investments if inv.cost is not None),
            Decimal(0)
        )

    @property
    def total_unrealized_gain_loss(self) -> Decimal:
        """Total unrealized gain/loss across all investments."""
        return self.total_fair_value - self.total_cost

    # --- Health metrics ---

    @property
    def nonaccrual_fair_value(self) -> Optional[Decimal]:
        """Fair value of loans on non-accrual status (entity-level aggregate from XBRL).

        Returns None if the BDC does not tag this concept in its filing.
        """
        return self._nonaccrual_fair_value

    @property
    def non_accrual_rate(self) -> Optional[float]:
        """Non-accrual rate: fair value of non-accrual loans / total fair value.

        Returns None if non-accrual data is not available in the filing.
        The BDC sector average is ~0.7%. Rates above 1.5% warrant investigation;
        above 3% is a serious credit quality signal.
        """
        if self._nonaccrual_fair_value is None:
            return None
        total_fv = self.total_fair_value
        if not total_fv:
            return 0.0
        return float(self._nonaccrual_fair_value / total_fv)

    @property
    def pik_investments(self) -> list[PortfolioInvestment]:
        """Investments with Payment-In-Kind interest."""
        return [inv for inv in self._investments if inv.pik_rate]

    @property
    def pik_fair_value(self) -> Decimal:
        """Total fair value of PIK investments."""
        return sum(
            (inv.fair_value for inv in self._investments
             if inv.pik_rate and inv.fair_value is not None),
            Decimal(0)
        )

    @property
    def pik_exposure(self) -> float:
        """PIK exposure: fair value of PIK investments / total fair value.

        Returns 0.0 if no investments or no fair value data.
        """
        total_fv = self.total_fair_value
        if not total_fv:
            return 0.0
        return float(self.pik_fair_value / total_fv)

    def filter(
        self,
        investment_type: Optional[str] = None,
        company_name: Optional[str] = None,
        min_fair_value: Optional[Decimal] = None,
        industry: Optional[str] = None,
    ) -> 'PortfolioInvestments':
        """
        Filter investments by criteria.

        Args:
            investment_type: Filter by investment type (partial match, case-insensitive)
            company_name: Filter by company name (partial match, case-insensitive)
            min_fair_value: Minimum fair value threshold
            industry: Filter by industry or normalized sector (partial match,
                case-insensitive). Investments with no industry never match.

        Returns:
            New PortfolioInvestments with matching investments
        """
        investments = self._investments

        if investment_type:
            investments = [
                inv for inv in investments
                if investment_type.lower() in inv.investment_type.lower()
            ]

        if company_name:
            investments = [
                inv for inv in investments
                if company_name.lower() in inv.company_name.lower()
            ]

        if industry:
            needle = industry.lower()
            investments = [
                inv for inv in investments
                if inv.industry is not None
                and (needle in inv.industry.lower() or needle in (inv.sector or '').lower())
            ]

        if min_fair_value is not None:
            investments = [
                inv for inv in investments
                if inv.fair_value is not None and inv.fair_value >= min_fair_value
            ]

        if industry and not investments and self.industry_coverage < 1:
            missing = sum(1 for inv in self._investments if inv.industry is None)
            log.warning(
                "filter(industry=%r) matched no holdings, but %d of %d holdings have no "
                "industry, so no matches does not mean zero exposure. "
                "reported_industry_breakdown() has the filer's own fair value by industry "
                "when it reports one.",
                industry, missing, len(self._investments),
            )

        # A subset keeps neither the reported total nor the reported industry
        # breakdown: both describe the whole portfolio, not these rows.
        return PortfolioInvestments(investments, period=self._period,
                                    nonaccrual_fair_value=self._nonaccrual_fair_value)

    @property
    def industry_coverage(self) -> float:
        """Share of investments with an industry, from any source."""
        if not self._investments:
            return 0.0
        return sum(1 for inv in self._investments if inv.industry is not None) / len(self._investments)

    def by_industry(self, by: str = 'sector') -> pd.DataFrame:
        """
        Aggregate the portfolio by industry.

        Args:
            by: ``'sector'`` (default) groups by the normalized sector so
                "Software Sector" and "Software & Services" land in one row;
                ``'industry'`` keeps the labels as filed.

        Returns:
            DataFrame with columns ``sector`` (or ``industry``), ``num_investments``,
            ``total_fair_value`` and ``pct_of_portfolio``, sorted by fair value
            descending. Investments with no industry are gathered in a final
            row labelled ``None`` so the totals still add up; the frame is
            empty when the portfolio is.
        """
        if by not in ('sector', 'industry'):
            raise ValidationError(
                f"by must be 'sector' or 'industry', got {by!r}",
                parameter='by', invalid_value=by, suggestions=['sector', 'industry'],
            )
        if not self._investments:
            return pd.DataFrame(columns=[by, 'num_investments', 'total_fair_value', 'pct_of_portfolio'])
        rows = pd.DataFrame([
            {
                by: inv.sector if by == 'sector' else inv.industry,
                'fair_value': float(inv.fair_value) if inv.fair_value is not None else 0.0,
            }
            for inv in self._investments
        ])
        grouped = rows.groupby(by, dropna=False).agg(
            num_investments=('fair_value', 'size'),
            total_fair_value=('fair_value', 'sum'),
        ).reset_index()
        total = grouped['total_fair_value'].sum()
        grouped['pct_of_portfolio'] = grouped['total_fair_value'] / total if total else 0.0
        grouped[by] = grouped[by].astype(object).where(grouped[by].notna(), None)
        known = grouped[grouped[by].notna()].sort_values('total_fair_value', ascending=False)
        unknown = grouped[grouped[by].isna()]
        return pd.concat([known, unknown]).reset_index(drop=True)

    def reported_industry_breakdown(self) -> pd.DataFrame:
        """
        The filer's own fair value by industry, as reported in the filing.

        Many BDCs tag no industry on their holdings but file a subtotal per
        industry (``InvestmentOwnedAtFairValue`` dimensioned by
        ``EquitySecuritiesByIndustryAxis`` alone). Ares Capital's FY2025 10-K
        reports 23 such subtotals summing to its 29,484.8M total while none of
        its 1,417 holdings carries an industry. Use this when
        ``industry_coverage`` is low and ``by_industry()`` is mostly ``None``.

        Returns:
            DataFrame with columns:

            * ``industry``: the filer's label for the industry member
            * ``fair_value``: the filed subtotal
            * ``pct_of_reported_total``: calculated by edgartools as
              ``fair_value / reported_total_fair_value`` (NaN without a reported total)
            * ``pct_of_net_assets``: the filed ``InvestmentOwnedPercentOfNetAssets``
              as filed (0.4912 means 49.12%), NaN when the filer does not report it

            sorted by fair value descending. ``df.attrs`` holds ``sum_fair_value``,
            ``reported_total_fair_value`` and their ``difference``. Only the
            portfolio's own period counts, never an earlier one. The frame is
            empty, with the same columns, when the filing reports no such
            breakdown and for a filtered subset, which is not the whole portfolio.
        """
        rows = self._reported_industry_rows
        df = pd.DataFrame(
            [(label, value, float('nan'), pct) for label, value, pct in rows],
            columns=REPORTED_INDUSTRY_COLUMNS,
        ).astype({'fair_value': float, 'pct_of_reported_total': float, 'pct_of_net_assets': float})
        reported = float(self._reported_total_fair_value) if self._reported_total_fair_value is not None else None
        if reported:
            df['pct_of_reported_total'] = df['fair_value'] / reported
        total = float(df['fair_value'].sum()) if rows else None
        df.attrs['sum_fair_value'] = total
        df.attrs['reported_total_fair_value'] = reported
        df.attrs['difference'] = total - reported if total is not None and reported is not None else None
        return df

    def _industry_context_lines(self) -> list:
        """The coverage line, and the filer's own breakdown when it reports one."""
        known = sum(1 for inv in self._investments if inv.industry is not None)
        lines = [f'Industry known for {known} of {len(self._investments)} positions']
        if self._reported_industry_rows:
            lines.append(f'Reported industry breakdown: {len(self._reported_industry_rows)} industries '
                         f'(filed subtotals, see .reported_industry_breakdown())')
        return lines

    def _reported_industry_context_lines(self) -> list:
        breakdown = self.reported_industry_breakdown()
        if breakdown.empty:
            return []
        lines = ['', 'REPORTED INDUSTRY BREAKDOWN (filed fair value; % of reported total is calculated):']
        for row in breakdown.head(10).itertuples(index=False):
            share = f' ({row.pct_of_reported_total:.1%} calc.)' if pd.notna(row.pct_of_reported_total) else ''
            filed = f', {row.pct_of_net_assets:.2%} of net assets filed' if pd.notna(row.pct_of_net_assets) else ''
            lines.append(f'  {row.industry}: ${row.fair_value:,.0f}{share}{filed}')
        return lines

    def to_context(self, detail: str = 'standard') -> str:
        """
        AI-optimized context string for LLM consumption.

        Args:
            detail: 'minimal' (~100 tokens), 'standard' (~350 tokens),
                    'full' (~600+ tokens with top holdings)
        """
        lines: list = []
        lines.append('BDC PORTFOLIO INVESTMENTS')
        lines.append('')

        if self._period:
            lines.append(f'Period: {self._period}')
        lines.append(f'Holdings: {len(self._investments)}')
        lines.append(f'Total Fair Value: ${self.total_fair_value:,.0f}')
        if self._reported_total_fair_value is not None:
            lines.append(f'Reported Total Fair Value: ${self._reported_total_fair_value:,.0f}')
            gap = self.reconciliation_gap
            if gap is not None and abs(gap) > 0.02:
                lines.append(f'WARNING: holdings sum {gap:+.1%} from the reported total; '
                             f'some may be counted twice')
        lines.append(f'Total Cost: ${self.total_cost:,.0f}')

        gain_loss = self.total_unrealized_gain_loss
        lines.append(f'Unrealized Gain/Loss: ${gain_loss:,.0f}')

        dq = self.data_quality
        lines.append(f'Composition: {dq.debt_count} debt, {dq.equity_count} equity')
        lines.extend(self._industry_context_lines())

        # Health metrics
        if self._nonaccrual_fair_value is not None:
            rate = self.non_accrual_rate
            lines.append(f'Non-Accrual: ${self._nonaccrual_fair_value:,.0f} ({rate:.1%})')

        pik = self.pik_investments
        if pik:
            lines.append(f'PIK: {len(pik)} investments (${self.pik_fair_value:,.0f}, {self.pik_exposure:.1%})')

        if detail == 'minimal':
            return '\n'.join(lines)

        # Data quality
        lines.append('')
        lines.append('DATA QUALITY:')
        lines.append(f'  Fair Value Coverage: {dq.fair_value_coverage:.0%}')
        lines.append(f'  Cost Coverage: {dq.cost_coverage:.0%}')
        if dq.debt_count > 0:
            lines.append(f'  Principal Coverage (debt): {dq.principal_coverage:.0%}')
            lines.append(f'  Interest Rate Coverage (debt): {dq.interest_rate_coverage:.0%}')

        # Top holdings
        lines.append('')
        limit = 10 if detail == 'standard' else 20
        lines.append(f'TOP {min(limit, len(self._investments))} HOLDINGS BY FAIR VALUE:')
        for inv in self._investments[:limit]:
            fv = f'${inv.fair_value:,.0f}' if inv.fair_value is not None else 'N/A'
            lines.append(f'  {inv.company_name} ({inv.investment_type}) — {fv}')

        if detail == 'standard':
            lines.extend(self._reported_industry_context_lines())
            lines.append('')
            lines.append('AVAILABLE ACTIONS:')
            lines.append('  .filter(investment_type=, company_name=, industry=)   Filter investments')
            lines.append('  .by_industry()       Fair value by normalized sector')
            lines.append("  .reported_industry_breakdown()   Filer's own fair value by industry")
            lines.append('  .to_dataframe()      All holdings as DataFrame')
            lines.append('  .data_quality        Coverage metrics')
            lines.append('  .non_accrual_rate    Non-accrual rate at FV')
            lines.append('  .pik_exposure        PIK as % of portfolio')
            return '\n'.join(lines)

        # Full: investment type breakdown
        from collections import Counter
        type_counts = Counter(inv.investment_type for inv in self._investments)
        lines.append('')
        lines.append('INVESTMENT TYPE BREAKDOWN:')
        for t, c in type_counts.most_common(15):
            lines.append(f'  {t}: {c}')

        if self.industry_coverage:
            lines.append('')
            lines.append('SECTOR BREAKDOWN (fair value):')
            for row in self.by_industry().head(10).itertuples(index=False):
                label = row.sector if row.sector is not None else 'No industry'
                lines.append(f'  {label}: ${row.total_fair_value:,.0f} ({row.pct_of_portfolio:.1%})')
        lines.extend(self._reported_industry_context_lines())

        lines.append('')
        lines.append('AVAILABLE ACTIONS:')
        lines.append('  .filter(investment_type=, company_name=, industry=)   Filter investments')
        lines.append('  .by_industry()       Fair value by normalized sector')
        lines.append("  .reported_industry_breakdown()   Filer's own fair value by industry")
        lines.append('  .to_dataframe()      All holdings as DataFrame')
        lines.append('  .data_quality        Coverage metrics')
        lines.append('  .non_accrual_rate    Non-accrual rate at FV')
        lines.append('  .pik_exposure        PIK as % of portfolio')
        return '\n'.join(lines)

    def to_dataframe(self) -> pd.DataFrame:
        """Convert to pandas DataFrame."""
        return pd.DataFrame([
            {
                'company_name': inv.company_name,
                'investment_type': inv.investment_type,
                'fair_value': float(inv.fair_value) if inv.fair_value is not None else None,
                'cost': float(inv.cost) if inv.cost is not None else None,
                'principal_amount': float(inv.principal_amount) if inv.principal_amount is not None else None,
                'shares': inv.shares,
                'interest_rate': inv.interest_rate,
                'pik_rate': inv.pik_rate,
                'spread': inv.spread,
                'percent_of_net_assets': inv.percent_of_net_assets,
                'industry': inv.industry,
                'sector': inv.sector,
                'industry_source': inv.industry_source,
                'company_name_inferred': inv.company_name_inferred,
            }
            for inv in self._investments
        ])

    def __rich__(self):
        table = Table(
            title="Portfolio Investments",
            box=box.SIMPLE,
            show_header=True,
            header_style="bold",
            row_styles=["", "dim"],
        )
        table.add_column("#", justify="right", style="dim")
        table.add_column("Company", style="bold", max_width=80, overflow="fold")
        table.add_column("Type", max_width=30)
        table.add_column("Fair Value", justify="right")
        table.add_column("Cost", justify="right")
        table.add_column("Rate", justify="right")

        # Show first 30 investments
        for idx, inv in enumerate(self._investments[:30]):
            fair_value = f"${inv.fair_value:,.0f}" if inv.fair_value else ""
            cost = f"${inv.cost:,.0f}" if inv.cost else ""
            rate = f"{inv.interest_rate:.2%}" if inv.interest_rate else ""

            table.add_row(
                str(idx),
                inv.company_name,
                inv.investment_type[:30],
                fair_value,
                cost,
                rate,
            )

        if len(self._investments) > 30:
            table.add_row("...", "...", "...", "...", "...", "...")

        # Summary
        summary = Table(box=box.SIMPLE, show_header=False)
        summary.add_column("Metric", style="dim")
        summary.add_column("Value", style="bold")
        summary.add_row("Total Investments", str(len(self._investments)))
        summary.add_row("Total Fair Value", f"${self.total_fair_value:,.0f}")
        summary.add_row("Total Cost", f"${self.total_cost:,.0f}")

        gain_loss = self.total_unrealized_gain_loss
        style = "green" if gain_loss >= 0 else "red"
        summary.add_row("Unrealized G/L", f"[{style}]${gain_loss:,.0f}[/{style}]")

        # Health metrics
        if self._nonaccrual_fair_value is not None:
            rate = self.non_accrual_rate
            rate_style = "green" if rate < 0.015 else ("yellow" if rate < 0.03 else "red")
            summary.add_row(
                "Non-Accrual",
                f"[{rate_style}]${self._nonaccrual_fair_value:,.0f} ({rate:.1%})[/{rate_style}]"
            )

        pik_invs = self.pik_investments
        if pik_invs:
            pik_fv = self.pik_fair_value
            pik_exp = self.pik_exposure
            summary.add_row(
                "PIK",
                f"{len(pik_invs)} investments (${pik_fv:,.0f}, {pik_exp:.1%})"
            )

        from rich.console import Group
        return Panel(
            Group(table, summary),
            title="BDC Portfolio Investments",
            border_style="blue",
            expand=False,
        )

    def __repr__(self):
        return repr_rich(self.__rich__())

    @classmethod
    def from_statement(
        cls,
        statement,
        period: Optional[str] = None,
        include_untyped: bool = False
    ) -> 'PortfolioInvestments':
        """
        Create PortfolioInvestments from an XBRL Schedule of Investments Statement.

        Reads the statement's filing through ``from_xbrl``, so both entry points
        name, type and exclude the same positions (GH #1612).

        Args:
            statement: The Statement from xbrl.statements.schedule_of_investments()
            period: Optional period (e.g., '2024-12-31'). If None, ``from_xbrl`` picks it.
            include_untyped: If False (default), excludes investments with "Unknown" type.

        Returns:
            PortfolioInvestments collection
        """
        return cls.from_xbrl(statement.xbrl, period=period, include_untyped=include_untyped)

    @classmethod
    def from_xbrl(
        cls,
        xbrl,
        period: Optional[str] = None,
        include_untyped: bool = False
    ) -> 'PortfolioInvestments':
        """
        Create PortfolioInvestments directly from XBRL facts.

        This method extracts investment data directly from XBRL facts using the
        dimension columns (dim_*), which works for BDCs that have dimensional
        investment data in facts but not in the Statement presentation hierarchy.

        Args:
            xbrl: The XBRL object from filing.xbrl()
            period: Optional period (e.g., '2024-12-31'). If None, uses the report
                date when it carries holdings, else the latest instant.
            include_untyped: If False (default), excludes investments with "Unknown" type.

        Returns:
            PortfolioInvestments collection
        """
        all_facts = xbrl.facts.get_facts()
        dim_key = 'dim_us-gaap_InvestmentIdentifierAxis'

        # Determine the period to use
        if period is None:
            # Only holding facts identify a usable schedule. OXSQ's September
            # 2026 10-Q tags its detailed holdings on June 30 but its aggregate
            # investment fair value on September 30.
            fv_facts = [
                f for f in all_facts
                if f.get('concept') in ('us-gaap:InvestmentOwnedAtFairValue', 'us-gaap:InvestmentOwnedAtCost')
                and f.get('period_type') == 'instant'
                and f.get(dim_key)
                and not any(f.get(axis) for axis in _NON_HOLDING_AXES)
            ]
            if not fv_facts:
                # Filings with aggregate-only tags still expose their total
                # and reported industry breakdown, even with no holding rows.
                fv_facts = [
                    f for f in all_facts
                    if f.get('concept') == 'us-gaap:InvestmentOwnedAtFairValue'
                    and f.get('period_type') == 'instant'
                ]
            if not fv_facts:
                return cls([], period=None)

            # Use the report date when it carries holdings, else the latest instant:
            # a roll-forward tagged on a later context must not replace the schedule.
            periods = set(f.get('period_instant') for f in fv_facts if f.get('period_instant'))
            if not periods:
                return cls([], period=None)
            report_date = getattr(xbrl, 'period_of_report', None)
            period = report_date if report_date in periods else max(periods)

        # Filter facts to the target period with investment dimension
        period_key = f'instant_{period}'

        # Collect all relevant concepts for the period
        relevant_concepts = {
            'us-gaap:InvestmentOwnedAtFairValue': 'fair_value',
            'us-gaap:InvestmentOwnedAtCost': 'cost',
            'us-gaap:InvestmentOwnedBalancePrincipalAmount': 'principal_amount',
            'us-gaap:InvestmentOwnedBalanceShares': 'shares',
            'us-gaap:InvestmentInterestRate': 'interest_rate',
            'us-gaap:InvestmentInterestRatePaidInKind': 'pik_rate',
            'us-gaap:InvestmentBasisSpreadVariableRate': 'spread',
            'us-gaap:InvestmentOwnedPercentOfNetAssets': 'percent_of_net_assets',
            'us-gaap:InvestmentIndustrySectorExtensibleEnumeration': 'industry_enumeration',
        }

        # The filer's own total, and the currency it reports in. A holding in a
        # foreign currency is tagged twice, e.g. TSLX's Hippo XPA Bidco at
        # U_USD 23,226,000 and U_SEK 214,115,000, and keeping whichever came last
        # put SEK into a USD total (edgartools-6xxb).
        reported_total, reporting_unit = _reported_total_fair_value(all_facts, period)
        unfunded = _unfunded_commitments_fair_value(all_facts, period)

        # Group facts by investment identifier
        investments = {}
        member_units: dict = {}
        fv_decimals: dict[str, int] = {}
        member_candidates = _get_investment_member_candidates(xbrl)
        for fact in all_facts:
            # Check if this is a relevant concept
            concept = fact.get('concept')
            if concept not in relevant_concepts:
                continue

            # Check for investment dimension
            inv_identifier = fact.get(dim_key)
            if not inv_identifier:
                continue

            # A joint venture's or CLO's own holdings, or a range, not this filer's position
            if any(fact.get(axis) for axis in _NON_HOLDING_AXES):
                continue

            # Check period matches
            fact_period = fact.get('period_instant')
            if fact_period != period:
                continue

            # Initialize investment if needed
            if inv_identifier not in investments:
                # Parse the identifier to get company name and type
                # Format: "us-gaap:InvestmentIdentifierAxis: Company Name, Investment Type"
                # But here we just have the member value, not the axis prefix
                full_label = f"us-gaap:InvestmentIdentifierAxis: {inv_identifier}"
                identifier, company_name, inv_type = _parse_investment_identifier(
                    full_label,
                    member_candidates=member_candidates,
                )
                investments[inv_identifier] = {
                    'identifier': identifier,
                    'company_name': company_name,
                    'investment_type': inv_type,
                }

            # The industry the filer tagged on this fact, if any
            axis_industry = fact.get(DIM_INDUSTRY_SECTOR)
            if axis_industry and not investments[inv_identifier].get('industry'):
                investments[inv_identifier]['industry'] = clean_industry_label(str(axis_industry))
                investments[inv_identifier]['industry_source'] = 'axis'

            # Map the value to the appropriate field
            field_name = relevant_concepts[concept]
            value = fact.get('numeric_value') or fact.get('value')

            if value is None or pd.isna(value):
                continue

            if field_name == 'industry_enumeration':
                if investments[inv_identifier].get('industry_source') != 'axis' and str(value).strip():
                    investments[inv_identifier]['industry'] = clean_industry_label(str(value))
                    investments[inv_identifier]['industry_source'] = 'enumeration'
                continue

            try:
                if field_name in ('fair_value', 'cost', 'principal_amount'):
                    # A value in the reporting currency is never replaced by one in
                    # another; a foreign-only value is kept when that is all there is.
                    unit = fact.get('unit_ref')
                    units = member_units.setdefault(inv_identifier, {})
                    if (reporting_unit and field_name in units
                            and units[field_name] == reporting_unit and unit != reporting_unit):
                        continue
                    units[field_name] = unit
                    investments[inv_identifier][field_name] = Decimal(str(value))
                    if field_name == 'fair_value' and fact.get('decimals') not in (None, 'INF'):
                        try:
                            fv_decimals[investments[inv_identifier]['identifier']] = int(fact['decimals'])
                        except (ValueError, TypeError):
                            pass
                elif field_name == 'shares':
                    investments[inv_identifier][field_name] = int(float(value))
                elif field_name in ('interest_rate', 'pik_rate', 'spread', 'percent_of_net_assets'):
                    investments[inv_identifier][field_name] = float(value)
            except (ValueError, TypeError, InvalidOperation):
                pass

        # Extract non-accrual data using footnote-based extraction
        nonaccrual_fv = None
        try:
            from edgar.bdc.nonaccrual import _extract_nonaccrual_from_xbrl
            nonaccrual_result = _extract_nonaccrual_from_xbrl(xbrl, period, all_facts=all_facts)
            if nonaccrual_result is not None:
                nonaccrual_fv = nonaccrual_result.nonaccrual_fair_value
        except Exception as e:
            # Fall back to the single-concept check if extraction fails
            log.warning(f"Non-accrual footnote extraction failed, falling back to aggregate concept: {e}")
            for fact in all_facts:
                if (fact.get('concept') == CONCEPT_NONACCRUAL_LOANS_FV
                        and fact.get('period_instant') == period
                        and not fact.get(dim_key)):
                    value = fact.get('numeric_value') or fact.get('value')
                    if value is not None and not pd.isna(value):
                        try:
                            nonaccrual_fv = Decimal(str(value))
                        except (ValueError, InvalidOperation):
                            pass
                        break

        _recover_relationship_issuers(investments, all_facts, period)
        _fill_industries(investments, member_candidates)

        # Create PortfolioInvestment objects
        portfolio = [
            PortfolioInvestment(**inv_data)
            for inv_data in investments.values()
        ]

        # Drop members that restate holdings already counted: company totals,
        # parents of their own tranches, and a second schedule's copy of a row.
        # Before this every BDC measured summed 2-48% above its own balance sheet.
        portfolio = [_type_coupon_suffixed(inv, member_candidates) for inv in portfolio]
        portfolio, excluded = _exclude_restated_rows(
            portfolio, reported_total=reported_total, fv_decimals=fv_decimals,
        )
        # BXSL and FSK omit the security type from many identifier labels.
        # Their tagged principal or share balance still establishes the
        # broad asset class without guessing a lien or a specific equity class.
        portfolio = [
            replace(inv, investment_type='Debt' if inv.principal_amount is not None else 'Equity')
            if (inv.investment_type == 'Unclassified' and not inv._is_cash
                and (inv.principal_amount is not None or inv.is_equity))
            else inv
            for inv in portfolio
        ]

        # Filter out Unknown types unless include_untyped is True
        if not include_untyped:
            portfolio = [inv for inv in portfolio if inv.investment_type != "Unknown"]

        # Sort by fair value (largest first)
        portfolio.sort(
            key=lambda x: x.fair_value if x.fair_value is not None else Decimal(0),
            reverse=True
        )

        return cls(portfolio, period=period, nonaccrual_fair_value=nonaccrual_fv,
                   reported_total_fair_value=reported_total, excluded=excluded,
                   unfunded_commitments_fair_value=unfunded,
                   reported_industry_rows=_reported_industry_rows(all_facts, period))
