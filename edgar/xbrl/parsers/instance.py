"""
Instance parser for XBRL documents.

This module handles parsing of XBRL instance documents including facts, contexts,
units, footnotes, and entity information extraction.
"""

import math
import re
from datetime import date, datetime
from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_EVEN, Decimal, Inexact, InvalidOperation, localcontext
from decimal import Context as DecimalContext
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union
from xml.sax.saxutils import escape, quoteattr

from lxml import etree as ET

from edgar.core import log
from edgar.dates import calculate_fiscal_year_for_label, fiscal_year_end_month, normalize_period_boundary
from edgar.xbrl.core import (
    INFINITE_PRECISION,
    NAMESPACES,
    classify_duration,
    decimals_from_precision,
    duration_days,
    expanded_measure_name,
    is_amendment_document_type,
    is_annual_document_type,
    is_quarterly_document_type,
    unit_definition,
)
from edgar.xbrl.footnote_links import (
    FOOTNOTE_ROLE,
    collect_footnote_text,
    fact_footnote_links,
    inherited_lang,
    inline_footnote_text,
    is_fact_footnote_arcrole,
    normalize_footnote_text,
)
from edgar.xbrl.models import Context, Fact, XBRLProcessingError
from edgar.xmltools import is_xsi_nil, xml_parser

from .base import BaseParser

XLINK_NS = "{http://www.w3.org/1999/xlink}"
LINKBASE_NS = "{http://www.xbrl.org/2003/linkbase}"
XML_NS = "{http://www.w3.org/XML/1998/namespace}"
IX_NS = "{http://www.xbrl.org/2013/inlineXBRL}"
XBRLI_NS = "{http://www.xbrl.org/2003/instance}"
XSI_NS = "{http://www.w3.org/2001/XMLSchema-instance}"

# The structural children of an instance root -- everything that is not a fact.
#
# These are FULLY QUALIFIED and compared by equality. Two copies of this set
# used to exist, and only one of them was right: the counting pass matched the
# half-qualified '}unit' while the extracting pass matched a bare 'unit' with
# str.endswith, so any concept whose local name merely ended in one of these
# words was dropped before its contextRef was ever read (gh #1293 --
# ctso:NumberOfSharesInAunit, the sole occurrence of that fact in the filing).
# A suffix test cannot tell a structural element from an issuer's concept;
# only the expanded name can.
_STRUCTURAL_ELEMENTS = frozenset({
    f"{XBRLI_NS}context",
    f"{XBRLI_NS}unit",
    f"{LINKBASE_NS}schemaRef",
    f"{LINKBASE_NS}roleRef",
    f"{LINKBASE_NS}arcroleRef",
    f"{LINKBASE_NS}linkbaseRef",
    f"{LINKBASE_NS}footnoteLink",
})

# Axes whose member names another legal entity: a DEI fact on one of them is a
# co-registrant's, not the filer's (GH #1420, #1710).
_ENTITY_AXES = ('dei:LegalEntityAxis', 'srt:ConsolidatedEntitiesAxis')


def _parse_iso_date(value: Optional[str]) -> Optional[date]:
    """A ``YYYY-MM-DD`` string as a date, or None when it is absent or not one."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


# Axes whose member names the security a dei:TradingSymbol fact lists. Most
# covers use StatementClassOfStockAxis; ExxonMobil's uses CapitalUnitsByClassAxis
# (GH #1252).
_CLASS_OF_STOCK_AXES = ('us-gaap:StatementClassOfStockAxis', 'us-gaap:CapitalUnitsByClassAxis')


def _is_dei_fact(fact: Fact) -> bool:
    return _dei_concept(fact.element_id) is not None


def _dei_concept(element_id: str) -> Optional[str]:
    """The local name of a DEI fact's concept ('TradingSymbol'), or None for any other fact."""
    if element_id.startswith('dei:'):
        return element_id.split(':', 1)[1]
    if element_id.startswith('dei_'):
        return element_id.split('_', 1)[1]
    return None


def _is_nil(element: ET.Element) -> bool:
    """Whether an element is marked ``xsi:nil``: the rule the inline extractor shares."""
    return is_xsi_nil(element)


def _xbrli_child(element: ET.Element, local_name: str) -> Optional[ET.Element]:
    """The direct child in the XBRL instance namespace, if any."""
    tag = f"{XBRLI_NS}{local_name}"
    for child in element:
        if child.tag == tag:
            return child
    return None


def _significant_digits(text: str) -> int:
    """Significant digits in a decimal lexical form, at least one.

    Used only to size the division context. A non-decimal still returns a
    count; the division then fails and the caller keeps the slash form.
    """
    body = text.strip().lstrip('+-')
    exponent = body.lower().find('e')
    if exponent != -1:
        body = body[:exponent]
    body = body.replace('.', '', 1).lstrip('0')
    return max(len(body), 1)


def _format_decimal(value: Decimal) -> str:
    """Fixed-point form of an exact quotient, without a trailing ``.0``."""
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    if text in ('', '-'):
        return '0'
    return text


def _decimal_context(prec: int) -> DecimalContext:
    """Division context that does not inherit the caller's settings.

    ``localcontext()`` with no argument copies the caller's rounding and
    exponent limits. ``ROUND_UP`` would change the last digit of 1/3,
    ``Emax=2`` overflows 1000/1, and ``Emin=-9`` underflows 10^-100 to zero.
    """
    return DecimalContext(
        prec=prec,
        rounding=ROUND_HALF_EVEN,
        Emin=MIN_EMIN,
        Emax=MAX_EMAX,
        traps=[],
        clamp=0,
    )


# XML Schema Part 2, the decimal lexical space. ASCII digits only, so a
# non-ASCII digit such as Arabic-Indic one is rejected. ``Decimal`` accepts
# those, and it also accepts an exponent and underscores. This production
# does not.
_XSD_DECIMAL_RE = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)')

# Real filings use a few dozen digits. The exactness regressions go further
# (``2**6200`` is 1867 digits, ``10**400`` is 401) and still have to divide.
# Past this, a plain decimal such as ``0.`` and 300_000 zeros then ``1`` is
# legal xsd:decimal whose scale is the length of the text.
_MAX_FRACTION_OPERAND_CHARS = 10000


def _is_xsd_decimal(text: str) -> bool:
    """Whether ``text`` is an xsd:decimal lexical form.

    Surrounding whitespace is ignored. ``_fraction_item`` strips the operand
    before this check and before the slash form is stored, which is the same
    treatment ``  2 `` / `` 4 `` already gets, and the same one the decimal
    type's collapse facet gives a leading or trailing space. A space that
    survives that strip, such as one between digits, is not a decimal.
    """
    return _XSD_DECIMAL_RE.fullmatch(text.strip()) is not None


def _fraction_quotient(num_text: str, den_text: str) -> Optional[Decimal]:
    """Divide two xsd:decimal operands, or None when the quotient is not finite.

    One division at ``sig(n) + 4*sig(d) + 1`` digits stores a terminating
    quotient in full, because ``log2(d) < 3.33 * digits(d)``. ``1/2**100``
    needs 70 significant digits; 50 would drop the tail and still be marked
    INF. ``Inexact`` means the quotient recurs, so a second division rounds
    it half-even to at least 50 significant digits, or to the operands' own
    digit count when that is larger. ``1/3`` is therefore fifty 3s.
    """
    try:
        # String construction is exact, so prec here does not round the
        # operands. The explicit context only shuts out the caller's traps
        # and exponent limits.
        with localcontext(_decimal_context(1)):
            numerator_value = Decimal(num_text)
            denominator_value = Decimal(den_text)
            invalid = (
                not numerator_value.is_finite()
                or not denominator_value.is_finite()
                or denominator_value.is_zero()
            )
        if invalid:
            return None
        # Terminating n/d fits in sig(n) + 4*sig(d) + 1 digits. Inexact means
        # it recurs, so round half-even to the 50-digit rule. decimals stays INF.
        sig_n = _significant_digits(num_text)
        sig_d = _significant_digits(den_text)
        ctx = _decimal_context(max(50, sig_n + 4 * sig_d + 1))
        quotient = ctx.divide(numerator_value, denominator_value)
        if ctx.flags[Inexact]:
            quotient = _decimal_context(max(50, sig_n + sig_d)).divide(
                numerator_value, denominator_value
            )
    except (InvalidOperation, ZeroDivisionError, ValueError, TypeError):
        return None
    if not quotient.is_finite():
        return None
    return quotient


def _fraction_numeric_value(quotient: Decimal) -> Optional[float]:
    """Float of a finite quotient, or None when that float is out of range.

    Overflow to a non-finite float, and underflow of a nonzero quotient to
    ``0.0`` (including signed zero), leave the numeric value unset. A
    subnormal is finite and nonzero, so it is kept: ``1/10**320`` is the
    subnormal ``1e-320``, the same kind of rounded float a value past the
    mantissa already gets. ``1/10**400`` underflows to ``0.0`` and is unset.
    """
    numeric = float(quotient)
    if not math.isfinite(numeric) or (numeric == 0.0 and quotient != 0):
        return None
    return numeric


def _fraction_item(element: ET.Element) -> Optional[tuple[str, Optional[float], bool]]:
    """Read an ``xbrli:fractionItemType`` fact, or None when the element is not one.

    A fraction item has no text of its own. Its value is the numerator divided
    by the denominator (XBRL 2.1 §5.1.1.3.2), and its precision is INF (§4.6.6).
    Joining the children's text reads 1/3 as 13, because blank text between the
    two elements is removed before ``itertext()`` runs (GH #1766).

    The third item is True when the quotient is a finite decimal. The caller
    then sets ``decimals`` to INF even if the float conversion cannot represent
    that decimal. ``numeric_value`` is the float of the quotient. It is left
    unset only when that float overflows, or a nonzero quotient underflows to
    zero, including signed zero; the exact text stays in ``value``. A
    subnormal is finite and nonzero, so it is kept: ``1/10**320`` is the
    subnormal ``1e-320``, while ``1/10**400`` underflows to ``0.0`` and stays
    unset. A non-finite quotient (a zero denominator, or a non-decimal)
    leaves the numeric value unset and keeps the two parts separated by
    ``/``. A non-decimal includes anything
    outside the xsd:decimal lexical space. ``Decimal`` would accept an
    exponent, an underscore, or a non-ASCII digit. Surrounding whitespace
    is stripped first, so ``  2 `` / `` 4 `` is still one half. An operand
    longer than 10000 characters keeps the slash form too. A nil fact, or a
    nil numerator or denominator, is an absent value.

    A terminating quotient is stored in full. One division at
    ``sig(n) + 4*sig(d) + 1`` digits is enough, because
    ``log2(d) < 3.33 * digits(d)``. ``1/2**100`` needs 70 significant digits;
    50 would drop the tail and still be marked INF. If that division sets
    ``Inexact``, the quotient recurs and is rounded half-even to at least 50
    significant digits, or to the operands' own digit count when that is
    larger. ``1/3`` is therefore fifty 3s, not an infinite expansion and not
    the ROUND_UP spelling that ends in 4.
    """
    numerator = _xbrli_child(element, 'numerator')
    denominator = _xbrli_child(element, 'denominator')
    if numerator is None or denominator is None:
        return None
    if _is_nil(element) or _is_nil(numerator) or _is_nil(denominator):
        return '', None, False
    # ``.text`` stops at a comment or processing instruction, so 1<!--c-->2
    # would be read as 1. The operand is the element's whole character content.
    num_text = ''.join(numerator.itertext()).strip()
    den_text = ''.join(denominator.itertext()).strip()
    if not num_text or not den_text:
        return '', None, False
    slash = f'{num_text}/{den_text}'
    # Before any Decimal arithmetic. ``Decimal`` accepts an exponent,
    # underscores and non-ASCII digits, none of which are xsd:decimal.
    # A long plain decimal is legal and its scale is the text length.
    if not _is_xsd_decimal(num_text) or not _is_xsd_decimal(den_text):
        return slash, None, False
    if (
        len(num_text) > _MAX_FRACTION_OPERAND_CHARS
        or len(den_text) > _MAX_FRACTION_OPERAND_CHARS
    ):
        return slash, None, False
    quotient = _fraction_quotient(num_text, den_text)
    if quotient is None:
        return slash, None, False
    # decimals stays INF. numeric_value is unset only when the float is out
    # of range: non-finite, or a nonzero quotient that underflows to 0.0.
    return _format_decimal(quotient), _fraction_numeric_value(quotient), True


def _typed_member_value(child: ET.Element) -> str:
    """
    A typed dimension's value: the content of the typedMember's child.

    Simple content is its stripped text (`2026-09-01`, `10:30`). Element-only
    content is the child serialized as filed, so two contexts whose nested
    values differ keep different values (XBRL Dimensions 1.0 section 3.1.4.4);
    reading the empty text of such a child gave every context the child's tag
    (gh #1761). A nil child has no value: it yields '' and its axis is
    recorded in Context.nil_dimensions, rather than the child's tag, which
    read as a member name (gh #1751). An empty non-nil child still yields the
    child's tag, as before.
    """
    if _is_nil(child):
        return ''
    text = (child.text or '').strip()
    if text:
        return text
    if any(isinstance(grandchild.tag, str) for grandchild in child):
        return _serialize_element(child)
    return child.tag


def _prefixed_name(element: ET.Element, name: str) -> str:
    """`{ns}local` as the document's own `prefix:local`, where it has one."""
    qname = ET.QName(name)
    if not qname.namespace:
        return name
    for prefix, uri in (element.nsmap or {}).items():
        if uri == qname.namespace and prefix:
            return f"{prefix}:{qname.localname}"
    return qname.localname


def _serialize_element(element: ET.Element) -> str:
    """An element as compact XML: prefixed names, no namespace declarations."""
    name = _prefixed_name(element, element.tag)
    attributes = "".join(f" {_prefixed_name(element, key)}={quoteattr(value)}"
                         for key, value in sorted(element.attrib.items()))
    parts = [escape((element.text or '').strip())]
    for child in element:
        if isinstance(child.tag, str):
            parts.append(_serialize_element(child))
        parts.append(escape((child.tail or '').strip()))
    return f"<{name}{attributes}>{''.join(parts)}</{name}>"


def _read_measures(measure_elems: List[ET.Element]) -> tuple[List[str], List[Optional[str]]]:
    """
    The filed (lexical) measures of a unit part, and each one's expanded QName.

    Lexical measures are stripped: a pretty-printed <measure> carries whitespace
    that breaks every iso4217: prefix test downstream (GH #1704). Each QName is
    resolved against its own element's in-scope namespaces, so the default
    namespace and a local declaration both count; an undeclared prefix gives None.
    """
    measures: List[str] = []
    names: List[Optional[str]] = []
    for elem in measure_elems:
        measure = (elem.text or '').strip()
        if measure:
            measures.append(measure)
            names.append(expanded_measure_name(measure, elem.nsmap))
    return measures, names


def _definition_or_none(unit_id: Optional[str], numerator: List[Optional[str]], denominator: List[Optional[str]],
                        lexical_numerator: List[str], lexical_denominator: List[str],
                        divide: bool = False) -> Optional[Dict[str, Any]]:
    """
    A unit's common definition descriptor (GH #1747, #1746), or None when it has
    no numerator, a division has no denominator (XBRL 2.1 section 4.8.3), or a
    measure's prefix is undeclared. An unresolved unit is reported downstream as
    unavailable, never guessed from its id.
    """
    if not numerator or (divide and not denominator) or None in numerator or None in denominator:
        log.warning(f"XBRL unit '{unit_id}' has a measure that cannot be resolved; "
                    f"statements report its unit as unavailable")
        return None
    return unit_definition(numerator, denominator, lexical_numerator, lexical_denominator)


class InstanceParser(BaseParser):
    """Parser for XBRL instance documents."""

    def __init__(self, contexts: Dict[str, Context], facts: Dict[str, Fact],
                 units: Dict[str, Any], footnotes: Dict[str, Any],
                 calculation_trees: Dict[str, Any], entity_info: Dict[str, Any],
                 reporting_periods: List[Dict[str, Any]], context_period_map: Dict[str, str]):
        """
        Initialize instance parser with data structure references.

        Args:
            contexts: Reference to contexts dictionary
            facts: Reference to facts dictionary
            units: Reference to units dictionary
            footnotes: Reference to footnotes dictionary
            calculation_trees: Reference to calculation trees dictionary
            entity_info: Reference to entity info dictionary
            reporting_periods: Reference to reporting periods list
            context_period_map: Reference to context period map
        """
        super().__init__()

        # Store references to data structures
        self.contexts = contexts
        self.facts = facts
        self.units = units
        self.footnotes = footnotes
        self.calculation_trees = calculation_trees
        self.entity_info = entity_info
        self.reporting_periods = reporting_periods
        self.context_period_map = context_period_map

        # DEI facts extracted during entity info processing
        self.dei_facts: Dict[str, Fact] = {}

        # Every DEI fact in instance document order. self.facts cannot give that
        # order: a duplicated fact's first copy is re-keyed, which moves it to
        # where its second copy appears (GH #1252).
        self.dei_facts_in_document_order: List[Fact] = []

        # Dimension QNames seen on an xbrldi:typedMember. Shared with the
        # definition parser by the coordinator, which replaces this set.
        self.typed_dimensions: Set[str] = set()

    def _create_normalized_fact_key(self, element_id: str, context_ref: str, instance_id: Optional[int] = None) -> str:
        """
        Create a normalized fact key using underscore format.

        Args:
            element_id: The element ID
            context_ref: The context reference
            instance_id: Optional instance ID for duplicate facts

        Returns:
            Normalized key in format: element_id|context_ref[|instance_id]

        The parts are joined with '|' because it cannot occur in either of
        them: a context ref is an NCName and an element ID is a QName, and
        neither production admits it. Joining with '_' did (gh #1295), because
        '_' is legal *inside* an NCName. A filer that names its quarterly
        contexts 'D20250630_1' alongside year-to-date 'D20250630' -- a common
        filer-agent convention -- collided the two identities

            (element, 'D20250630_1', no duplicate index)
            (element, 'D20250630',   duplicate index 1)

        on one key, and ``facts_dict[key] = fact`` silently dropped whichever
        arrived first. In ClearOne 0001753926-25-001345 that lost 6 of 590
        facts, including the quarter's revenue and net income, leaving only
        the six-month figures behind.

        The element ID keeps its ':' -> '_' rewrite: it is what lets a caller
        holding the underscore spelling find a fact stored under the colon
        one, which ``XBRL.element_context_index`` relies on. That rewrite is
        itself ambiguous for a prefix containing '_' (no such filing is known,
        and removing it would break those lookups), so it is left alone here.
        """
        normalized_element_id = element_id
        if ':' in element_id:
            prefix, name = element_id.split(':', 1)
            normalized_element_id = f"{prefix}_{name}"
        if instance_id is not None:
            return f"{normalized_element_id}|{context_ref}|{instance_id}"
        return f"{normalized_element_id}|{context_ref}"

    def parse_instance(self, file_path: Union[str, Path]) -> None:
        """Parse instance document file and extract contexts, facts, and units."""
        try:
            content = Path(file_path).read_text(encoding="utf-8")
            self.parse_instance_content(content)
        except Exception as e:
            raise XBRLProcessingError(f"Error parsing instance file {file_path}: {str(e)}") from e

    def parse_instance_content(self, content: str) -> None:
        """Parse instance document content and extract contexts, facts, and units."""
        try:
            # Use lxml's optimized parser with smart string handling and recovery mode
            parser = xml_parser(remove_blank_text=True, recover=True, huge_tree=True)

            # Convert to bytes for faster parsing if not already
            if isinstance(content, str):
                content_bytes = content.encode('utf-8')
            else:
                content_bytes = content

            # Parse content with optimized settings
            root = ET.XML(content_bytes, parser)
            self._record_namespace_bindings(root)

            # Extract data in optimal order (contexts first, then units, then facts)
            # This ensures dependencies are resolved before they're needed
            self._extract_contexts(root)
            self._extract_units(root)
            self._extract_facts(root)
            self._extract_footnotes(root)

            # Post-processing steps after all raw data is extracted
            self._extract_entity_info()
            self._build_reporting_periods()

        except Exception as e:
            raise XBRLProcessingError(f"Error parsing instance content: {str(e)}") from e

    def count_facts(self, content: str) -> tuple:
        """Count the number of facts in the instance document
        This function counts both unique facts and total fact instances in the XBRL document.

        Returns:
            tuple: (unique_facts_count, total_fact_instances)
        """

        # Use lxml's optimized parser with smart string handling and recovery mode
        parser = xml_parser(remove_blank_text=True, recover=True, huge_tree=True)

        # Convert to bytes for faster parsing if not already
        if isinstance(content, str):
            content_bytes = content.encode('utf-8')
        else:
            content_bytes = content

        # Parse content with optimized settings
        root = ET.XML(content_bytes, parser)

        # Namespace -> prefix, and prefix -> namespace, so two namespaces are
        # never counted as one concept
        counted_prefixes = {}
        counted_claims = {}

        # Track both total instances and unique facts
        total_fact_instances = 0  # Total number of fact references in the document
        unique_facts = set()      # Set of unique element_id + context_ref combinations
        create_key = self._create_normalized_fact_key

        # Define counting function
        def count_element(element):
            """Process a single element as a potential fact."""
            nonlocal total_fact_instances

            # Skip known non-fact elements
            tag = element.tag
            if tag in _STRUCTURAL_ELEMENTS:
                return

            # Get context reference - key check to identify facts
            context_ref = element.get('contextRef')
            if context_ref is None:
                return

            # Extract element namespace and name - optimized split
            if '}' in tag:
                namespace, element_name = tag.split('}', 1)
                namespace = namespace[1:]  # Faster than strip('{')
            else:
                element_name = tag
                namespace = None

            # Get namespace prefix - cached for performance
            prefix = None
            for std_prefix, std_uri_base in NAMESPACES.items():
                if namespace.startswith(std_uri_base):
                    prefix = std_prefix
                    break

            if not prefix and namespace:
                prefix = counted_prefixes.get(namespace) or self._resolve_prefix(
                    namespace, element, counted_prefixes, counted_claims)

            # Construct element ID with optimized string concatenation
            if prefix:
                element_id = f"{prefix}:{element_name}" if prefix else element_name
            else:
                element_id = element_name

            # Create a normalized key using underscore format for consistency
            normalized_key = create_key(element_id, context_ref)

            # Track unique facts
            unique_facts.add(normalized_key)

            # Increment total instances count
            total_fact_instances += 1

        # Optimize traversal using lxml's iterchildren and iterdescendants if available
        if hasattr(root, 'iterchildren'):
            # Use lxml's optimized traversal methods
            for child in root.iterchildren():
                count_element(child)
                # Process nested elements with optimized iteration
                for descendant in child.iterdescendants():
                    count_element(descendant)
        else:
            # Fallback for ElementTree
            for child in root:
                count_element(child)
                for descendant in child.findall('.//*'):
                    count_element(descendant)

        # Return tuple of counts (unique_facts_count, total_fact_instances)
        return len(unique_facts), total_fact_instances

    def _extract_contexts(self, root: ET.Element) -> None:
        """Extract contexts from instance document."""
        try:
            # Find all context elements
            for context_elem in root.findall('.//{http://www.xbrl.org/2003/instance}context'):
                context_id = context_elem.get('id')
                if not context_id:
                    continue

                # Create context object
                context = Context(context_id=context_id)

                # Extract entity information
                entity_elem = context_elem.find('.//{http://www.xbrl.org/2003/instance}entity')
                if entity_elem is not None:
                    # Get identifier
                    identifier_elem = entity_elem.find('.//{http://www.xbrl.org/2003/instance}identifier')
                    if identifier_elem is not None:
                        scheme = identifier_elem.get('scheme', '')
                        identifier = identifier_elem.text
                        context.entity = {
                            'scheme': scheme,
                            'identifier': identifier
                        }

                    # Get segment dimensions if present
                    segment_elem = entity_elem.find('.//{http://www.xbrl.org/2003/instance}segment')
                    if segment_elem is not None:
                        self._read_dimension_members(segment_elem, context)

                # Dimensions may also sit in the context's scenario (XBRL Dimensions 1.0 §3.1.4.1);
                # without them a scenario-qualified fact reads as the undimensioned total.
                scenario_elem = context_elem.find('{http://www.xbrl.org/2003/instance}scenario')
                if scenario_elem is not None:
                    self._read_dimension_members(scenario_elem, context)

                # Extract period information
                period_elem = context_elem.find('.//{http://www.xbrl.org/2003/instance}period')
                if period_elem is not None:
                    # Check for instant period
                    instant_elem = period_elem.find('.//{http://www.xbrl.org/2003/instance}instant')
                    # Collapsed and folded onto the date-only spelling, so a
                    # padded date or a whole-day dateTime keys the same
                    # period as the plain date it equals (GH #1762).
                    instant = normalize_period_boundary(
                        instant_elem.text if instant_elem is not None else None, is_end=True)
                    if instant:
                        context.period = {
                            'type': 'instant',
                            'instant': instant
                        }

                    # Check for duration period
                    start_elem = period_elem.find('.//{http://www.xbrl.org/2003/instance}startDate')
                    end_elem = period_elem.find('.//{http://www.xbrl.org/2003/instance}endDate')
                    start = normalize_period_boundary(
                        start_elem.text if start_elem is not None else None, is_end=False)
                    end = normalize_period_boundary(
                        end_elem.text if end_elem is not None else None, is_end=True)
                    if start and end:
                        context.period = {
                            'type': 'duration',
                            'startDate': start,
                            'endDate': end
                        }

                    # Check for forever period
                    forever_elem = period_elem.find('.//{http://www.xbrl.org/2003/instance}forever')
                    if forever_elem is not None:
                        context.period = {
                            'type': 'forever'
                        }

                # Add context to registry
                self.contexts[context_id] = context

        except Exception as e:
            raise XBRLProcessingError(f"Error extracting contexts: {str(e)}") from e

    def _read_dimension_members(self, container: ET.Element, context: Context) -> None:
        """Read explicit and typed dimension members from a segment or scenario element."""
        dimensions = context.dimensions
        for dim_elem in container.findall('.//{http://xbrl.org/2006/xbrldi}explicitMember'):
            dimension = dim_elem.get('dimension')
            value = dim_elem.text
            if dimension and value:
                dimensions[dimension] = value

        for dim_elem in container.findall('.//{http://xbrl.org/2006/xbrldi}typedMember'):
            dimension = dim_elem.get('dimension')
            if not dimension:
                continue
            # Only a typed dimension may carry a typedMember, so this is
            # evidence of the dimension's kind even when its declaration lives
            # in a taxonomy that is never loaded (gh #1234).
            self.typed_dimensions.add(dimension)
            child = next((c for c in dim_elem if isinstance(c.tag, str)), None)
            if child is not None:
                dimensions[dimension] = _typed_member_value(child)
                if _is_nil(child) and dimension not in context.nil_dimensions:
                    context.nil_dimensions.append(dimension)

    @staticmethod
    def _measure_unit(unit_elem: ET.Element) -> Optional[Dict[str, Any]]:
        """
        A unit without xbrli:divide: one measure, or the product of several.

        Sibling measures are multiplied (XBRL 2.1 section 4.8.2, example 20:
        square feet is feet x feet), and two units are equal only when their
        measures are (section 4.10). A product therefore keeps every factor,
        repeats included, as `{'type': 'product', 'measures': [...]}`. It has
        no single `measure`, so nothing downstream reads USD x shares as a
        currency amount (gh #1747).
        """
        # A measure is a CHILD of xbrli:unit per the spec, so a direct-child
        # search is the precise test; the descendant search is kept as a
        # fallback for filings that nest one.
        measure_elems = unit_elem.findall(f'{XBRLI_NS}measure')
        if not measure_elems:
            measure_elems = unit_elem.findall(f'.//{XBRLI_NS}measure')[:1]
        measures, names = _read_measures(measure_elems)
        if not measures:
            return None
        if len(measures) == 1:
            unit = {'type': 'simple', 'measure': measures[0]}
        else:
            unit = {'type': 'product', 'measures': measures}
        unit['definition'] = _definition_or_none(unit_elem.get('id'), names, [], measures, [])
        return unit

    def _extract_units(self, root: ET.Element) -> None:
        """Extract units from instance document."""
        try:
            # Find all unit elements
            for unit_elem in root.findall('.//{http://www.xbrl.org/2003/instance}unit'):
                unit_id = unit_elem.get('id')
                if not unit_id:
                    continue

                # Check for divide FIRST. A divided unit necessarily contains
                # measures of its own, inside unitNumerator and unitDenominator,
                # so the descendant `.//measure` search below matches the
                # numerator and would record `usdPerShare` as plain USD with the
                # denominator discarded -- making a per-share amount
                # indistinguishable from a dollar amount, and leaving this
                # branch unreachable for any well-formed divided unit
                # (edgartools-uetp).
                divide_elem = unit_elem.find('.//{http://www.xbrl.org/2003/instance}divide')
                if divide_elem is None:
                    unit = self._measure_unit(unit_elem)
                    if unit is not None:
                        self.units[unit_id] = unit
                    continue

                if divide_elem is not None:
                    # Get numerator
                    numerator_elem = divide_elem.find('.//{http://www.xbrl.org/2003/instance}unitNumerator')
                    denominator_elem = divide_elem.find('.//{http://www.xbrl.org/2003/instance}unitDenominator')

                    if numerator_elem is not None and denominator_elem is not None:
                        numerator_measures, numerator_names = _read_measures(
                            numerator_elem.findall(f'.//{XBRLI_NS}measure'))
                        denominator_measures, denominator_names = _read_measures(
                            denominator_elem.findall(f'.//{XBRLI_NS}measure'))
                        self.units[unit_id] = {
                            'type': 'divide',
                            'numerator': numerator_measures,
                            'denominator': denominator_measures,
                            'definition': _definition_or_none(
                                unit_id, numerator_names, denominator_names,
                                numerator_measures, denominator_measures, divide=True),
                        }

        except Exception as e:
            raise XBRLProcessingError(f"Error extracting units: {str(e)}") from e

    def _resolve_prefix(self, namespace: str, element,
                        prefix_map: Dict[str, str],
                        claimed: Dict[str, str]) -> str:
        """
        The prefix for a namespace, resolved so that distinct namespaces keep
        distinct identities.

        The expanded name — namespace URI plus local name — is what identifies a
        concept; the prefix is a display choice. Deriving the prefix from the
        URI's final path segment made that display choice load-bearing, and two
        taxonomies whose URIs end in the same segment (.../alpha/2024 and
        .../beta/2024) collapsed into one concept string.

        Two things prevent that. A namespace declared on the fact element rather
        than the instance root is read from the element's own in-scope
        declarations, which is where its real prefix is. Where no prefix is
        declared at all and the URI segment must be used, a segment already
        claimed by a different namespace is suffixed rather than shared.

        The result is cached in prefix_map, so an unknown namespace is resolved
        once per document.
        """
        prefix = None

        # The prefix the document itself declares, wherever it declares it
        nsmap = getattr(element, 'nsmap', None)
        if nsmap:
            for declared_prefix, declared_uri in nsmap.items():
                if declared_uri == namespace and declared_prefix:
                    prefix = declared_prefix
                    break

        if not prefix:
            # Nothing declared: fall back to the URI's final path segment
            parts = namespace.rstrip('/').split('/')
            prefix = parts[-1] if parts and parts[-1] else namespace

        # Never let two namespaces share one prefix
        if claimed.get(prefix) not in (None, namespace):
            base, suffix = prefix, 2
            while claimed.get(f"{base}_{suffix}") not in (None, namespace):
                suffix += 1
            prefix = f"{base}_{suffix}"

        claimed[prefix] = namespace
        prefix_map[namespace] = prefix
        return prefix

    def _extract_facts(self, root: ET.Element) -> None:
        """Extract facts from instance document."""
        try:
            # Get direct access to nsmap if using lxml (much faster than regex extraction)
            if hasattr(root, 'nsmap'):
                # Leverage lxml's native nsmap functionality
                prefix_map = {uri: prefix for prefix, uri in root.nsmap.items() if prefix is not None}
            else:
                # Fallback for ElementTree - precompile regex patterns for namespace extraction
                xmlns_pattern = '{http://www.w3.org/2000/xmlns/}'
                prefix_map = {}

                # Extract namespace declarations from root
                for attr_name, attr_value in root.attrib.items():
                    if attr_name.startswith(xmlns_pattern) or attr_name.startswith('xmlns:'):
                        # Extract the prefix more efficiently
                        if attr_name.startswith(xmlns_pattern):
                            prefix = attr_name[len(xmlns_pattern):]
                        else:
                            prefix = attr_name.split(':', 1)[1]
                        prefix_map[attr_value] = prefix

            # prefix -> namespace, so a prefix is never shared by two namespaces
            claimed_prefixes = {prefix: uri for uri, prefix in prefix_map.items()}

            # Initialize counters and tracking
            fact_count = 0
            facts_dict = {}
            base_keys = {}
            facts_in_order: List[Fact] = []

            def process_element(element):
                """Process a single element as a potential fact."""
                nonlocal fact_count

                # Skip annotation nodes and other non element nodes
                if not ET.iselement(element):
                    return
                # Skip known non-fact elements - faster check with set membership
                # If the tag is not a string, try calling () to get the string value (in rare cases)
                if callable(element.tag):
                    if isinstance(element, ET._Comment):
                        return
                    if not element.values():
                        return
                tag = element.tag
                if tag in _STRUCTURAL_ELEMENTS:
                    return

                # Get context reference - key check to identify facts
                context_ref = element.get('contextRef')
                if not context_ref:
                    return

                # Get fact ID if present (for footnote linkage)
                fact_id = element.get('id')

                # Extract element namespace and name - optimized split
                if '}' in tag:
                    namespace, element_name = tag.split('}', 1)
                    namespace = namespace[1:]  # Faster than strip('{')

                    # Try to extract prefix from the namespace
                    prefix = prefix_map.get(namespace)
                    if not prefix:
                        prefix = self._resolve_prefix(
                            namespace, element, prefix_map, claimed_prefixes)
                else:
                    namespace = None
                    element_name = tag
                    prefix = ''

                # Construct element ID with optimized string concatenation
                element_id = f"{prefix}:{element_name}" if prefix else element_name

                # Get unit reference
                unit_ref = element.get('unitRef')

                # Get decimals attribute - direct access
                decimals = element.get('decimals')

                # A fraction item's value is numerator / denominator and its
                # precision is INF (XBRL 2.1 §5.1.1.3.2, §4.6.6). It has no
                # text node of its own, so the itertext() fallback would
                # concatenate the two children (GH #1766: 1/3 was read as 13).
                # The children's tags are the type signal the element catalog
                # would have given, so this does not depend on unitRef the way
                # a plain numeric fact does.
                fraction = _fraction_item(element)
                if fraction is not None:
                    value, numeric_value, evaluated = fraction
                    # INF is the fraction's precision (§4.6.6), including when
                    # the quotient does not fit in a float. A nil or non-finite
                    # fraction did not evaluate, so its decimals stay as filed.
                    if evaluated:
                        decimals = INFINITE_PRECISION
                else:
                    # Get value - optimize string handling
                    value = element.text
                    if not value or not value.strip():
                        # Collect all nested text (handles HTML content in TextBlock elements)
                        all_text = "".join(element.itertext()).strip()
                        if all_text:
                            value = all_text

                    # Optimize string handling - inline conditional
                    value = value.strip() if value else ""

                    # Optimize numeric conversion with faster try/except.
                    #
                    # A unitRef is what makes a fact numeric. XBRL requires one on
                    # every numeric item and forbids one on non-numeric items, so
                    # its presence is an exact test here, where the element catalog
                    # (and with it the declared type) is not reachable.
                    #
                    # Without the check, float() succeeded on anything that merely
                    # looked like a number, so unitless metadata carried a
                    # numeric_value: dei:DocumentFiscalYearFocus is a gYear, and a
                    # query for facts valued near 2023 returned the fiscal-year
                    # focus alongside real monetary facts. numeric_value is the
                    # field consumers read as "this is a numeric fact", so every
                    # one of them inherited the misclassification (gh #1220).
                    numeric_value = None
                    if value and unit_ref:
                        try:
                            numeric_value = float(value)
                        except (ValueError, TypeError):
                            pass

                # A fact may state its accuracy as @precision (significant
                # digits) instead of @decimals; the two are exclusive. A
                # consumer infers decimals from it (XBRL 2.1 §4.6.6) so the
                # fact ranks and scales like any other. The attribute itself
                # is kept on the fact (GH #1765).
                precision = element.get('precision')
                if decimals is None and precision is not None and unit_ref:
                    inferred = decimals_from_precision(precision, value)
                    # As a string, the form a filed @decimals arrives in.
                    decimals = str(inferred) if inferred is not None else None

                # Create base key for duplicate detection
                base_key = self._create_normalized_fact_key(element_id, context_ref)

                # Handle duplicates
                instance_id = None
                if base_key in base_keys:
                    # This is a duplicate - convert existing fact to use instance_id if needed
                    if base_key in facts_dict:
                        existing_fact = facts_dict[base_key]
                        # Move existing fact to new key with instance_id=0
                        del facts_dict[base_key]
                        existing_fact.instance_id = 0
                        facts_dict[self._create_normalized_fact_key(element_id, context_ref, 0)] = existing_fact
                    # Add new fact with next instance_id
                    instance_id = len(base_keys[base_key])
                    base_keys[base_key].append(True)
                else:
                    # First instance of this fact
                    base_keys[base_key] = [True]

                # Create fact object
                fact = Fact(
                    element_id=element_id,
                    context_ref=context_ref,
                    value=value,
                    unit_ref=unit_ref,
                    decimals=decimals,
                    precision=precision,
                    numeric_value=numeric_value,
                    instance_id=instance_id,
                    fact_id=fact_id,
                    # The filer's nil marker, kept as source metadata; the
                    # value and numeric_value above are unchanged (GH #1254).
                    namespace=namespace,
                    is_nil=_is_nil(element),
                )

                # Store fact with appropriate key
                key = self._create_normalized_fact_key(element_id, context_ref, instance_id)
                facts_dict[key] = fact
                facts_in_order.append(fact)
                fact_count += 1

            # Use lxml's optimized traversal methods
            if hasattr(root, 'iterchildren'):
                # Use lxml's optimized traversal methods
                for child in root.iterchildren():
                    process_element(child)
                    # Process nested elements with optimized iteration
                    for descendant in child.iterdescendants():
                        process_element(descendant)
            else:
                # Fallback for ElementTree
                for child in root:
                    process_element(child)
                    for descendant in child.findall('.//*'):
                        process_element(descendant)

            # Update instance facts
            self.facts.update(facts_dict)
            self.dei_facts_in_document_order = list(filter(_is_dei_fact, facts_in_order))

            log.debug(f"Extracted {fact_count} facts ({len(base_keys)} unique fact identifiers)")

        except Exception as e:
            raise XBRLProcessingError(f"Error extracting facts: {str(e)}") from e

    def _extract_footnotes(self, root: ET.Element) -> None:
        """Extract footnotes from instance document.

        A footnoteLink is an extended link, and everything in it resolves
        WITHIN it: `xlink:from` names a `link:loc` whose `xlink:href` fragment
        is the fact id, and `xlink:to` names a `link:footnote` in the same link.
        Two links may legitimately reuse a label, so resources are matched per
        link and only disambiguated in the store when they actually collide.
        """
        try:
            from edgar.xbrl.models import Footnote

            # Track undefined footnotes for deduplication
            undefined_footnotes = set()
            first_fact_by_id: Optional[Dict[Optional[str], Fact]] = None

            for footnote_link in root.findall(f'.//{LINKBASE_NS}footnoteLink'):
                # label -> the key this link's resource was stored under
                resources = {}
                for footnote_elem in footnote_link.findall(f'{LINKBASE_NS}footnote'):
                    # Prioritize xlink:label over id attribute for footnote identification.
                    # FootnoteArcs reference footnotes using xlink:to, which corresponds to xlink:label.
                    # In pre-2016 filings, these attributes often differ (e.g., xlink:label="lbl_footnote_0"
                    # vs id="FN_0"), so we must use xlink:label to match arc references correctly.
                    label = (footnote_elem.get(f'{XLINK_NS}label')
                             or footnote_elem.get('id'))
                    if not label:
                        continue

                    key = self._footnote_storage_key(label)
                    self.footnotes[key] = Footnote(
                        footnote_id=key,
                        text=self._footnote_text(footnote_elem),
                        lang=footnote_elem.get(f'{XML_NS}lang', 'en-US'),
                        role=footnote_elem.get(f'{XLINK_NS}role'),
                        related_fact_ids=[]
                    )
                    resources[label] = key

                # A locator's label is not the fact id; its href fragment is.
                locators = {
                    loc.get(f'{XLINK_NS}label'): (loc.get(f'{XLINK_NS}href') or '').split('#')[-1]
                    for loc in footnote_link.findall(f'{LINKBASE_NS}loc')
                }

                for arc_elem in footnote_link.findall(f'{LINKBASE_NS}footnoteArc'):
                    from_ref = arc_elem.get(f'{XLINK_NS}from')
                    to_ref = arc_elem.get(f'{XLINK_NS}to')
                    if not from_ref or not to_ref:
                        continue
                    # Only a fact-footnote arc is an ordinary footnote. A
                    # fact-explanatoryFact arc or a filer's own arcrole relates
                    # them some other way; the inline readers already skip
                    # these, and Fact.footnotes has no room for them (GH #1767).
                    if not is_fact_footnote_arcrole(arc_elem.get(f'{XLINK_NS}arcrole')):
                        continue

                    # Fall back to the label when the arc names no locator —
                    # that is how this resolved for filings where it resolved.
                    fact_id = locators.get(from_ref) or from_ref
                    footnote_key = resources.get(to_ref)

                    if footnote_key is None:
                        # Track undefined footnote (common in older filings due
                        # to naming inconsistencies)
                        if to_ref not in undefined_footnotes:
                            undefined_footnotes.add(to_ref)
                            log.debug(f"Footnote arc references undefined footnote: {to_ref}")
                        continue

                    self.footnotes[footnote_key].related_fact_ids.append(fact_id)
                    if first_fact_by_id is None:
                        first_fact_by_id = {}
                        for fact in self.facts.values():
                            # Preserve the first match in final, merged fact order.
                            first_fact_by_id.setdefault(fact.fact_id, fact)
                    self._attach_footnote_to_fact(fact_id, footnote_key, first_fact_by_id)

            # Summary message for undefined footnotes (non-critical)
            if undefined_footnotes:
                log.debug(f"{len(undefined_footnotes)} footnote arc references could not be resolved (non-critical)")

            log.debug(f"Extracted {len(self.footnotes)} footnotes")

        except Exception as e:
            # Log the error but don't fail - footnotes are optional
            log.warning(f"Error extracting footnotes: {str(e)}")

    def extract_inline_footnotes(self, content: Union[str, bytes]) -> int:
        """
        Read footnotes from an inline XBRL document when the instance had none.

        SEC extracts an `_htm.xml` instance from every inline filing, and that
        instance normally carries the footnotes as a footnoteLink. Some do not:
        Great Elm Capital's FY2024 10-K (0000950170-25-036517) has 56
        `ix:footnote`s and 56 fact-footnote `ix:relationship`s in its inline
        document and no footnoteLink at all in its instance (bead
        edgartools-s21p2). This reads them from the inline document into the
        same `Footnote` objects and fact `footnotes` lists that
        `_extract_footnotes` builds, keyed by the `ix:footnote` id -- the id
        SEC's extraction uses as the footnote label.

        Additive by construction: it does nothing when the instance already
        produced footnotes. Returns the number of footnotes added.
        """
        if self.footnotes or not content:
            return 0
        try:
            if isinstance(content, str):
                content = content.encode('utf-8')
            root = ET.XML(content, xml_parser(recover=True, huge_tree=True))
            if root is None:
                return 0

            footnotes_by_id = {
                elem.get('id'): elem for elem in root.iter(f'{IX_NS}footnote') if elem.get('id')
            }
            links = self._inline_footnote_links(root, footnotes_by_id)
            if not links:
                return 0

            keys = self._add_inline_footnotes(root, footnotes_by_id)
            self._link_inline_footnotes(links, keys)
            log.debug(f"Extracted {len(keys)} footnotes from the inline XBRL document")
            return len(keys)

        except Exception as e:
            # Footnotes are optional; a failure here must not lose the instance.
            log.warning(f"Error extracting inline XBRL footnotes: {str(e)}")
            return 0

    @staticmethod
    def _inline_footnote_links(root, footnote_ids) -> List[tuple]:
        """``(fact ids, footnote ids)`` for each fact-footnote ix:relationship."""
        return fact_footnote_links(
            ((rel.get('arcrole'), rel.get('fromRefs'), rel.get('toRefs'))
             for rel in root.iter(f'{IX_NS}relationship')),
            footnote_ids)

    def _add_inline_footnotes(self, root, footnotes_by_id: Dict[str, Any]) -> Dict[str, str]:
        """Store each ix:footnote as a Footnote; returns ``{footnote id: storage key}``."""
        from edgar.xbrl.models import Footnote

        continuations = {
            elem.get('id'): elem for elem in root.iter(f'{IX_NS}continuation') if elem.get('id')
        }
        keys = {}
        for footnote_id, footnote_elem in footnotes_by_id.items():
            key = self._footnote_storage_key(footnote_id)
            self.footnotes[key] = Footnote(
                footnote_id=key,
                text=inline_footnote_text(footnote_elem, continuations),
                lang=inherited_lang(footnote_elem, f'{XML_NS}lang'),
                role=footnote_elem.get('footnoteRole', FOOTNOTE_ROLE),
                related_fact_ids=[]
            )
            keys[footnote_id] = key
        return keys

    def _link_inline_footnotes(self, links: List[tuple], keys: Dict[str, str]) -> None:
        """Record each link on its footnote and on the fact it annotates."""
        first_fact_by_id: Dict[Optional[str], Fact] = {}
        for fact in self.facts.values():
            first_fact_by_id.setdefault(fact.fact_id, fact)

        for from_ids, to_ids in links:
            for footnote_id in to_ids:
                key = keys[footnote_id]
                for fact_id in from_ids:
                    self.footnotes[key].related_fact_ids.append(fact_id)
                    self._attach_footnote_to_fact(fact_id, key, first_fact_by_id)

    def _footnote_storage_key(self, label: str) -> str:
        """
        The key a footnote resource is stored under.

        Labels are unique within their own extended link, not across the
        document, so a label already taken by an earlier link is suffixed. The
        overwhelmingly common case is one link and no collision, where the key
        stays exactly the label.
        """
        if label not in self.footnotes:
            return label

        suffix = 2
        while f"{label}#{suffix}" in self.footnotes:
            suffix += 1
        return f"{label}#{suffix}"

    def _attach_footnote_to_fact(self, fact_id: str, footnote_key: str,
                               first_fact_by_id: Dict[Optional[str], Fact]) -> None:
        """Record the footnote on the fact it annotates."""
        fact = first_fact_by_id.get(fact_id)
        if fact is not None and footnote_key not in fact.footnotes:
            fact.footnotes.append(footnote_key)

    def _footnote_text(self, footnote_elem) -> str:
        """
        The full text of a footnote resource, in document order.

        Reading only descendant `<div>`s dropped direct-child and sibling text
        and, because `findall('.//div')` returns nested divs alongside their
        ancestors while `itertext()` already descends, emitted nested text
        twice. One ordered walk visits every character exactly once, inserting a
        break after a block so the last word of one does not glue to the first
        word of the next.
        """
        parts: List[str] = []
        collect_footnote_text(footnote_elem, parts)
        return normalize_footnote_text(parts)

    def _max_instant_context_date(self) -> Optional[date]:
        """The latest instant among all contexts, whatever the fact in it.

        Usually the cover's share-count date, after the period end: Apple's
        FY2023 10-K reports to 2023-09-30 and counts shares on 2023-10-20.
        Until GH #1208 this was ``reporting_end_date``.
        """
        latest = None
        for ctx in self.contexts.values():
            period = getattr(ctx, 'period', {})
            if period.get('type') != 'instant':
                continue
            instant = _parse_iso_date(period.get('instant'))
            if instant is not None and (latest is None or instant > latest):
                latest = instant
        return latest


    def _is_co_registrant_fact(self, fact: Fact) -> bool:
        """Whether a fact's context names another legal entity on an entity axis (GH #1420, #1710)."""
        context = self.contexts.get(fact.context_ref)
        return context is not None and any(axis in context.dimensions for axis in _ENTITY_AXES)

    def _trading_symbols(self) -> List[Dict[str, Optional[str]]]:
        """Every dei:TradingSymbol the filer reports, in instance document order.

        A cover lists one symbol per registered security, each in a context
        whose class-of-stock member names the security: JPMorgan's FY2023 10-K
        lists ten, from JPM (common stock) to AMJB (an ETN guarantee). Each
        entry is ``{'symbol', 'class_of_stock', 'context_ref'}``, where
        ``class_of_stock`` is that member's QName, or None when the context has
        none.

        A co-registrant's symbols list another registrant's securities, and
        are used only when the filer reports none, the same rule entity_info
        applies to every DEI concept (GH #1420). A blank symbol is skipped.
        The first entry is ``entity_info['ticker']`` (GH #1252).
        """
        own: List[Dict[str, Optional[str]]] = []
        co_registrants: List[Dict[str, Optional[str]]] = []
        for fact in self.dei_facts_in_document_order:
            if _dei_concept(fact.element_id) != 'TradingSymbol' or not fact.value:
                continue
            context = self.contexts.get(fact.context_ref)
            dimensions = context.dimensions if context is not None else {}
            entry = {
                'symbol': fact.value,
                'class_of_stock': next((dimensions[axis] for axis in _CLASS_OF_STOCK_AXES if axis in dimensions), None),
                'context_ref': fact.context_ref,
            }
            (co_registrants if self._is_co_registrant_fact(fact) else own).append(entry)
        return own or co_registrants

    def _extract_entity_info(self) -> None:
        """Extract entity information from contexts and DEI facts."""
        try:
            # Extract CIK/identifier from first context
            identifier = None
            if self.contexts:
                first = next(iter(self.contexts.values()))
                ident = first.entity.get('identifier')
                if ident and ident.isdigit():
                    identifier = ident.lstrip('0')

            # Collect all DEI facts into a dict: concept -> Fact.
            #
            # A fact whose context has a dei:LegalEntityAxis member describes
            # another legal entity: in a combined filing, a co-registrant. The
            # filer's own cover facts carry no such member, so they win, and a
            # co-registrant's fact is used only for a concept the filer does not
            # report. Keeping whichever fact came last named Duke Energy's
            # combined 10-K after Piedmont Natural Gas, the last of its seven
            # co-registrants, beside Duke Energy's own CIK (GH #1420).
            # Lamar's combined 10-Q puts its co-registrant on
            # srt:ConsolidatedEntitiesAxis instead, so both entity axes count
            # (GH #1710). A class-of-stock member alone does not: it qualifies
            # the filer's own securities.
            self.dei_facts: Dict[str, Fact] = {}
            co_registrant_facts: Dict[str, Fact] = {}
            for fact in self.facts.values():
                concept = _dei_concept(fact.element_id)
                if concept is None:
                    continue
                if self._is_co_registrant_fact(fact):
                    co_registrant_facts[concept] = fact
                else:
                    self.dei_facts[concept] = fact
            for concept, fact in co_registrant_facts.items():
                self.dei_facts.setdefault(concept, fact)

            # Helper: get the first available DEI fact value
            def get_dei(*names):
                for n in names:
                    f = self.dei_facts.get(n)
                    if f:
                        return f.value
                return None

            # The first of the filer's own symbols, in document order (GH #1252)
            trading_symbols = self._trading_symbols()

            # Build entity_info preserving existing keys
            self.entity_info.update({
                'entity_name':             get_dei('EntityRegistrantName'),
                'ticker': trading_symbols[0]['symbol'] if trading_symbols else None,
                'trading_symbols': trading_symbols,
                'identifier':              identifier,
                'document_type':           get_dei('DocumentType'),
                # The period the document reports on, as a date (GH #1208)
                'reporting_end_date': _parse_iso_date(get_dei('DocumentPeriodEndDate')),
                'max_instant_context_date': self._max_instant_context_date(),
                'document_period_end_date':get_dei('DocumentPeriodEndDate'),
                'fiscal_year':             get_dei('DocumentFiscalYearFocus','FiscalYearFocus','FiscalYear'),
                'fiscal_period':           get_dei('DocumentFiscalPeriodFocus','FiscalPeriodFocus'),
                'fiscal_year_end_month':   None,
                'fiscal_year_end_day':     None,
                'annual_report':           False,
                'quarterly_report':        False,
                'amendment':               False,
            })

            # Parse fiscal year end date into month/day
            fye = get_dei('CurrentFiscalYearEndDate','FiscalYearEnd')
            if fye:
                try:
                    s = fye
                    if s.startswith('--'):
                        s = s[2:]
                    if '-' in s:
                        m, d = s.split('-', 1)
                        if m.isdigit() and d.isdigit():
                            self.entity_info['fiscal_year_end_month'] = int(m)
                            self.entity_info['fiscal_year_end_day'] = int(d)
                except Exception:
                    pass

            # Flags based on document_type. An amended annual report is still
            # an annual report, so the suffix is stripped before classifying
            # rather than compared away (GH #1226).
            dt_val = self.entity_info['document_type'] or ''
            self.entity_info['annual_report']    = is_annual_document_type(dt_val)
            self.entity_info['quarterly_report'] = is_quarterly_document_type(dt_val)
            self.entity_info['amendment']        = is_amendment_document_type(dt_val)

            log.debug(f"Entity info: {self.entity_info}")
        except Exception as e:
            log.warning(f"Warning: Error extracting entity info: {str(e)}")

    def _build_reporting_periods(self) -> None:
        """Build reporting periods from contexts."""
        try:
            # Clear existing periods
            self.reporting_periods.clear()
            self.context_period_map.clear()

            # Collect unique periods from contexts
            instant_periods = {}
            duration_periods = {}

            for context_id, context in self.contexts.items():
                if 'period' in context.model_dump() and 'type' in context.period:
                    period_type = context.period.get('type')

                    if period_type == 'instant':
                        date_str = context.period.get('instant')
                        if date_str:
                            if date_str not in instant_periods:
                                instant_periods[date_str] = []

                            # Add context ID to this period
                            instant_periods[date_str].append(context_id)

                            # Map context to period key
                            period_key = f"instant_{date_str}"
                            self.context_period_map[context_id] = period_key

                    elif period_type == 'duration':
                        start_date = context.period.get('startDate')
                        end_date = context.period.get('endDate')
                        if start_date and end_date:
                            duration_key = f"{start_date}_{end_date}"
                            if duration_key not in duration_periods:
                                duration_periods[duration_key] = []

                            # Add context ID to this period
                            duration_periods[duration_key].append(context_id)

                            # Map context to period key
                            period_key = f"duration_{start_date}_{end_date}"
                            self.context_period_map[context_id] = period_key

            # Process instant periods
            for date_str, context_ids in instant_periods.items():
                try:
                    date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()
                    formatted_date = date_obj.strftime('%B %d, %Y')

                    period = {
                        'type': 'instant',
                        'date': date_str,
                        'date_obj': date_obj,
                        'label': formatted_date,
                        'context_ids': context_ids,
                        'key': f"instant_{date_str}"
                    }
                    self.reporting_periods.append(period)
                except (ValueError, TypeError):
                    # Skip invalid dates
                    continue

            # Process duration periods
            for period_key, context_ids in duration_periods.items():
                start_date, end_date = period_key.split('_')
                try:
                    start_obj = datetime.strptime(start_date, '%Y-%m-%d').date()
                    end_obj = datetime.strptime(end_date, '%Y-%m-%d').date()
                    formatted_start = start_obj.strftime('%B %d, %Y')
                    formatted_end = end_obj.strftime('%B %d, %Y')

                    # Both endpoints belong to the period: a date-only endDate
                    # runs to 24:00 on that day (issue #1247).
                    days = duration_days(start_obj, end_obj)

                    # Determine period type based on duration
                    period_description = classify_duration(days)

                    period = {
                        'type': 'duration',
                        'start_date': start_date,
                        'end_date': end_date,
                        'start_obj': start_obj,
                        'end_obj': end_obj,
                        'days': days,
                        'period_type': period_description,
                        'label': f"{period_description}: {formatted_start} to {formatted_end}",
                        'context_ids': context_ids,
                        'key': f"duration_{start_date}_{end_date}"
                    }
                    self.reporting_periods.append(period)
                except (ValueError, TypeError):
                    # Skip invalid dates
                    continue

            # Sort periods by date (most recent first)
            self.reporting_periods.sort(key=lambda p: p['date_obj'] if p['type'] == 'instant' else p['end_obj'], reverse=True)

            # Enrich periods with fiscal year and fiscal period info
            self._enrich_periods_with_fiscal_info()

            # Debug printout to verify periods are extracted
            if len(self.reporting_periods) > 0:
                log.debug(f"Found {len(self.reporting_periods)} reporting periods.")
                log.debug(f"First period: {self.reporting_periods[0]['label']}")
            else:
                log.debug("Warning: No reporting periods found!")

            # Debug context period map
            log.debug(f"Context period map has {len(self.context_period_map)} entries.")

        except Exception as e:
            # Log error but don't fail
            log.debug(f"Warning: Error building reporting periods: {str(e)}")
            self.reporting_periods.clear()

    def _enrich_periods_with_fiscal_info(self):
        """Add fiscal_year and fiscal_period fields to reporting periods.

        Derives fiscal year and period (FY, Q1-Q4) from period dates
        and the entity's fiscal year end information.
        """
        fy_end_month = self.entity_info.get('fiscal_year_end_month')
        fy_end_day = self.entity_info.get('fiscal_year_end_day')

        if fy_end_month is None or fy_end_day is None:
            # Default to calendar year (Dec 31) if not available
            fy_end_month = 12
            fy_end_day = 31

        for period in self.reporting_periods:
            if period['type'] == 'duration':
                end_obj = period['end_obj']
                days = period['days']

                period['fiscal_year'] = _fiscal_year_for_date(end_obj, fy_end_month, fy_end_day)

                # Classify fiscal period from duration length
                if 350 <= days <= 380:
                    period['fiscal_period'] = 'FY'
                elif 260 <= days <= 290:
                    period['fiscal_period'] = 'YTD9'  # 9-month YTD (Q3 10-Q)
                elif 170 <= days <= 200:
                    period['fiscal_period'] = 'YTD6'  # 6-month YTD (Q2 10-Q)
                elif 85 <= days <= 95:
                    period['fiscal_period'] = _quarter_for_date(end_obj, fy_end_month)

            elif period['type'] == 'instant':
                date_obj = period['date_obj']
                period['fiscal_year'] = _fiscal_year_for_date(date_obj, fy_end_month, fy_end_day)
                fiscal_period = _fiscal_period_for_instant(date_obj, fy_end_month, fy_end_day)
                if fiscal_period:
                    period['fiscal_period'] = fiscal_period


def _fiscal_year_for_date(d, fy_end_month: int, fy_end_day: int) -> int:
    """Determine the fiscal year a date belongs to.

    The fiscal year is named by the calendar year in which it ends: AAPL's year
    ending September 2024 is FY2024, and a date in December 2024 is in FY2025.

    Only the year-end month is compared, never the day. A 52/53-week filer's
    year-end day moves every year (AAPL: 09-26, 09-27, 09-28), so comparing it
    against this filing's day pushed a prior year that closed a day later into
    the next fiscal year (GH #1802). A year-end in the first week of a month
    (SFM ``--01-02``) is the previous month's year drifting over, so it is
    treated as that month. The rule is shared with EntityFacts.
    """
    return calculate_fiscal_year_for_label(d, fiscal_year_end_month(fy_end_month, fy_end_day))

def _fiscal_period_for_instant(d, fy_end_month: int, fy_end_day: int) -> Optional[str]:
    """The fiscal period a balance-sheet date closes, or None if it closes none.

    A date on the fiscal year end is 'FY', so a 10-K balance sheet matches its
    income statement; a date on another quarter end is that quarter. Any other
    date (a cover-page share count, a debt issue date) is not a period end and
    gets None (GH #1897). A date in the first week of a month is the previous
    month's 52/53-week end drifting over, as in _quarter_for_date.
    """
    month, day = d.month, d.day
    if day <= 7:
        month = 12 if month == 1 else month - 1
    elif day < 24:
        return None
    offset = (month - fiscal_year_end_month(fy_end_month, fy_end_day)) % 12
    if offset % 3:
        return None
    return 'FY' if offset == 0 else f"Q{offset // 3}"


def _quarter_for_date(end_date, fy_end_month: int) -> str:
    """Determine the fiscal quarter (Q1-Q4) for a quarterly period end date.

    Quarters are counted from the start of the fiscal year.
    For AAPL (FY end Sep): Q1=Oct-Dec, Q2=Jan-Mar, Q3=Apr-Jun, Q4=Jul-Sep.

    52/53-week filers (JNJ, PFE, AAPL, COST, etc.) pin quarter ends to a
    weekday (e.g. Sunday nearest Jun 30), so the end_date can drift into the
    first few days of the following calendar month — e.g. JNJ Q2 2023 ended
    2023-07-02. A first-of-month classification puts those facts in the wrong
    quarter (GH #816). Normalize by treating end dates in the first week of a
    month as belonging to the previous month for quarter classification.
    """
    classification_month = end_date.month
    if end_date.day <= 7:
        classification_month = 12 if classification_month == 1 else classification_month - 1
    month_offset = (classification_month - fy_end_month - 1) % 12
    quarter = (month_offset // 3) + 1
    return f"Q{quarter}"
