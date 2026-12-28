"""
Which CEO (PEO) was paid what, in each year of the Pay vs Performance table.

A company that changed CEO reports one column per person. Filers tag those columns with
``ecd:IndividualAxis``, but not consistently: a column can be untagged, the people not in
office are reported as 0 or blank, and a part-year CEO can carry a part-year period.
"""
import re
from dataclasses import dataclass
from typing import List, Optional

import pandas as pd

TOTAL = 'ecd:PeoTotalCompAmt'
PAID = 'ecd:PeoActuallyPaidCompAmt'
NAME = 'ecd:PeoName'
MEMBER = 'dim_ecd_IndividualAxis'

# Every one of these is reported once per fiscal year, so their dates are the year ends
_YEARLY_CONCEPTS = ('ecd:TotalShareholderRtnAmt', 'ecd:NonPeoNeoAvgTotalCompAmt',
                    'ecd:NonPeoNeoAvgCompActuallyPaidAmt')
# SoundHound tags the steps of its pay reconciliation on the axis meant for people
_NOT_A_PERSON = re.compile(r'FairValue|EquityAward|StockAward|OptionAward|Adjustment')


@dataclass
class PeoPay:
    """One CEO's pay in one fiscal year."""
    fiscal_year_end: str
    member_id: Optional[str]
    total: Optional[float] = None
    paid: Optional[float] = None
    name: Optional[str] = None
    reported_end: Optional[str] = None  # the date on the fact, when it is not the year end

    @property
    def has_pay(self) -> bool:
        return bool(self.total) or bool(self.paid)


def surname_in_member(name: str, member: Optional[str]) -> bool:
    """Whether a reported name and an IndividualAxis member are the same person."""
    if not name or not member:
        return False
    tokens = [t for t in re.split(r'[^A-Za-z]+', name) if t]
    if not tokens:
        return False
    while len(tokens) > 1 and tokens[-1].lower() in {'jr', 'sr', 'ii', 'iii', 'iv', 'v'}:
        tokens.pop()
    surname = tokens[-1].lower()
    if len(surname) >= 2 and surname in member.lower():
        return True
    # The name can be a sentence ("... our CEO, Eduardo Menezes, who served ...")
    person = re.sub(r'Member$', '', member.split(':')[-1])
    words = re.findall(r'[A-Z][a-z]+', person)
    return bool(words) and words[-1] not in ('Peo', 'Former') and words[-1] in tokens


def _text(value) -> Optional[str]:
    if value is None or pd.isna(value):
        return None
    return ' '.join(str(value).split()) or None


def _member(row) -> Optional[str]:
    member = _text(row.get(MEMBER))
    # ecd:PeoMember says "the PEO", which is what no member at all says
    return None if member == 'ecd:PeoMember' else member


def _days(row) -> int:
    start, end = _text(row.get('period_start')), _text(row.get('period_end'))
    return (pd.Timestamp(end) - pd.Timestamp(start)).days if start and end else 0


def _year_end(date: str, year_ends: List[str]) -> str:
    """The fiscal year end a part-year date belongs to; the date itself if there is none."""
    if date in year_ends:
        return date
    later = [y for y in year_ends if y > date]
    if later and (pd.Timestamp(later[0]) - pd.Timestamp(date)).days < 366:
        return later[0]
    return date


def read_peo_pay(facts: pd.DataFrame) -> List[PeoPay]:
    """Every CEO's pay in every fiscal year, oldest first, in filing order within a year.

    People reported as 0 or blank are left out unless nobody was paid that year.
    """
    year_ends = sorted(set(facts[facts['concept'].isin(_YEARLY_CONCEPTS)]['period_end'].dropna()))
    pays: dict = {}
    longest: dict = {}
    for _, row in facts[facts['concept'].isin([TOTAL, PAID])].iterrows():
        value, end, member = row.get('numeric_value'), _text(row.get('period_end')), _member(row)
        if end is None:
            continue
        if _text(row.get('dim_ecd_AdjToCompAxis')) or (member and _NOT_A_PERSON.search(member)):
            continue
        year = _year_end(end, year_ends)
        # Two untagged part-year columns are two people, so keep their dates apart
        key = (year, member or end)
        pay = pays.setdefault(key, PeoPay(year, member, reported_end=end))
        # The same person can be reported for the year and for a part of it: keep the year
        if value is None or pd.isna(value):
            continue
        field = 'total' if row['concept'] == TOTAL else 'paid'
        if _days(row) > longest.get((key, field), -1):
            longest[(key, field)] = _days(row)
            setattr(pay, field, float(value))

    result: List[PeoPay] = []
    for year in sorted({p.fiscal_year_end for p in pays.values()}):
        people = [p for p in pays.values() if p.fiscal_year_end == year]
        tagged = [(p.total, p.paid) for p in people if p.member_id]
        # An untagged copy of a tagged column is not another person
        people = [p for p in people if p.member_id or (p.total, p.paid) not in tagged]
        # Actually-paid without a total is a past or future CEO's equity still being revalued
        result.extend([p for p in people if p.total] or [p for p in people if p.paid] or people[:1])

    _add_names(result, facts, year_ends)
    return result


def _add_names(pays: List[PeoPay], facts: pd.DataFrame, year_ends: List[str]) -> None:
    """Name each person, leaving the name empty where the filing does not settle it."""
    names = [(_text(row.get('period_end')), _member(row), _text(row.get('value')))
             for _, row in facts[facts['concept'] == NAME].iterrows()]
    names = [n for n in names if n[0] and n[2]]
    members = {p.member_id for p in pays if p.member_id} | {m for _, m, _ in names if m}

    for pay in pays:
        same_year = [p for p in pays if p.fiscal_year_end == pay.fiscal_year_end]
        in_year = [n for n in names if _year_end(n[0], year_ends) == pay.fiscal_year_end]
        if pay.member_id is None:
            # Costco 2024: both names are tagged but only the former CEO's pay is
            taken = {p.member_id for p in same_year if p.member_id}
            left = {(m, v) for d, m, v in in_year
                    if m not in taken and not any(surname_in_member(v, t) for t in taken)
                    and (len(same_year) == 1 or d == pay.reported_end)}
            if len(left) == 1:
                member, pay.name = left.pop()
                matching = [m for m in members if surname_in_member(pay.name, m)]
                pay.member_id = member or (matching[0] if len(matching) == 1 else None)
        else:
            for _, member, value in in_year + names:
                if member == pay.member_id or (member is None and surname_in_member(value, pay.member_id)):
                    pay.name = value
                    break
            else:
                # Visa misspells McInerney in the member: match the one name nobody else has
                others = [p.member_id for p in same_year if p is not pay]
                values = {v for _, m, v in in_year
                          if m is None and not any(surname_in_member(v, o) for o in others)}
                unmatched = [o for o in others if not any(surname_in_member(v, o) for _, _, v in in_year)]
                if len(values) == 1 and not unmatched:
                    pay.name = values.pop()


def select_yearly_peo(pays: List[PeoPay], latest_total: Optional[float] = None) -> List[PeoPay]:
    """One CEO per fiscal year: the one in office at year end, where the filing shows it.

    ``latest_total`` is ``ProxyStatement.peo_total_comp``, so the latest year agrees with it.
    A CEO still paid as PEO the next year was in office at year end. Without that evidence the
    first reported is taken.
    """
    years = sorted({p.fiscal_year_end for p in pays})
    chosen = []
    for i, year in enumerate(years):
        people = [p for p in pays if p.fiscal_year_end == year]
        with_total = [p for p in people if p.total] or people
        pick = with_total[0]
        if i == len(years) - 1:
            pick = next((p for p in with_total if latest_total and p.total == latest_total), pick)
        else:
            next_year = {p.member_id for p in pays if p.fiscal_year_end == years[i + 1] and p.member_id}
            stayed = [p for p in with_total if p.member_id in next_year]
            if len(stayed) == 1:
                pick = stayed[0]
        chosen.append(pick)
    return chosen
