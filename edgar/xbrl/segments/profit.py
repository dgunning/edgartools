"""Segment profit measures and the choice of the primary one (design §7).

Under ASU 2023-07 each filer reports the profit measure its chief operating decision maker
uses, and nothing in XBRL marks which one it is. Candidates are monetary, profit-like
concepts with facts on the segment axis, in the filer's presentation order. The primary
measure is picked by concept family, never presented as certain: the choice records its rule,
the candidates, and the alternatives when they span more than one family.

The family order was fitted on 39 10-Ks and checked on 30 held-out ones; the scores are in the
design document. Classification is by CONCEPT name and label only; members are never
classified by name (design §5.1).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

from edgar.xbrl.segments.discovery import REVENUE_FAMILY, _qname, segment_roles

__all__ = ["ProfitMeasure", "ProfitChoice", "profit_measures", "choose_primary", "is_profit_like",
           "is_component", "family_of"]

# --- which concepts are profit-like ---------------------------------------------------------
_NOT_AN_AMOUNT = re.compile(r"Percent|Ratio(?![a-z])|Per\w*Share|Number(?![a-z])|Count(?![a-z])|Shares|Rate$")
_BALANCE = re.compile(r"Assets|Goodwill|Capital|Expenditure|PropertyPlantAndEquipment|Payments|Receivable|"
                      r"Liabilit|Inventor|Deposits|Loans|FinancingReceivable|EquityMethodInvestments$|"
                      r"AverageAmount|AverageBalance|LongLived|Additions$", re.I)
_PROFIT = re.compile(r"OperatingIncome|OperatingProfit|NetIncome|ProfitLoss|GrossProfit|IncomeLossFrom|"
                     r"BeforeIncomeTax|PreTax|UnderwritingIncome|(?-i:EBIT)|Earnings|SegmentIncome|SegmentProfit|"
                     r"Segment\w*(?:Income|Profit)|Margin|OperatingResult|^Income|IncomeLoss|"
                     r"Adjusted\w*(?:Income|Profit)", re.I)
_EXPENSE = re.compile(r"Expense|Cost|TaxesExcluding|IncomeTaxes?Paid", re.I)
# Expense words after "Before" or "Excluding" name what the measure leaves out, not what it is:
# us-gaap:IncomeLossFromContinuingOperationsBeforeInterestExpenseInterestIncomeIncomeTaxes... is EBIT.
_LEAVES_OUT = re.compile(r"Before|Excluding|Excl(?=[A-Z])")
# Profit-like words, but never a segment's operating result (cvx:NonoperatingIncome is one
# line of Chevron's segment note, not its measure).
_NOT_PROFIT = re.compile(r"^IncomeTax|IncomeTax(?:Expense|Benefit)$|TaxBenefit$|Discontinued|RetainedEarnings|"
                         r"ComprehensiveIncome|Non-?operating", re.I)
_REVENUE_LIKE = re.compile(r"Revenue|Premium|Sales|LeaseIncome|NoninterestIncome|InterestIncome|InvestmentIncome|"
                           r"InterestAndDividend|FeesAnd|Commission|TradingGains|InterestRevenue", re.I)
# Words that keep a concept profit-like even when it also names a revenue source.
_PROFIT_DESPITE_REVENUE = re.compile(r"Profit|OperatingIncomeLoss|NetIncomeLoss|Underwriting|IncomeLossFrom|"
                                     r"BeforeIncomeTax|EBIT|Adjusted\w*Income")
_STRUCTURAL = re.compile(r"(Axis|Domain|Member|Table|LineItems|Abstract|TextBlock)$")


def is_profit_like(qname: str) -> bool:
    """Whether a concept's local name reads as a profit measure (not revenue, expense, a
    balance, a ratio or a count)."""
    local = qname.split(":", 1)[-1]
    if qname in REVENUE_FAMILY or _NOT_AN_AMOUNT.search(local):
        return False
    if _BALANCE.search(local) and not re.search(r"Income|Profit", local):
        return False
    if not _PROFIT.search(local) or _NOT_PROFIT.search(local):
        return False
    if _EXPENSE.search(_LEAVES_OUT.split(local, maxsplit=1)[0]):
        return False
    return not (_REVENUE_LIKE.search(local) and not _PROFIT_DESPITE_REVENUE.search(local))


# --- components and partial subtotals --------------------------------------------------------
# Standard concepts that are a piece of segment profit, never the measure itself.
_STANDARD_COMPONENTS = frozenset({
    "us-gaap:IncomeLossFromEquityMethodInvestments",
    "us-gaap:IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity",
    "us-gaap:NetIncomeLossAttributableToNoncontrollingInterest",
    "us-gaap:NetIncomeLossAttributableToNonredeemableNoncontrollingInterest",
    "us-gaap:NetIncomeLossAttributableToRedeemableNoncontrollingInterest",
    "us-gaap:PreferredStockDividendsIncomeStatement",
})
# A filer's own concept is a component when its name or label says it is one slice of the
# measure (other segment items, the noncontrolling share) or a subtotal taken before a
# deduction the measure makes (income before the provision for credit losses), or the
# equity-method share. Cigna tags ci:OtherSegmentItemsIncomeLossAttributableToNCI; U.S. Bancorp
# usb:IncomeBeforeProvisionAndIncomeTaxes. "Before (the) provision for income taxes" is pre-tax
# income, the measure itself, not a component.
_COMPONENT_NAME = re.compile(r"OtherSegmentItems|AttributableTo(?:Noncontrolling|NonControlling|Minority|NCI)|"
                             r"NCI$|Before(?:Provision(?!For(?:Income)?Tax)|CreditLoss)|PreProvision|"
                             r"EquityMethod|EquityIn\w*Earnings|EquityEarnings", re.I)
_COMPONENT_LABEL = re.compile(r"other segment items|attributable to (?:non-?controlling|minority)|\bNCI\b|"
                              r"before (?:the )?provision(?! for (?:income )?tax)|pre-?provision", re.I)


def is_component(qname: str, label: str = "") -> bool:
    """Whether a profit-like concept is a component or partial subtotal of the measure.

    Standard concepts are matched by exact QName; a filer's own (extension) concept by its
    name or label. Standard concepts are never matched by words, because the measure itself
    often names a noncontrolling interest (us-gaap:IncomeLossFromContinuingOperationsBefore
    IncomeTaxesExtraordinaryItemsNoncontrollingInterest is JNJ's segment measure).
    """
    if qname in _STANDARD_COMPONENTS:
        return True
    if _is_standard(qname):
        return False
    return bool(_COMPONENT_NAME.search(qname.split(":", 1)[-1]) or _COMPONENT_LABEL.search(label or ""))


def _is_standard(qname: str) -> bool:
    return qname.startswith(("us-gaap:", "srt:", "ifrs-full:", "dei:"))


# --- families --------------------------------------------------------------------------------
# (rank, name). Lower ranks win; equal ranks fall back to presentation order.
_FAMILIES: Tuple[Tuple[int, str, Callable[[str], bool]], ...] = (
    (0, "company-specific", lambda q: not _is_standard(q)),
    (0, "underwriting income", lambda q: "Underwriting" in q),
    (1, "operating income", lambda q: q.endswith(":OperatingIncomeLoss")),
    (2, "net income", lambda q: q.endswith(":NetIncomeLoss")),
    (3, "income after tax", lambda q: bool(re.search(r"ProfitLoss$|IncomeLossFromContinuingOperations$|"
                                                     r"IncomeLossFromContinuingOperationsIncluding", q))),
    (4, "pre-tax income", lambda q: "BeforeIncomeTax" in q),
    (5, "gross profit", lambda q: "GrossProfit" in q),
)
_OTHER = (4, "other income measure")
_COMPONENT = (6, "component or partial subtotal")


def family_of(qname: str, component: bool = False) -> Tuple[int, str]:
    """(rank, family name) of a profit-like concept."""
    if component:
        return _COMPONENT
    for rank, name, test in _FAMILIES:
        if test(qname):
            return rank, name
    return _OTHER


@dataclass(frozen=True)
class ProfitMeasure:
    """A profit-like concept the filing tags on the segment axis."""
    concept: str
    label: str
    family: str
    rank: int
    position: int          # presentation order across the segment roles
    component: bool = False

    def __str__(self) -> str:
        return f"{self.label} ({self.concept})"


@dataclass(frozen=True)
class ProfitChoice:
    """How the primary segment profit measure was chosen.

    `rule` states the rule; `candidates` are every profit measure in presentation order;
    `alternatives` are the candidates in other families than the pick (each company-specific
    concept counting as its own), and `ambiguous` is True when there are any, because XBRL
    does not say which measure the CODM uses.
    """
    measure: ProfitMeasure
    rule: str
    candidates: Tuple[ProfitMeasure, ...]
    alternatives: Tuple[ProfitMeasure, ...]

    @property
    def ambiguous(self) -> bool:
        return bool(self.alternatives)

    def describe(self) -> str:
        text = f"{self.measure.label} ({self.measure.concept}) chosen as the {self.measure.family} measure: {self.rule}"
        if self.alternatives:
            text += (". XBRL does not mark the measure the chief operating decision maker uses; "
                     "other measures tagged by segment: "
                     + ", ".join(f"{m.label} ({m.concept}, {m.family})" for m in self.alternatives))
        return text


RULE = ("by concept family, a company-specific or underwriting measure first, then operating income, "
        "net income, income after tax, pre-tax income and gross profit; components and partial "
        "subtotals last; ties in presentation order")


def presentation_order(xbrl, axis: str) -> List[str]:
    """Concept QNames in the order the segment roles present them.

    The segment roles are those presenting the axis whose title says "segment"; only when
    none does, every role presenting the axis. Other roles that merely use the axis (MET's
    market risk benefit roll-forward, PEP's product recall charges) are not the segment note.
    """
    out: List[str] = []
    seen = set()
    roles = segment_roles(xbrl, axis)
    titled = [t for t in roles if "segment" in (t.definition or "").lower()]
    for tree in titled or roles:
        roots = tree.root_element_ids or [tree.root_element_id]
        stack = list(reversed(roots))
        visited = set()
        while stack:
            node_id = stack.pop()
            if node_id in visited:
                continue
            visited.add(node_id)
            node = tree.all_nodes.get(node_id)
            if node is None:
                continue
            if not _STRUCTURAL.search(node_id) and node_id not in seen:
                seen.add(node_id)
                out.append(_qname(node_id))
            stack.extend(reversed(node.children))
    return out


def _monetary(facts: pd.DataFrame) -> pd.Series:
    unit = facts.unit_ref.astype(str) if "unit_ref" in facts else pd.Series("", index=facts.index)
    currency = facts["currency"].notna() if "currency" in facts else pd.Series(False, index=facts.index)
    return currency | unit.str.fullmatch(r"(?i)(iso4217[_:])?[a-z]{3}")


def profit_measures(xbrl, frame: pd.DataFrame, seg_col: str, axis: str,
                    label_of: Callable[[str], str]) -> Tuple[ProfitMeasure, ...]:
    """Every monetary, profit-like concept with numeric facts on the segment axis for the
    latest period, that a segment role presents, in the filer's presentation order.

    A concept tagged by segment only for a prior year (PEP's FY2024 product recall charge in
    its FY2025 10-K) is a one-off item, not the measure.
    """
    if seg_col not in frame:
        return ()
    on_axis = frame[frame[seg_col].notna() & frame.numeric_value.notna() & frame.period_end.notna()]
    on_axis = on_axis[_monetary(on_axis)]
    if on_axis.empty:
        return ()
    tagged = set(on_axis[on_axis.period_end == on_axis.period_end.max()].concept)
    ranked = [c for c in presentation_order(xbrl, axis) if c in tagged]
    out = []
    for pos, qname in enumerate(ranked):
        if not is_profit_like(qname):
            continue
        label = label_of(qname)
        component = is_component(qname, label)
        rank, family = family_of(qname, component)
        out.append(ProfitMeasure(concept=qname, label=label, family=family, rank=rank,
                                 position=pos, component=component))
    return tuple(out)


def choose_primary(measures: Sequence[ProfitMeasure]) -> Optional[ProfitChoice]:
    """The primary measure by family, then presentation order; None when there is none."""
    if not measures:
        return None
    pick = min(measures, key=lambda m: (m.rank, m.position))
    alternatives = _alternatives(measures, pick)
    return ProfitChoice(measure=pick, rule=RULE, candidates=tuple(measures), alternatives=alternatives)


def _alternatives(measures: Iterable[ProfitMeasure], pick: ProfitMeasure) -> Tuple[ProfitMeasure, ...]:
    """Other measures the CODM could be using: another family, or another company-specific
    concept (two filer-defined measures are two measures, not one family)."""
    return tuple(m for m in measures
                 if m.concept != pick.concept and not m.component
                 and (m.family != pick.family or m.family == "company-specific"))
