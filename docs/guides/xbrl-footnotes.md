# XBRL Footnotes

EdgarTools now supports parsing and accessing footnotes from XBRL documents. Footnotes provide additional context and explanations for specific facts in financial statements.

## Overview

In XBRL documents, footnotes are linked to facts through a structured relationship:
- **Facts** have unique `id` attributes (e.g., `id="ID_123"`)
- **Footnotes** contain explanatory text and have their own identifiers
- **FootnoteArcs** connect facts to footnotes using XLink references

EdgarTools automatically extracts these relationships, making footnotes easily accessible alongside the financial data.

## Basic Usage

### Accessing Footnotes

```python
from edgar.xbrl.parsers import XBRLParser

# Parse an XBRL instance document
parser = XBRLParser()
with open("instance.xml") as f:
    content = f.read()
parser.parse_instance_content(content)

# Access footnotes
print(f"Found {len(parser.footnotes)} footnotes")

# Iterate through footnotes
for footnote_id, footnote in parser.footnotes.items():
    print(f"Footnote {footnote_id}: {footnote.text}")
    print(f"Related to facts: {footnote.related_fact_ids}")
```

### Finding Facts with Footnotes

```python
# Find facts that have footnotes
facts_with_footnotes = [
    fact for fact in parser.facts.values() 
    if fact.footnotes
]

print(f"Found {len(facts_with_footnotes)} facts with footnotes")

# Show fact details
for fact in facts_with_footnotes[:5]:
    print(f"Fact: {fact.element_id} (ID: {fact.fact_id})")
    print(f"Value: {fact.value}")
    print(f"Footnotes: {', '.join(fact.footnotes)}")
    print()
```

## Using the XBRL Class

The XBRL class provides convenient methods for working with footnotes:

```python
from edgar.xbrl import XBRL

# Initialize and parse
xbrl = XBRL()
xbrl.parser.parse_instance_content(content)

# Access footnotes property
footnotes = xbrl.footnotes
print(f"Document has {len(footnotes)} footnotes")

# Get footnotes for a specific fact ID
fact_footnotes = xbrl.get_footnotes_for_fact("ID_123")
for footnote in fact_footnotes:
    print(f"Footnote: {footnote.text}")

# Get all facts that have footnotes
facts_with_footnotes = xbrl.get_facts_with_footnotes()
```

## Data Models

### Fact Model

The `Fact` model has been enhanced with footnote support:

```python
class Fact(BaseModel):
    element_id: str
    context_ref: str
    value: str
    unit_ref: Optional[str] = None
    decimals: Optional[Union[int, str]] = None
    numeric_value: Optional[float] = None
    footnotes: List[str] = Field(default_factory=list)  # Footnote IDs
    instance_id: Optional[int] = None
    fact_id: Optional[str] = None  # Original XML id attribute
    is_nil: bool = False  # The filer marked the item xsi:nil
```

### Footnote Model

```python
class Footnote(BaseModel):
    footnote_id: str
    text: str
    lang: Optional[str] = "en-US"
    role: Optional[str] = None
    related_fact_ids: List[str] = Field(default_factory=list)
```

## Real-World Example

Here's a complete example using a filing with footnotes:

```python
from edgar import Filing
from pathlib import Path

# Get a filing and parse its XBRL
filing = Filing(form='10-K', cik=1234567, accession_no='0001234567-23-000001')
xbrl = filing.xbrl()

# Check if the document has footnotes
if xbrl.footnotes:
    print(f"Document contains {len(xbrl.footnotes)} footnotes")
    
    # Show footnote details
    for footnote_id, footnote in list(xbrl.footnotes.items())[:3]:
        print(f"\nFootnote ID: {footnote_id}")
        print(f"Text: {footnote.text[:100]}...")
        print(f"Language: {footnote.lang}")
        print(f"Linked to {len(footnote.related_fact_ids)} facts")
    
    # Find facts with footnotes in the balance sheet
    balance_sheet = xbrl.get_statement("BalanceSheet")
    if balance_sheet:
        for item in balance_sheet.get_all_line_items():
            facts = item.get("facts", [])
            for fact in facts:
                if fact.footnotes:
                    print(f"\n{item['label']} has footnotes:")
                    for fn_id in fact.footnotes:
                        if fn_id in xbrl.footnotes:
                            print(f"  • {xbrl.footnotes[fn_id].text[:80]}...")
else:
    print("No footnotes found in this document")
```

## Advanced Usage

### Filtering Footnotes by Content

```python
# Find footnotes containing specific keywords
debt_footnotes = [
    (fn_id, footnote) for fn_id, footnote in parser.footnotes.items()
    if any(keyword in footnote.text.lower() for keyword in ['debt', 'loan', 'credit'])
]

print(f"Found {len(debt_footnotes)} footnotes related to debt")
```

### Creating a Footnote Report

```python
from rich.console import Console
from rich.table import Table

console = Console()

# Create a footnote summary table
table = Table(title="Footnote Summary", show_header=True)
table.add_column("ID", style="cyan")
table.add_column("Preview", style="white", width=60)
table.add_column("Facts", style="yellow", justify="right")

for fn_id, footnote in parser.footnotes.items():
    preview = footnote.text[:60] + "..." if len(footnote.text) > 60 else footnote.text
    fact_count = str(len(footnote.related_fact_ids))
    
    table.add_row(fn_id, preview, fact_count)

console.print(table)
```

### Cross-Referencing with Financial Statements

```python
# Find footnotes that reference specific financial statement items
def find_footnotes_for_concept(xbrl, concept_name):
    """Find footnotes related to a specific accounting concept."""
    related_footnotes = []
    
    # Find facts matching the concept
    for fact_key, fact in xbrl.parser.facts.items():
        if concept_name.lower() in fact.element_id.lower():
            if fact.footnotes:
                for fn_id in fact.footnotes:
                    if fn_id in xbrl.footnotes:
                        related_footnotes.append((fact, xbrl.footnotes[fn_id]))
    
    return related_footnotes

# Example: Find footnotes about revenue
revenue_footnotes = find_footnotes_for_concept(xbrl, "Revenue")
for fact, footnote in revenue_footnotes:
    print(f"Revenue fact {fact.fact_id}: {footnote.text}")
```

## Footnotes in a Parsed HTML Document

`parse_html()` reads the inline XBRL in a filing's HTML, and its facts carry the same
`fact_id` and `footnotes` (footnote ids) as the XBRL path. `Document.xbrl_footnotes` maps
each id to the same `Footnote` model `XBRL.footnotes` uses:

```python
from edgar import find
from edgar.documents import parse_html

doc = parse_html(find("0000014272-26-000010").html())   # BMY 10-Q, Q1 2026
for fact in doc.xbrl_facts:
    if fact.fact_id == "f-57":
        print(fact.concept, fact.value, fact.footnotes)
        # us-gaap:CostOfGoodsAndServicesSold 3421000000 ['fn-1']
        print(doc.xbrl_footnotes["fn-1"].text)
        # Excludes amortization of acquired intangible assets
```

On both paths only fact-footnote relationships (an `ix:relationship` or `footnoteArc` with
the `fact-footnote` arcrole, or none) attach a footnote. A relationship with any other
arcrole, such as `fact-explanatoryFact` between two facts, is not an ordinary footnote and
is not attached; EdgarTools does not yet model those relationships.

### Follow an Inline XBRL Footnote from a Table Cell

`Cell.xbrl_fact_ids` lists the filed IDs of Inline XBRL facts inside that HTML table
cell, in document order. Use the IDs to join the cell to `Document.xbrl_facts`,
then open the explicit links through `Document.xbrl_footnotes`.

```python
def footnotes_for_cell(doc, cell):
    notes = {}
    for fact_id in dict.fromkeys(cell.xbrl_fact_ids):
        facts = [fact for fact in doc.xbrl_facts if fact.fact_id == fact_id]
        if len(facts) != 1:
            continue
        for note_id in facts[0].footnotes:
            note = doc.xbrl_footnotes.get(note_id)
            if note is not None:
                notes[note_id] = note
    return list(notes.values())
```

For example, the $3,726 million and $3,481 million EMEA revenue cells in the
[Oracle quarterly filing](https://www.sec.gov/Archives/edgar/data/1341439/000119312526389274/orcl-20260831.htm)
carry different fact IDs, and both facts link to the filed EMEA definition.
Printed note markers remain cell text. The tuple excludes IDs inside nested tables,
`ix:header` and `ix:hidden` elements and uses markup ownership without evaluating CSS
visibility. Cell IDs are available as markup metadata. Following an XBRL footnote
requires extracting the document's Inline XBRL facts. The tuple preserves repeated
IDs from the source, so the example checks for a unique fact before attributing a note.

### Facts in an Exhibit: Parse the Document Set

The inline documents of one filing form a single Inline XBRL document set, and only one of
them needs the `ix:header` that defines contexts and units. An exhibit such as an inline
EX-13 annual report can therefore use contexts that only the primary document defines, and
`parse_html()` on the exhibit alone returns its facts with `context` and `unit` set to `None`.
`parse_inline_xbrl_set()` takes every document of the set, keyed by attachment name, and
resolves each document's facts against all of them:

```python
from edgar import find
from edgar.documents import parse_inline_xbrl_set

filing = find("0000051143-25-000015")                    # IBM 10-K, fiscal 2024
names = ["ibm-20241231.htm", "ibm-20241231_d2.htm"]      # primary document + EX-13
docs = parse_inline_xbrl_set({name: filing.attachments[name].content for name in names})

exhibit = docs["ibm-20241231_d2.htm"]
fact = next(f for f in exhibit.xbrl_facts if f.fact_id == "f-204")
print(fact.concept, fact.value, fact.unit, fact.context["dimensions"])
# us-gaap:Revenues 29813000000 USD {'srt:ProductOrServiceAxis': 'us-gaap:TechnologyServiceMember'}
```

Each returned `Document` keeps only its own facts. Nothing is fetched for you, so supply
every document the facts depend on. An ID defined more than once across the documents is
ambiguous: references to it resolve to `None` and a warning names the ID and its documents.
`filing.xbrl()` is not affected by any of this, because it reads the instance SEC extracts
from the whole set.

## XBRL Technical Details

### Footnote Structure in XBRL

XBRL footnotes follow the XBRL 2.1 specification:

```xml
<!-- Footnote definition -->
<link:footnote id="fn-1" xlink:label="fn-1" 
               xlink:role="http://www.xbrl.org/2003/role/footnote" 
               xml:lang="en-US">
    <xhtml:div>
        <xhtml:span>Explanatory text about the fact.</xhtml:span>
    </xhtml:div>
</link:footnote>

<!-- Footnote arc linking fact to footnote -->
<link:footnoteArc xlink:arcrole="http://www.xbrl.org/2003/arcrole/fact-footnote" 
                  xlink:from="fact-id-123" 
                  xlink:to="fn-1" 
                  xlink:type="arc"/>
```

### Supported Footnote Formats

EdgarTools handles:
- **Standard footnotes** with `id` attributes
- **XLink footnotes** with `xlink:label` attributes  
- **XHTML content** within footnotes (automatically extracts text)
- **Multiple languages** via `xml:lang` attributes
- **Custom roles** via `xlink:role` attributes

### Namespace Handling

The parser correctly handles all standard XBRL namespaces:
- `http://www.xbrl.org/2003/linkbase` (link)
- `http://www.w3.org/1999/xlink` (xlink)
- `http://www.w3.org/1999/xhtml` (xhtml)
- `http://www.w3.org/XML/1998/namespace` (xml)

## Performance Considerations

- Footnotes are extracted eagerly during instance parsing, after the facts have been collected and merged.
- When the first relationship reaches fact attachment, the parser builds a temporary lookup from fact IDs to the first matching fact in the final facts dictionary. All relationships in that extraction share the lookup. It is released after extraction and is never built if no relationship reaches attachment.
- For F stored facts, R relationships reaching attachment, and U distinct fact IDs, selecting facts for attachment takes expected O(F + R) work and O(U) temporary references. This describes fact selection, not all footnote processing: checking each fact's list for duplicate notes and assigning suffixes to colliding resource labels have additional costs.
- `XBRL.get_footnotes_for_fact(fact_id)` searches the current facts dictionary on every call, so it reflects changes to the stored facts. Its worst-case work is O(F + K), where K is the number of footnote keys on the matching fact. The temporary attachment lookup is not retained for this public getter.

## Error Handling

The parser gracefully handles common footnote issues:

```python
# Parser warnings for missing footnote references
# Warning: "Footnote arc references undefined footnote: footnote_123"

# Missing footnote definitions are logged but don't cause parsing to fail
# Malformed XHTML content is handled with fallback text extraction
```

## Migration from Manual Parsing

If you were previously parsing footnotes manually:

```python
# Before (manual parsing)
import xml.etree.ElementTree as ET

def extract_footnotes_manually(xml_content):
    root = ET.fromstring(xml_content)
    footnotes = {}
    # ... complex manual parsing logic ...
    return footnotes

# After (using EdgarTools)
from edgar.xbrl.parsers import XBRLParser

parser = XBRLParser()
parser.parse_instance_content(xml_content)
footnotes = parser.footnotes  # Ready to use!
```

## API Reference

### XBRLParser.footnotes
- **Type**: `Dict[str, Footnote]`
- **Description**: Dictionary mapping footnote IDs to Footnote objects

### XBRL.footnotes
- **Type**: `Dict[str, Footnote]`
- **Description**: Property providing access to parser footnotes

### XBRL.get_footnotes_for_fact(fact_id: str)
- **Parameters**: `fact_id` - The ID of the fact to get footnotes for
- **Returns**: `List[Footnote]` - List of associated footnotes
- **Description**: Retrieves all footnotes linked to a specific fact

### XBRL.get_facts_with_footnotes()
- **Returns**: `Dict[str, Fact]` - Dictionary of facts that have footnotes
- **Description**: Returns all facts that reference footnotes

### Fact.footnotes
- **Type**: `List[str]`
- **Description**: List of footnote IDs that reference this fact

### Fact.fact_id
- **Type**: `Optional[str]`
- **Description**: Original `id` attribute from the XML element

### Document.xbrl_footnotes
- **Type**: `Dict[str, Footnote]`
- **Description**: Inline XBRL footnotes of a parsed HTML document, keyed by `ix:footnote` id; `{}` when it has none

### XBRLFact.fact_id / XBRLFact.footnotes
- **Type**: `Optional[str]` / `List[str]`
- **Description**: An inline fact's filed `id` (`None` when none is filed) and the ids of the footnotes linked to it

---

*This feature supports embedded XBRL footnote resources and fact associations in instance documents. The APIs above expose the text, relationships, and metadata retained by the parser.*
