"""
Advanced table processing strategy.
"""

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import List, Optional, Tuple

from lxml.html import HtmlElement

from edgar.documents.config import ParserConfig
from edgar.documents.strategies.style_parser import StyleParser
from edgar.documents.strategies.xbrl_extraction import _IX_CLARK_PREFIX, XBRLExtractor
from edgar.documents.table_nodes import Cell, Row, TableNode
from edgar.documents.types import TableType

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _HeaderGeometry:
    """Source rows for grouped Markdown, separate from public table exports."""
    headers: List[List[Cell]]
    source_rows: tuple
    groups: tuple


def _text_content(elem) -> str:
    """Extract text content from an lxml element, compatible with both
    lxml.html.HtmlElement and lxml.etree._Element (from iterparse)."""
    if hasattr(elem, 'text_content'):
        return elem.text_content()
    # Manual extraction for raw etree elements
    parts = []
    if elem.text:
        parts.append(elem.text)
    for child in elem.iter():
        if child is not elem and child.text:
            parts.append(child.text)
        if child.tail:
            parts.append(child.tail)
    return ''.join(parts)


_CELL_FACT_TAGS = (
    *(f"ix:{tag}" for tag in XBRLExtractor.FACT_TAGS),
    f"{_IX_CLARK_PREFIX}nonFraction",
    f"{_IX_CLARK_PREFIX}nonNumeric",
    f"{_IX_CLARK_PREFIX}fraction",
)
_INLINE_XBRL_CONTAINERS = (
    "ix:hidden", "ix:header", f"{_IX_CLARK_PREFIX}hidden", f"{_IX_CLARK_PREFIX}header",
)
_CELL_FACT_BOUNDARIES = ("td", "th", "table", *_INLINE_XBRL_CONTAINERS)


def _cell_xbrl_fact_ids(cell: HtmlElement) -> tuple[str, ...]:
    """Keep the IDs of inline facts whose closest cell or boundary is this cell."""
    if not len(cell):
        return ()

    fact_ids = []
    for fact in cell.iterdescendants(*_CELL_FACT_TAGS):
        fact_id = fact.get("id")
        if fact_id and fact_id.strip() and next(fact.iterancestors(*_CELL_FACT_BOUNDARIES), None) is cell:
            fact_ids.append(fact_id)

    if fact_ids and next(cell.iterancestors(*_INLINE_XBRL_CONTAINERS), None) is None:
        return tuple(fact_ids)
    return ()


class TableProcessor:
    """
    Advanced table processing with type detection and structure analysis.
    """

    # Upper bounds on cell spans. Filing HTML is frequently corrupt -- filing
    # 0001193125-06-185884 contains colspan="376967340" -- and an unbounded span
    # is multiplied into an allocation in TableMatrix. The widest tables the SEC
    # publishes are a few hundred columns, and a rowspan can only usefully reach
    # the last row of the table, so these leave several orders of magnitude of
    # headroom over anything legitimate.
    MAX_COLSPAN = 1000
    MAX_ROWSPAN = 10000

    # Tags whose subtrees belong to a nested table rather than to the table,
    # row or cell currently being processed.
    _NESTED_TAGS = frozenset({'table', 'td', 'th'})

    # HTML entities that need replacement
    ENTITY_REPLACEMENTS = {
        '&horbar;': '-----',
        '&mdash;': '-----',
        '&ndash;': '---',
        '&minus;': '-',
        '&hyphen;': '-',
        '&dash;': '-',
        '&nbsp;': ' ',
        '&amp;': '&',
        '&lt;': '<',
        '&gt;': '>',
        '&quot;': '"',
        '&apos;': "'",
        '&#8202;': ' ',
        '&#8203;': '',
        '&#x2014;': '-----',
        '&#x2013;': '---',
        '&#x2212;': '-',
    }

    # Financial keywords for table type detection
    FINANCIAL_KEYWORDS = {
        'revenue', 'income', 'expense', 'asset', 'liability',
        'cash', 'equity', 'profit', 'loss', 'margin',
        'earnings', 'cost', 'sales', 'operating', 'net',
        'gross', 'total', 'balance', 'statement', 'consolidated',
        'provision', 'tax', 'taxes', 'compensation', 'stock',
        'share', 'shares', 'rsu', 'option', 'grant', 'vest'
    }

    # Metrics keywords
    METRICS_KEYWORDS = {
        'ratio', 'percentage', 'percent', '%', 'rate',
        'growth', 'change', 'increase', 'decrease',
        'average', 'median', 'total', 'count', 'number'
    }

    def __init__(self, config: ParserConfig):
        """Initialize table processor."""
        self.config = config
        self.style_parser = StyleParser()

    def process(self, element: HtmlElement) -> TableNode:
        """
        Process table element into TableNode.

        Args:
            element: HTML table element

        Returns:
            Processed TableNode
        """
        # Extract table metadata
        table_id = element.get('id')
        table_class = element.get('class', '').split()
        table_style = self.style_parser.parse(element.get('style', ''))

        # Create table node
        table = TableNode(style=table_style)

        # Set config for rendering decisions
        table._config = self.config

        # Add metadata
        if table_id:
            table.set_metadata('id', table_id)
        if table_class:
            table.set_metadata('classes', table_class)

        # Extract caption
        caption_elem = self._own_section(element, 'caption')
        if caption_elem is not None:
            table.caption = self._extract_text(caption_elem)

        # Extract summary
        summary = element.get('summary')
        if summary:
            table.summary = summary

        # Process table structure
        self._process_table_structure(element, table)

        # Detect table type if configured
        if self.config.detect_table_types:
            table.table_type = self._detect_table_type(table)

        # Extract relationships if configured
        if self.config.extract_table_relationships:
            self._extract_relationships(table)

        return table

    @classmethod
    def _own_rows(cls, container: HtmlElement) -> List[HtmlElement]:
        """
        Rows belonging to `container` itself.

        A descendant scan (``.//tr``) also returns the rows of tables nested
        inside this table's cells, which makes every ancestor reprocess them and
        duplicates their cells into the outer table. Descend through wrappers
        (thead/tbody/tfoot, and whatever malformed markup lxml leaves in place)
        but stop at nested tables and at cell boundaries.
        """
        rows = []
        for child in container:
            tag = child.tag
            if not isinstance(tag, str):
                continue  # comments and processing instructions
            tag = tag.lower()
            if tag == 'tr':
                rows.append(child)
            elif tag not in cls._NESTED_TAGS:
                rows.extend(cls._own_rows(child))
        return rows

    @classmethod
    def _own_cells(cls, container: HtmlElement) -> List[HtmlElement]:
        """Cells belonging to the row `container`, excluding nested tables' cells."""
        cells = []
        for child in container:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            tag = tag.lower()
            if tag in ('td', 'th'):
                cells.append(child)
            elif tag not in ('table', 'tr'):
                cells.extend(cls._own_cells(child))
        return cells

    @staticmethod
    def _cell_span(cell: HtmlElement) -> int:
        """Columns one cell covers: its colspan, or 1."""
        span = (cell.get('colspan') or '1').strip()
        return int(span) if span.isdigit() else 1

    @classmethod
    def _own_section(cls, container: HtmlElement, name: str) -> Optional[HtmlElement]:
        """First `name` element belonging to `container`, ignoring nested tables."""
        for child in container:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            tag = tag.lower()
            if tag == name:
                return child
            if tag not in cls._NESTED_TAGS and tag != 'tr':
                found = cls._own_section(child, name)
                if found is not None:
                    return found
        return None

    def _process_table_structure(self, element: HtmlElement, table: TableNode):
        """Process table structure (thead, tbody, tfoot)."""
        physical_header_rows = []

        def remember_row(tr, cells, is_header):
            group = tr.getparent()
            while group is not element and group is not None and group.tag not in ('thead', 'tbody', 'tfoot'):
                group = group.getparent()
            physical_header_rows.append((group, tuple(cells), is_header and bool(cells)))

        # Process thead
        thead = self._own_section(element, 'thead')
        # Identity, not id(). lxml materializes element proxies on demand and frees them
        # when the last reference goes; CPython then reuses the freed address, so an id()
        # taken from a dead thead proxy can be handed to a tbody row, which is skipped as
        # "already processed" and silently vanishes from the table. Holding the rows in a
        # list and comparing with `is` removes the hazard by construction rather than by
        # keeping refs alive and hoping. theads are a handful of rows, so the linear scan
        # costs nothing. The same trap is documented at
        # edgar/documents/utils/toc_analyzer.py, above `seen_row_ids` (bead edgartools-gf6v).
        thead_rows = list(self._own_rows(thead)) if thead is not None else []
        for tr in thead_rows:
            cells = self._process_row(tr, is_header=True)
            remember_row(tr, cells, True)
            if cells:
                table.headers.append(cells)

        # Process tbody (or direct rows)
        tbody = self._own_section(element, 'tbody')
        rows_container = tbody if tbody is not None else element
        # Without a tbody the rows container is the table itself, which also holds
        # the tfoot rows; they belong to table.footer only (edgartools-niru).
        tfoot = self._own_section(element, 'tfoot')
        tfoot_rows = list(self._own_rows(tfoot)) if tfoot is not None else []

        # Track if we've seen headers and data rows
        headers_found = bool(table.headers)
        consecutive_header_rows = 0
        data_rows_started = False
        # Set when a title row above the column labels became the caption (#1485)
        under_title = False

        ordered_rows = self._own_rows(rows_container)
        for row_index, tr in enumerate(ordered_rows):
            # Skip if already processed in thead (identity, never id() - see above)
            if any(tr is head_row for head_row in thead_rows):
                continue
            if any(tr is foot_row for foot_row in tfoot_rows):
                continue

            # Check if this might be a header row
            is_header_row = False

            # Continue checking for headers if:
            # 1. We haven't found any headers yet, OR
            # 2. We've found headers but haven't seen data rows yet (multi-row headers)
            if not data_rows_started and not self._is_report_fact_row(tr):
                is_header_row = self._is_header_row(tr)

                # Additional check for multi-row headers in financial tables
                # If the previous row was a header and this row has years or units,
                # it's likely part of the header
                if headers_found and not is_header_row:
                    row_text = _text_content(tr).strip()
                    # Check for units like "(in millions)" or "(in thousands)"
                    if '(in millions)' in row_text or '(in thousands)' in row_text or '(in billions)' in row_text:
                        is_header_row = True
                    # Check for year rows that follow "Year Ended" headers
                    elif len(table.headers) > 0:
                        last_header_text = ' '.join(cell.text() for cell in table.headers[-1])
                        if 'year ended' in last_header_text.lower() or 'years ended' in last_header_text.lower():
                            # Check if this row has years
                            year_pattern = r'\b(19\d{2}|20\d{2})\b'
                            years_found = re.findall(year_pattern, row_text)
                            if years_found:
                                is_header_row = True

                # A title over the column headers (#1485): JPMorgan's "Loan
                # modifications" above its period and metric rows, Goldman's "As of"
                # above "June 2025 | December 2024". Left as a body row it ended header
                # detection (JPMorgan lost both header rows), and once that was relaxed
                # it rendered below the headers it labels. It becomes the table's
                # caption: printed above the table, and kept out of the header so it
                # does not become part of every column name.
                # Only before any header: under a header, a lone spanning row is a
                # group label of the body ("U.S. unemployment rate" under Goldman's
                # "As of June 2025"). Nor after a body row with content, which the
                # caption would otherwise move below.
                if (not is_header_row and not headers_found
                        and not any(c.text().strip() for row in table.rows for c in row.cells)
                        and self._is_title_over_headers(tr, ordered_rows, row_index)):
                    if self._title_is_caption(tr, ordered_rows, row_index):
                        title_cell = next(c for c in self._own_cells(tr) if _text_content(c).strip())
                        title = ' '.join(self._extract_text(title_cell).split())
                        table.caption = f"{table.caption}\n{title}" if table.caption else title
                        under_title = True
                        continue
                    # A title over only some of the labelled columns heads those columns:
                    # it stays a header row, so the labels below keep their header (#2195).
                    under_title = True
                    is_header_row = True
                # _is_header_row also accepts data rows whose amounts are blank or
                # figures ("Long-Term Notes Payable | $ | $ | $"), which did no harm
                # while the title row ended detection before reaching them. Under a
                # title only rows of labels join the header (the contractual
                # obligations table of 20-F 0001144204-10-017467).
                if under_title and is_header_row and self._row_has_amount_marks(tr):
                    is_header_row = False

            cells = self._process_row(tr, is_header=is_header_row)
            if not data_rows_started:
                remember_row(tr, cells, is_header_row)
            if cells:
                if is_header_row:
                    table.headers.append(cells)
                    headers_found = True
                    consecutive_header_rows += 1
                else:
                    # Only mark data_rows_started if this row has actual content
                    # Empty rows at the beginning shouldn't stop header detection
                    row = Row(cells=cells, is_header=False)
                    table.rows.append(row)

                    # Check if row has significant content that indicates data rows have started
                    # But be smart about it - descriptive rows like "(in millions)" or pure spacing
                    # shouldn't stop header detection
                    has_content = any(cell.text().strip() for cell in cells)
                    if has_content:
                        # Get the row text for smarter analysis
                        row_text = ' '.join(cell.text().strip() for cell in cells).strip()
                        row_text_lower = row_text.lower()

                        # Don't consider this as "data started" if it's likely a header-related row
                        is_header_related = (
                            # Unit descriptions
                            '(in millions)' in row_text_lower or
                            '(in thousands)' in row_text_lower or
                            '(in billions)' in row_text_lower or
                            'except per share' in row_text_lower or
                            # Financial period descriptions
                            'year ended' in row_text_lower or
                            'months ended' in row_text_lower or
                            # Mostly just spacing/formatting
                            len(row_text.strip()) < 5 or
                            # Contains years (might be misclassified header)
                            bool(re.search(r'\b(19\d{2}|20\d{2})\b', row_text))
                        )

                        # Only mark data_rows_started if this seems like actual data, not header-related.
                        # Under a title the header is the rows directly below it: a later
                        # header row would render above this one and reorder the table.
                        if not is_header_related or under_title:
                            data_rows_started = True

                    consecutive_header_rows = 0

        if len(table.headers) >= 2:
            groups = []
            pending_rows = []
            last_header = -1
            previous_group = None
            for group, cells, is_header in physical_header_rows:
                # Physical rows between detected headers still occupy the
                # source grid. Rowspans cannot cross an HTML row-group boundary.
                if group is not previous_group:
                    if last_header >= 0:
                        groups.append(tuple(pending_rows[:last_header + 1]))
                    pending_rows = []
                    last_header = -1
                previous_group = group
                pending_rows.append((cells, is_header))
                if is_header:
                    last_header = len(pending_rows) - 1
            if last_header >= 0:
                groups.append(tuple(pending_rows[:last_header + 1]))
            # Freeze row sequences, retaining Cell references so content edits
            # remain visible. Rich may append padding to the public row lists.
            table._header_geometry = _HeaderGeometry(
                table.headers, tuple((row, tuple(row)) for row in table.headers), tuple(groups)
            )

        # Process tfoot
        for tr in tfoot_rows:
            cells = self._process_row(tr, is_header=False)
            if cells:
                table.footer.append(Row(cells=cells, is_header=False))

    def _process_row(self, tr: HtmlElement, is_header: bool) -> List[Cell]:
        """Process table row into cells."""
        cells = []

        # Cells in document order: a row like <th>A</th><td>B</td> is [A, B]
        # (edgartools-j99a; the old td-then-th order made it [B, A]).
        own_cells = self._own_cells(tr)
        visible_cells = [c for c in own_cells if not self._is_hidden_spacer(c)]
        # A row made only of hidden spacers keeps them: emptying it would drop the
        # row, which the matrix's leading-row heuristics count.
        if visible_cells:
            own_cells = visible_cells
        for cell_elem in own_cells:
            cell = self._process_cell(cell_elem, is_header or cell_elem.tag == 'th')
            if cell:
                cells.append(cell)

        return cells

    @classmethod
    def _is_report_fact_row(cls, tr: HtmlElement) -> bool:
        """
        True for a body row of an SEC XBRL viewer report (R1.htm, R2.htm, ...).

        The viewer renders every header row with ``th`` cells and every fact row
        with a ``td class="pl"`` label cell. Fact rows such as "Document Period End
        Date | Mar. 29, 2025" read like period headers to the generic heuristics,
        which moved Apple's cover-page facts into ``table.headers`` (GH #1477).
        The markup states the row's role, so a row that carries a value is a body
        row. Label-only abstract rows ("[Line Items]", "[Roll Forward]") are left
        to the generic heuristics as before.
        """
        own_cells = cls._own_cells(tr)
        if not own_cells:
            return False
        first = own_cells[0]
        if first.tag != 'td' or 'pl' not in (first.get('class') or '').split():
            return False
        return any(_text_content(cell).replace('\xa0', ' ').strip() for cell in own_cells[1:])

    _DISPLAY_NONE = re.compile(r'(?:^|;)\s*display\s*:\s*none\s*(?:!important\s*)?(?:;|$)', re.IGNORECASE)

    @classmethod
    def _is_hidden_spacer(cls, elem: HtmlElement) -> bool:
        """
        True for an empty cell whose inline style is ``display:none``.

        Browsers give such a cell no grid slot, but its colspan still counted
        here, so rows carrying them (Workiva emits trailing colspan-3 spacers on
        every non-header row) were wider than the header and their values were
        shifted under the wrong period (GH #1847, JPM overhead ratios).
        ``visibility:hidden`` keeps its layout slot and is not matched. A hidden
        cell that holds text is kept, so no filed content is dropped.
        """
        style = elem.get('style')
        if not style or not cls._DISPLAY_NONE.search(style):
            return False
        return not _text_content(elem).replace('\xa0', ' ').strip()

    def _process_cell(self, elem: HtmlElement, is_header: bool) -> Optional[Cell]:
        """Process table cell."""
        # Extract cell properties
        # Handle empty string attributes (colspan="" or rowspan="")
        colspan_str = elem.get('colspan', '1').strip()
        rowspan_str = elem.get('rowspan', '1').strip()
        colspan = int(colspan_str) if colspan_str and colspan_str.isdigit() else 1
        rowspan = int(rowspan_str) if rowspan_str and rowspan_str.isdigit() else 1

        # Clamp corrupt spans. Debug level only: this fires on garbage attributes
        # that appear in real filings, and must stay quiet during bulk processing.
        if colspan > self.MAX_COLSPAN:
            logger.debug("Clamping colspan %d to %d", colspan, self.MAX_COLSPAN)
            colspan = self.MAX_COLSPAN
        if rowspan > self.MAX_ROWSPAN:
            logger.debug("Clamping rowspan %d to %d", rowspan, self.MAX_ROWSPAN)
            rowspan = self.MAX_ROWSPAN

        align = elem.get('align')

        # Extract style
        style = self.style_parser.parse(elem.get('style', ''))
        if style.text_align:
            align = style.text_align

        # Extract content
        content = self._extract_cell_content(elem)

        # Create cell
        cell = Cell(
            content=content,
            colspan=colspan,
            rowspan=rowspan,
            is_header=is_header,
            align=align,
            xbrl_fact_ids=_cell_xbrl_fact_ids(elem),
        )

        return cell

    def _extract_cell_content(self, elem: HtmlElement) -> str:
        """Extract and clean cell content."""
        # Check for nested structure
        divs = elem.findall('.//div')
        if divs and len(divs) > 1:
            # Multiple divs - likely multi-line content, one line per block.
            # Taken from the whole cell, not div by div: collecting only the
            # divs' text dropped whatever sat outside them -- Netflix's
            # "<td><span>Derivatives not designated as hedging instruments:</span>
            # <div></div><div></div></td>" rendered as an empty label -- and
            # doubled the text of nested divs (edgartools-wzgu).
            text = self._extract_text(elem)
            return '\n'.join(line for line in text.split('\n') if line)

        # Handle line breaks
        for br in elem.findall('.//br'):
            br.tail = '\n' + (br.tail or '')

        # Extract text
        text = self._extract_text(elem)

        return text

    # Elements that start a new line of text. Everything else (a, span, b, i,
    # font, sup, ...) is inline and contributes no separator.
    _BLOCK_TAGS = frozenset({
        'address', 'article', 'aside', 'blockquote', 'br', 'caption', 'div',
        'dd', 'dl', 'dt', 'fieldset', 'figcaption', 'figure', 'footer', 'form',
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'hr', 'li', 'main', 'nav',
        'ol', 'p', 'pre', 'section', 'table', 'td', 'th', 'tr', 'ul',
    })

    @classmethod
    def _fragments_with_block_breaks(cls, elem: HtmlElement) -> List[str]:
        """Text fragments, with a newline marker at every block boundary.

        Downstream normalisation collapses runs of whitespace, so emitting a
        marker on both entering and leaving a block is safe and keeps the rule
        simple: separation comes from the document structure, never from
        guessing at a fragment boundary.
        """
        parts: List[str] = []

        def walk(node) -> None:
            tag = node.tag
            is_block = isinstance(tag, str) and tag.lower() in cls._BLOCK_TAGS
            if is_block:
                parts.append('\n')
            # A comment's .text is the comment, not cell text: TOC sections
            # render tables from the original HTML, comments included, and
            # Word-converted filings wrap each page number in field-code
            # comments ("Field: Sequence; Type: Arabic; Name: PageNo").
            if node.text and isinstance(tag, str):
                parts.append(node.text)
            for child in node:
                walk(child)
                if child.tail:
                    parts.append(child.tail)
            if is_block:
                parts.append('\n')

        walk(elem)
        return [p for p in parts if p]

    def _extract_text(self, elem: HtmlElement) -> str:
        """Extract and clean text from element."""
        # Fragments, with a marker wherever a BLOCK boundary separates them.
        #
        # The rule that matters is which boundaries imply whitespace. A block
        # boundary does: <div>Exhibit</div><div>Number</div> is two words. An
        # inline one does not: markup inside a run of text is invisible to the
        # reader, so <a>10.1</a><a>0</a> is the single token 10.10 -- which is
        # exactly how ABBV's exhibit index numbers its exhibits, each split
        # across two <a> tags with no whitespace between them.
        #
        # This used to insert a space between ANY two adjacent fragments unless
        # one already carried whitespace, which fabricated "10.1 0" and made
        # every such exhibit number unfindable (edgartools-2vzk). Separating on
        # block boundaries only fixes that without regressing the word-gluing
        # this function was written to avoid -- the opposite failure, and the one
        # a bare text_content() would reintroduce.
        text_parts = self._fragments_with_block_breaks(elem)

        if not text_parts:
            return ''

        # Concatenated verbatim: the separators are already in text_parts, as
        # newline markers at block boundaries. Nothing is inserted here, so an
        # inline split cannot invent whitespace that the source did not have.
        text = ''.join(text_parts)

        # Replace entities
        for entity, replacement in self.ENTITY_REPLACEMENTS.items():
            text = text.replace(entity, replacement)

        # Clean whitespace
        text = text.strip()

        # Normalize internal whitespace but preserve line breaks
        lines = text.split('\n')
        cleaned_lines = []
        for line in lines:
            # Collapse multiple spaces to single space
            line = ' '.join(line.split())
            cleaned_lines.append(line)

        return '\n'.join(cleaned_lines)

    @staticmethod
    @lru_cache(maxsize=1)
    def _get_period_header_pattern():
        """
        Compile comprehensive regex for financial period headers.
        Adapted from old parser's proven patterns.

        Returns:
            Compiled regex pattern matching financial period headers
        """
        # Base components
        periods = r'(?:three|six|nine|twelve|[1-4]|first|second|third|fourth)'
        timeframes = r'(?:month|quarter|year|week)'
        ended_variants = r'(?:ended|ending|end|period)'
        as_of_variants = r'(?:as\s+of|at|as\s+at)'

        # Date pattern
        months = r'(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)'
        day = r'\d{1,2}'
        year = r'(?:19|20)\d{2}'
        date = f'{months}\\s*\\.?\\s*{day}\\s*,?\\s*{year}'

        # Combined patterns
        patterns = [
            # Standard period headers
            f'{periods}\\s+{timeframes}\\s+{ended_variants}(?:\\s+{date})?',
            f'(?:fiscal\\s+)?{timeframes}\\s+{ended_variants}',
            f'{timeframes}\\s+{ended_variants}(?:\\s+{date})?',

            # Balance sheet date headers
            f'{as_of_variants}\\s+{date}',

            # Multiple date sequences
            f'{date}(?:\\s*(?:and|,)\\s*{date})*',

            # Single dates
            f'(?:{ended_variants}\\s+)?{date}'
        ]

        pattern = '|'.join(f'(?:{p})' for p in patterns)
        return re.compile(pattern, re.IGNORECASE)

    # A column header is a label, not a sentence. Genuine header cells in the
    # fixture corpus sit well under this: median 24 characters, 75th percentile
    # 54, and even a wide "Three Months Ended June 30, 2025 and 2024" is ~42.
    # Prose cells are an order of magnitude longer, so the threshold sits in an
    # empty band rather than near either population.
    PROSE_CELL_CHARS = 100

    @staticmethod
    def _has_prose_cell(cells: List[HtmlElement]) -> bool:
        """Does any cell hold a sentence rather than a label?

        Used to veto ONE header signal: a bare date appearing anywhere in the
        row. That signal exists to catch period columns like "Three Months Ended
        June 30, 2025", but the pattern also matches a date buried in ordinary
        prose — and SEC exhibit indexes are full of it ("...dated as of June 25,
        2019, between AbbVie Inc. and ..."). Every row of ABBV's exhibit index
        matched, so the whole table was classified as header rows, `rows` came
        back nearly empty, and the markdown renderer combined 30 "header" rows
        into a single line: the exhibit index vanished from the rendered output
        (edgartools-2vzk).

        Deliberately scoped to that one branch. A row with real ``<th>`` tags,
        units notation, or genuine multi-year columns is still a header no matter
        how long its cells are; length only breaks the tie when the sole evidence
        was an incidental date.

        Per-cell rather than per-row, because a wide table's header row is long
        in total while each individual label stays short.
        """
        return any(
            len(_text_content(cell).strip()) > TableProcessor.PROSE_CELL_CHARS
            for cell in cells
        )

    # Everything a cell may hold alongside its digits and still be nothing but
    # figures: currency and percent signs, thousands separators, decimal points,
    # parenthesised negatives, the separators in a range ("25.5% - 30.7%", and
    # the en/em dashes filings use in place of a hyphen), and whitespace.
    _FIGURE_ORNAMENTS = str.maketrans('', '', '$%,.()-–— \t\n ')

    @staticmethod
    def _is_figure_cell(cell_text: str) -> bool:
        """Does this cell hold figures and nothing else?

        Used by the content-type ratio, the last-resort "mostly text means
        header" branch. The ratio only works if a cell full of numbers is
        counted as a number, and the original test -- strip ``$%,()``, then drop
        ``.`` and ``-``, then ``isdigit()`` -- silently failed on any cell
        holding a RANGE, because the space either side of the dash survived and
        ``'255  307'.isdigit()`` is False.

        UnitedHealth's stock-option assumptions table is made almost entirely of
        ranges::

            Expected volatility | 25.5% - 30.7% | 29.7% - 30.6% | 30.6% - 30.8%

        so the row scored 4 text cells against 0 number cells and was classified
        as a header. Three of the table's five rows went that way -- risk-free
        rate, volatility and dividend yield -- while ``Forfeiture rate 5.0%``
        survived, because a single value did pass ``isdigit()``. The rendered
        filing kept the two rows nobody asks about and dropped the three that
        carry the assumptions.

        ``str.isdigit`` is False on the empty string, so a lone ``$`` or an
        em-dash placeholder still counts as text, exactly as before.
        """
        return cell_text.translate(TableProcessor._FIGURE_ORNAMENTS).isdigit()

    def _row_figure_counts(self, tr: HtmlElement, skip_label: bool = False) -> Tuple[int, int]:
        """(figure cells, cells with any text other than ornaments) in the row.

        A lone "$" or "%" in its own column is an ornament of the figure next to
        it, so it is counted as neither. With ``skip_label`` the first cell, the
        row label, is not counted.
        """
        figures = values = 0
        cells = self._own_cells(tr)
        for cell in cells[1:] if skip_label else cells:
            text = _text_content(cell).strip()
            if not text.translate(self._FIGURE_ORNAMENTS):
                continue
            values += 1
            if self._is_figure_cell(text):
                figures += 1
        return figures, values

    _YEAR = re.compile(r'(?:19|20)\d{2}')

    def _row_has_amount_marks(self, tr: HtmlElement) -> bool:
        """True when a cell holds a figure, or a lone "$" or "%" for a blank amount.

        A bare year (2025) is a period label, not an amount.
        """
        for cell in self._own_cells(tr):
            text = _text_content(cell).strip()
            if text in ('$', '%'):
                return True
            if text and self._is_figure_cell(text) and not self._YEAR.fullmatch(text):
                return True
        return False

    def _is_figure_row(self, tr: HtmlElement) -> bool:
        """A data row of figures: two or more, and most of the row's values.

        The first cell is the row label and is left out, since a label can be a
        number (a year, or an exhibit number). An exhibit index row (4.29 |
        Officer's Certificate | 8-K | 4.1 | 5/10/23) or a contents row (Item 1 |
        Business | 3) carries numbers too, but as a minority among words.
        """
        figures, values = self._row_figure_counts(tr, skip_label=True)
        return figures >= 2 and figures * 2 > values

    def _is_label_row(self, tr: HtmlElement) -> bool:
        """A header-shaped row of labels: no figure, and some words."""
        if not self._is_header_row(tr) or self._row_figure_counts(tr)[0]:
            return False
        return any(ch.isalpha() for ch in _text_content(tr))

    def _is_title_over_headers(self, tr: HtmlElement, rows: list, index: int) -> bool:
        """True for a lone spanning title that heads the column labels below it (#1485).

        Three things must hold. The row is one non-empty cell spanning several
        columns, with no amount in it (a year such as "2009" is a label). The next
        row with any text is a label row, so the title heads a header rather than
        labelling a group of columns above rows that are not headers. And the
        table is a table of figures: a later row is a figure row. The last
        condition keeps the rule out of tables made only of words, such as a table
        of contents, an exhibit index or a signature block, where every row reads
        like a label row and nothing is a header.
        """
        cells = self._own_cells(tr)
        non_empty = [c for c in cells if _text_content(c).strip()]
        if len(non_empty) != 1:
            return False
        colspan = (non_empty[0].get('colspan') or '1').strip()
        if not (colspan.isdigit() and int(colspan) > 1):
            return False
        if self._row_has_amount_marks(tr):
            return False
        follower = next((row for row in rows[index + 1:] if _text_content(row).strip()), None)
        if follower is None or not self._is_label_row(follower):
            return False
        return any(self._is_figure_row(row) for row in rows[index + 1:])

    def _title_is_caption(self, tr: HtmlElement, rows: list, index: int) -> bool:
        """True when a spanning title is the table's caption rather than a column header (#1485, #2195).

        It is a caption when it starts at the label column, or when it spans every
        labelled column below it. Goldman's "As of" spans both of its date
        columns. Amazon's "Common Stock" covers three of the columns below it, and
        Meta's "Fair Value Measurement at Reporting Date Using" all but the first, so
        each heads the columns it covers. The labels are read from every row above the
        first amount, since a "Total" may be labelled only in a lower row (Southern's
        "Fair Value Measurements Using"). Spacer cells and wider figure rows do not count.
        """
        cells = self._own_cells(tr)
        title = next(c for c in cells if _text_content(c).strip())
        start = sum(self._cell_span(c) for c in cells[:cells.index(title)])
        if start == 0:
            return True
        end = start + self._cell_span(title)
        for row in rows[index + 1:]:
            if self._row_has_amount_marks(row):
                break
            left = 0
            for cell in self._own_cells(row):
                right = left + self._cell_span(cell)
                if left > 0 and _text_content(cell).strip() and (right <= start or left >= end):
                    return False
                left = right
        return True

    def _is_header_row(self, tr: HtmlElement) -> bool:
        """Detect if row is likely a header row in SEC filings."""
        own_cells = self._own_cells(tr)

        # Check if contains th elements (most reliable indicator)
        if any(cell.tag == 'th' for cell in own_cells):
            return True

        cells = [cell for cell in own_cells if cell.tag != 'th']
        if not cells:
            return False

        # Get row text for analysis
        row_text = _text_content(tr)
        row_text_lower = row_text.lower()

        # Every date- and year-derived signal below is evidence only when the row
        # reads as labels. In prose those dates are incidental — see
        # _has_prose_cell — so compute the veto once and apply it to each.
        has_prose = self._has_prose_cell(cells)

        # Check for date ranges with financial data (Oracle Table 6 pattern)
        # Date ranges like "March 1, 2024—March 31, 2024" should be data rows, not headers
        date_range_pattern = r'(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2},\s*\d{4}\s*[—–-]\s*(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2},\s*\d{4}'
        has_date_range = bool(re.search(date_range_pattern, row_text_lower))

        # Check for financial data indicators
        has_currency = bool(re.search(r'\$[\s]*[\d,\.]+', row_text))
        has_decimals = bool(re.search(r'\b\d+\.\d+\b', row_text))
        has_large_numbers = bool(re.search(r'\b\d{1,3}(,\d{3})+\b', row_text))

        # If row has date range + financial data, it's definitely a data row
        if has_date_range and (has_currency or has_decimals or has_large_numbers):
            return False

        # A row carrying actual figures is a data row however many years it names.
        # Header rows label periods; they do not hold dollar amounts. This vetoes
        # the year-derived signals below, in the same spirit as the date-range
        # guard above and _has_prose_cell — the year evidence is only evidence
        # when nothing stronger contradicts it.
        #
        # The case that needed it: UnitedHealth's long-term debt schedule is laid
        # out two-up, two debt series per row, so every data row names two
        # DIFFERENT maturity years -- "$750 3.5%, Feb 2024 | 750 | $850 5.8%,
        # Mar 2036 | 838" reads as a 2024-vs-2036 comparison header. 35 of the
        # table's 40 rows were classified as headers, `rows` came back with 3,
        # and the schedule vanished from rendered output: 64 of 66 maturities and
        # 50 of 66 coupon rates. _has_prose_cell cannot help, because these are
        # short numeric cells, not sentences. (edgartools-v3ec)
        #
        # Currency and thousands-grouping only -- NOT bare decimals, which appear
        # in legitimate header labels ("Item 7A.", a note reference) where a
        # dollar amount never does.
        carries_figures = has_currency or has_large_numbers

        # Check for year patterns (very common in financial headers)
        year_pattern = r'\b(19\d{2}|20\d{2})\b'
        years_found = re.findall(year_pattern, row_text)
        if len(years_found) >= 2:  # Multiple years suggest header row
            # IMPORTANT: Check for date ranges and same-year repetition
            # Date ranges like "March 1, 2024—March 31, 2024" contain the same year twice
            # but are data rows, not multi-year comparison headers

            # If all years are the same (date range pattern)
            if len(set(years_found)) == 1:
                # Same year repeated - likely a date range like "Jan 1, 2024 - Mar 31, 2024"
                # Not a multi-year comparison header
                pass  # Don't return True
            # Multiple different years suggest multi-year comparison header
            elif ('total' not in row_text_lower[:20] and not has_prose
                    and not carries_figures):
                return True

        # Enhanced year detection - check individual cells for year patterns
        # This handles cases where years are in separate cells
        year_cells = 0
        date_phrases = 0
        for cell in cells:
            cell_text = _text_content(cell).strip()
            if cell_text:
                # Check for individual years
                if re.match(r'^\s*(19\d{2}|20\d{2})\s*$', cell_text):
                    year_cells += 1
                # Check for date phrases like "June 30, 2025"
                elif 'june 30' in cell_text.lower() or 'december 31' in cell_text.lower():
                    date_phrases += 1

        # If we have multiple year cells or year + date phrases, likely a header
        if year_cells >= 2 or (year_cells >= 1 and date_phrases >= 1):
            # Same veto as the multi-year branch above, and for the same reason:
            # this is a year-derived signal, so a row holding dollar amounts
            # outranks it. edgartools-v3ec fixed the sibling branch and left this
            # one alone as unobserved; it is not unobservable — a schedule laid
            # out "2024 | $1,000 | 2025 | $2,000" trips it, and did so on a
            # synthetic row before this veto was added.
            if ('total' not in row_text_lower[:20] and not has_prose
                    and not carries_figures):
                return True

        # Check for comprehensive financial period patterns (from old parser)
        period_pattern = self._get_period_header_pattern()
        if period_pattern.search(row_text_lower):
            # Additional validation: ensure it's not a data row with period text
            # Check for absence of strong data indicators.
            #
            # `\d+\.\d+` is here for the same reason it is in the two sibling
            # data_patterns below: a plain decimal is a figure. This branch was
            # the only one of the three that omitted it, and the omission cost
            # UnitedHealth two thirds of its buyback table. Rows read
            # "November 30, 2024 | 0.9 | 593.39 | 0.9 | 38.7" -- a single date
            # matches the period pattern, and with no `$`, no thousands
            # separator and no parenthesised negative, nothing here contradicted
            # it. October survived only because its price cell carried a stray
            # `$`; November and December were classified as headers and the
            # renderer collapsed them.
            data_pattern = (r'(?:\$\s*\d|\d+(?:,\d{3})+|\d+\.\d+'
                            r'|\d+\s*[+\-*/]\s*\d+|\(\s*\d+(?:,\d{3})*\s*\))')
            if not re.search(data_pattern, row_text) and not has_prose:
                return True

        # Check for units notation (in millions, thousands, billions)
        units_pattern = r'\(in\s+(?:millions|thousands|billions)\)'
        if re.search(units_pattern, row_text_lower):
            return True

        # Check for period indicators (quarters, months)
        # But be careful with "fiscal" - it could be data like "Fiscal 2025"
        period_keywords = ['quarter', 'q1', 'q2', 'q3', 'q4', 'month',
                          'january', 'february', 'march', 'april', 'may', 'june',
                          'july', 'august', 'september', 'october', 'november', 'december',
                          'ended', 'three months', 'six months', 'nine months']

        # Special handling for "fiscal" - only treat as header if it's part of a phrase like "fiscal year ended"
        if 'fiscal' in row_text_lower:
            # Check if row has numeric values (suggests it's data, not header)
            # Look for patterns like "Fiscal 2025 $10,612"
            has_currency_values = bool(re.search(r'\$[\s]*[\d,]+', row_text))
            has_large_numbers = bool(re.search(r'\b\d{1,3}(,\d{3})+\b', row_text))

            # If it has currency or large numbers, it's likely data
            if has_currency_values or has_large_numbers:
                return False

            # Check if it's just "Fiscal YYYY" which is likely data, not a header
            fiscal_year_only = re.match(r'^\s*fiscal\s+\d{4}\s*$', row_text_lower.strip())
            if fiscal_year_only:
                return False  # This is data, not a header

            # Check for header-like phrases with fiscal
            if 'fiscal year' in row_text_lower and ('ended' in row_text_lower or 'ending' in row_text_lower):
                return True

        if any(keyword in row_text_lower for keyword in period_keywords):
            # Validate it's not a data row with period keywords
            # Check for strong data indicators
            data_pattern = r'(?:\$\s*\d|\d+(?:,\d{3})+|\d+\.\d+|[(]\s*\d+(?:,\d{3})*\s*[)])'
            if not re.search(data_pattern, row_text):
                return True

        # Check for column descriptors (but NOT total)
        # These are words commonly found in headers but not data rows
        header_keywords = ['description', 'item', 'category', 'type', 'classification',
                          'change', 'percent', 'increase', 'decrease', 'variance']
        if any(keyword in row_text_lower for keyword in header_keywords):
            # Make sure it's not a total row
            if 'total' not in row_text_lower[:30]:
                # Additional validation: long narrative text is not a header
                # Headers are typically concise (< 150 chars)
                if len(row_text) > 150:
                    return False
                # Check for data indicators (would indicate data row, not header)
                data_pattern = r'(?:\$\s*\d|\d+(?:,\d{3})+|\d+\.\d+|[(]\s*\d+(?:,\d{3})*\s*[)])'
                if re.search(data_pattern, row_text):
                    return False
                return True

        # Check if all cells are bold (common header formatting)
        bold_count = 0
        for cell in cells:
            style = cell.get('style', '')
            if 'font-weight' in style and 'bold' in style:
                bold_count += 1
            elif cell.find('.//b') is not None or cell.find('.//strong') is not None:
                bold_count += 1

        # Only consider it a header if ALL cells are bold (not just some)
        if bold_count == len(cells) and bold_count > 0:
            return True

        # Check content type ratio - headers usually have more text than numbers
        # Count cells with primarily text vs primarily numbers
        text_cells = 0
        number_cells = 0
        for cell in cells:
            cell_text = _text_content(cell).strip()
            if cell_text:
                if self._is_figure_cell(cell_text):
                    number_cells += 1
                else:
                    text_cells += 1

        # Be very careful about treating text-heavy rows as headers
        # Many data rows start with text labels (e.g., "Impact of...", "Effect of...")
        # Only consider it a header if it has mostly text AND doesn't look like a data label
        if text_cells > number_cells * 2 and text_cells >= 3:
            # Check for common data row patterns
            data_row_indicators = [
                'impact of', 'effect of', 'adjustment', 'provision for', 'benefit',
                'expense', 'income from', 'loss on', 'gain on', 'charge', 'credit',
                'earnings', 'computed', 'state taxes', 'research', 'excess tax'
            ]

            # If it starts with any of these, it's likely a data row, not a header
            for indicator in data_row_indicators:
                if row_text_lower.startswith(indicator) or indicator in row_text_lower[:50]:
                    return False

            # Also not a header if it starts with "total"
            if not row_text_lower.startswith('total'):
                return True

        return False

    def _detect_table_type(self, table: TableNode) -> TableType:
        """Detect the type of table based on content."""
        # Collect text from headers and first few rows
        text_parts = []

        # Add caption
        if table.caption:
            text_parts.append(table.caption.lower())

        # Add headers
        for header_row in table.headers:
            for cell in header_row:
                text_parts.append(cell.text().lower())

        # Add first few rows
        for row in table.rows[:3]:
            for cell in row.cells:
                text_parts.append(cell.text().lower())

        combined_text = ' '.join(text_parts)

        # Check for financial table
        financial_count = sum(1 for keyword in self.FINANCIAL_KEYWORDS if keyword in combined_text)
        if financial_count >= 2:  # Lowered threshold for better detection
            return TableType.FINANCIAL

        # Check for metrics table
        metrics_count = sum(1 for keyword in self.METRICS_KEYWORDS if keyword in combined_text)
        numeric_cells = sum(1 for row in table.rows for cell in row.cells if cell.is_numeric)
        total_cells = sum(len(row.cells) for row in table.rows)

        if total_cells > 0:
            numeric_ratio = numeric_cells / total_cells
            # More lenient metrics detection
            if metrics_count >= 1 or numeric_ratio > 0.3:
                return TableType.METRICS

        # Check for table of contents
        if 'content' in combined_text or 'index' in combined_text:
            # Look for page numbers
            has_page_numbers = any(
                re.search(r'\b\d{1,3}\b', cell.text())
                for row in table.rows
                for cell in row.cells
            )
            if has_page_numbers:
                return TableType.TABLE_OF_CONTENTS

        # Check for exhibit index
        if 'exhibit' in combined_text:
            return TableType.EXHIBIT_INDEX

        # Check for reference table (citations, definitions, etc.)
        if any(word in combined_text for word in ['reference', 'definition', 'glossary', 'citation']):
            return TableType.REFERENCE

        return TableType.GENERAL

    def _extract_relationships(self, table: TableNode):
        """Extract relationships within table data."""
        # This would implement relationship extraction
        # For now, just set a flag that relationships were processed
        table.set_metadata('relationships_extracted', True)

        # Example relationships to extract:
        # - Parent-child relationships (indented rows)
        # - Total rows that sum other rows
        # - Cross-references between cells
        # - Time series relationships

        # Detect total rows
        total_rows = []
        for i, row in enumerate(table.rows):
            if row.is_total_row:
                total_rows.append(i)

        if total_rows:
            table.set_metadata('total_rows', total_rows)

        # Detect indentation patterns (parent-child)
        indentation_levels = []
        for row in table.rows:
            if row.cells:
                first_cell_text = row.cells[0].text()
                # Count leading spaces
                indent = len(first_cell_text) - len(first_cell_text.lstrip())
                indentation_levels.append(indent)

        if any(level > 0 for level in indentation_levels):
            table.set_metadata('has_hierarchy', True)
            table.set_metadata('indentation_levels', indentation_levels)
