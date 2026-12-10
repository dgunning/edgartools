"""
XBRL Parser Coordinator.

This module provides the main XBRLParser class that coordinates parsing
workflow across all specialized parser components while maintaining
API compatibility with the original monolithic parser.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from edgar.core import log
from edgar.xbrl.core import element_catalog_key
from edgar.xbrl.models import (
    Axis,
    CalculationTree,
    Context,
    Domain,
    ElementCatalog,
    Fact,
    PresentationTree,
    Table,
    XBRLProcessingError,
)

from .calculation import CalculationParser
from .definition import DefinitionParser
from .instance import InstanceParser
from .labels import LabelsParser
from .presentation import PresentationParser
from .schema import SchemaParser

_XBRL_ROOT_RE = re.compile(r'<(?:[A-Za-z_][\w.-]*:)?xbrl(?:\s|>|/)', re.IGNORECASE)
_SCHEMA_AND_LINKBASE_SUFFIXES = ('.xsd.xml', '_lab.xml', '_pre.xml', '_cal.xml', '_def.xml')


def _is_xbrl_instance(file_path: Path) -> bool:
    """Return True if file_path has an XBRL instance root element (<xbrl or <prefix:xbrl)."""
    try:
        with file_path.open('rb') as f:
            head = f.read(8192).decode('utf-8', errors='replace')
    except OSError:
        return False

    pos = 1 if head.startswith('\ufeff') else 0
    length = len(head)

    while pos < length:
        while pos < length and head[pos].isspace():
            pos += 1
        if head.startswith('<?', pos):
            end = head.find('?>', pos + 2)
            if end == -1:
                return False
            pos = end + 2
        elif head.startswith('<!--', pos):
            end = head.find('-->', pos + 4)
            if end == -1:
                return False
            pos = end + 3
        else:
            break

    return bool(_XBRL_ROOT_RE.match(head, pos))


class XBRLParser:
    """
    Coordinated XBRL parser that delegates to specialized component parsers.

    This class maintains full API compatibility with the original monolithic
    XBRLParser while providing improved maintainability through component separation.
    """

    def __init__(self):
        """Initialize the coordinated XBRL parser with all data structures."""
        # Core data structures
        self.element_catalog: Dict[str, ElementCatalog] = {}
        self.contexts: Dict[str, Context] = {}
        self.facts: Dict[str, Fact] = {}
        self.units: Dict[str, Any] = {}
        self.footnotes: Dict[str, Any] = {}

        # Presentation structures
        self.presentation_roles: Dict[str, Dict[str, Any]] = {}
        self.presentation_trees: Dict[str, PresentationTree] = {}

        # Role type definitions from schema (human-readable definitions)
        self.role_types: Dict[str, Dict[str, Any]] = {}

        # Calculation structures
        self.calculation_roles: Dict[str, Dict[str, Any]] = {}
        self.calculation_trees: Dict[str, CalculationTree] = {}

        # Definition (dimensional) structures
        self.definition_roles: Dict[str, Dict[str, Any]] = {}
        self.tables: Dict[str, List[Table]] = {}
        # Merged views over the role-scoped stores below, kept for callers that
        # ask about a concept without naming a role
        self.axes: Dict[str, Axis] = {}
        self.domains: Dict[str, Domain] = {}

        # Entity information — always pre-populate keys so callers never get KeyError
        self.entity_info: Dict[str, Any] = {
            'entity_name': None,
            'ticker': None,
            'trading_symbols': [],
            'identifier': None,
            'document_type': None,
            'reporting_end_date': None,
            'max_instant_context_date': None,
            'document_period_end_date': None,
            'fiscal_year': None,
            'fiscal_period': None,
            'fiscal_year_end_month': None,
            'fiscal_year_end_day': None,
            'annual_report': False,
            'quarterly_report': False,
            'amendment': False,
        }
        self.dei_facts: Dict[str, Fact] = {}

        # Reporting periods
        self.reporting_periods: List[Dict[str, Any]] = []

        # Mapping of context IDs to period identifiers for easy lookup
        self.context_period_map: Dict[str, str] = {}

        # Namespace URI -> prefix as the filing's instance and schema bind them
        # (GH #1255). Shared by the schema and instance parsers.
        self.namespace_prefixes: Dict[str, str] = {}

        # Initialize component parsers
        self._init_parsers()

    def _init_parsers(self):
        """Initialize all component parsers with shared data structures."""
        # Create component parsers with references to shared data structures
        self.schema_parser = SchemaParser(
            element_catalog=self.element_catalog,
            role_types=self.role_types
        )

        self.labels_parser = LabelsParser(
            element_catalog=self.element_catalog
        )

        self.presentation_parser = PresentationParser(
            presentation_roles=self.presentation_roles,
            presentation_trees=self.presentation_trees,
            element_catalog=self.element_catalog,
            role_types=self.role_types
        )

        self.calculation_parser = CalculationParser(
            calculation_roles=self.calculation_roles,
            calculation_trees=self.calculation_trees,
            element_catalog=self.element_catalog,
            facts=self.facts,
            role_types=self.role_types
        )

        self.definition_parser = DefinitionParser(
            definition_roles=self.definition_roles,
            tables=self.tables,
            axes=self.axes,
            domains=self.domains,
            element_catalog=self.element_catalog,
            role_types=self.role_types
        )

        self.instance_parser = InstanceParser(
            contexts=self.contexts,
            facts=self.facts,
            units=self.units,
            footnotes=self.footnotes,
            calculation_trees=self.calculation_trees,
            entity_info=self.entity_info,
            reporting_periods=self.reporting_periods,
            context_period_map=self.context_period_map
        )

        # Dimension QNames the instance carries as xbrldi:typedMember. A typed
        # value is not a member concept, so it is never rewritten or looked up
        # as one (gh #1761). The definition parser reads the same set: a
        # typedMember shows an axis is typed even when its declaration sits in
        # an imported taxonomy that is never loaded (gh #1234).
        self.typed_dimensions = self.instance_parser.typed_dimensions
        self.instance_parser.namespace_prefixes = self.namespace_prefixes
        self.schema_parser.namespace_prefixes = self.namespace_prefixes
        # The us-gaap year a standard typed axis's domain reference is read for (gh #1234).
        self.definition_parser.namespace_prefixes = self.namespace_prefixes
        self.definition_parser.observed_typed_dimensions = self.typed_dimensions

        # Set up cross-references for embedded linkbase processing
        self.schema_parser.set_linkbase_parsers(
            labels_parser=self.labels_parser,
            presentation_parser=self.presentation_parser,
            calculation_parser=self.calculation_parser,
            definition_parser=self.definition_parser
        )

    def _create_normalized_fact_key(self, element_id: str, context_ref: str, instance_id: Optional[int] = None) -> str:
        """
        Create a normalized fact key using underscore format.

        Args:
            element_id: The element ID
            context_ref: The context reference
            instance_id: Optional instance ID for duplicate facts

        Returns:
            Normalized key in format: element_id_context_ref[_instance_id]
        """
        return self.instance_parser._create_normalized_fact_key(element_id, context_ref, instance_id)

    def get_facts_by_key(self, element_id: str, context_ref: str) -> List[Fact]:
        """Get all facts matching the given element ID and context reference.

        This method handles both single facts and duplicate facts using the hybrid storage approach.
        For single facts, it returns a list with one fact. For duplicates, it returns all instances.

        Args:
            element_id: The element ID to look up
            context_ref: The context reference

        Returns:
            List of matching facts
        """
        # Create base key for lookup
        base_key = self._create_normalized_fact_key(element_id, context_ref)

        # Check if single fact exists
        if base_key in self.facts:
            return [self.facts[base_key]]

        # Check for duplicate facts (with instance IDs)
        matching_facts = []
        instance_id = 0
        while True:
            instance_key = self._create_normalized_fact_key(element_id, context_ref, instance_id)
            if instance_key in self.facts:
                matching_facts.append(self.facts[instance_key])
                instance_id += 1
            else:
                break

        return matching_facts

    def get_fact(self, element_id: str, context_ref: str) -> Optional[Fact]:
        """Get a single fact by element ID and context reference.

        Returns the first fact if multiple instances exist.

        Args:
            element_id: The element ID to look up
            context_ref: The context reference

        Returns:
            The fact if found, None otherwise
        """
        facts = self.get_facts_by_key(element_id, context_ref)
        return facts[0] if facts else None

    def parse_directory(self, directory_path: Union[str, Path]) -> None:
        """
        Parse all XBRL files in a directory.

        Args:
            directory_path: Path to directory containing XBRL files
        """
        try:
            directory = Path(directory_path)
            if not directory.is_dir():
                raise XBRLProcessingError(f"Directory not found: {directory_path}")

            log.debug(f"Parsing XBRL directory: {directory}")

            # Parse schema files first to build element catalog. A schema saved with an ".xml"
            # suffix ("tsla-20240630.xsd.xml") is still a schema, and when both spellings are
            # present the ".xsd" is kept (GH #2070).
            schema_files = sorted(directory.glob('*.xsd'))
            schema_names = {f.name for f in schema_files}
            schema_files += sorted(f for f in directory.glob('*.xsd.xml') if f.name[:-4] not in schema_names)
            for schema_file in schema_files:
                log.debug(f"Parsing schema: {schema_file}")
                self.schema_parser.parse_schema(schema_file)

            # Parse linkbase files
            linkbase_patterns = [
                ('*_lab.xml', self.labels_parser.parse_labels),
                ('*_pre.xml', self.presentation_parser.parse_presentation),
                ('*_cal.xml', self.calculation_parser.parse_calculation),
                ('*_def.xml', self.definition_parser.parse_definition),
            ]

            for pattern, parser_method in linkbase_patterns:
                linkbase_files = list(directory.glob(pattern))
                for linkbase_file in linkbase_files:
                    log.debug(f"Parsing linkbase: {linkbase_file}")
                    parser_method(linkbase_file)

            # Parse instance files last (they depend on schemas and linkbases)
            candidate_files = sorted(directory.glob('*.xml'))
            instance_files: List[Path] = []
            for candidate in candidate_files:
                if candidate.name.endswith(_SCHEMA_AND_LINKBASE_SUFFIXES):
                    continue
                if not _is_xbrl_instance(candidate):
                    log.debug(f"Skipping non-XBRL XML file: {candidate}")
                    continue
                instance_files.append(candidate)

            if not instance_files:
                raise XBRLProcessingError(f"No XBRL instance document found in directory: {directory_path}")

            for instance_file in instance_files:
                log.debug(f"Parsing instance: {instance_file}")
                self.instance_parser.parse_instance(instance_file)
            self._after_instance()

            log.info(f"Successfully parsed XBRL directory with {len(self.facts)} facts")

        except XBRLProcessingError:
            raise
        except Exception as e:
            raise XBRLProcessingError(f"Error parsing directory {directory_path}: {str(e)}") from e

    # Delegate methods to component parsers for API compatibility
    def parse_schema(self, file_path: Union[str, Path]) -> None:
        """Parse schema file and extract element information."""
        return self.schema_parser.parse_schema(file_path)

    def parse_schema_content(self, content: str) -> None:
        """Parse schema content and extract element information."""
        return self.schema_parser.parse_schema_content(content)

    def parse_labels(self, file_path: Union[str, Path]) -> None:
        """Parse label linkbase file and extract label information."""
        return self.labels_parser.parse_labels(file_path)

    def parse_labels_content(self, content: str) -> None:
        """Parse label linkbase content and extract label information."""
        return self.labels_parser.parse_labels_content(content)

    def parse_presentation(self, file_path: Union[str, Path]) -> None:
        """Parse presentation linkbase file and build presentation trees."""
        return self.presentation_parser.parse_presentation(file_path)

    def parse_presentation_content(self, content: str) -> None:
        """Parse presentation linkbase content and build presentation trees."""
        return self.presentation_parser.parse_presentation_content(content)

    def parse_calculation(self, file_path: Union[str, Path]) -> None:
        """Parse calculation linkbase file and build calculation trees."""
        return self.calculation_parser.parse_calculation(file_path)

    def parse_calculation_content(self, content: str) -> None:
        """Parse calculation linkbase content and build calculation trees."""
        return self.calculation_parser.parse_calculation_content(content)

    def parse_definition(self, file_path: Union[str, Path]) -> None:
        """Parse definition linkbase file and build dimensional structures."""
        return self.definition_parser.parse_definition(file_path)

    @property
    def axes_by_role(self) -> Dict[str, Dict[str, Axis]]:
        """The role-scoped axis store the merged `axes` view is derived from."""
        return self.definition_parser.axes_by_role

    @property
    def domains_by_role(self) -> Dict[str, Dict[str, Domain]]:
        """The role-scoped domain store the merged `domains` view is derived from."""
        return self.definition_parser.domains_by_role

    def axes_for_role(self, role_uri: str) -> Dict[str, Axis]:
        """The axes declared for one extended link role, keyed on element ID."""
        return self.definition_parser.axes_for_role(role_uri)

    def domains_for_role(self, role_uri: str) -> Dict[str, Domain]:
        """The domains declared for one extended link role, keyed on element ID."""
        return self.definition_parser.domains_for_role(role_uri)

    def parse_definition_content(self, content: str) -> None:
        """Parse definition linkbase content and build dimensional structures."""
        return self.definition_parser.parse_definition_content(content)

    def parse_instance(self, file_path: Union[str, Path]) -> None:
        """Parse instance document file and extract contexts, facts, and units."""
        self.instance_parser.parse_instance(file_path)
        self._after_instance()

    def parse_instance_content(self, content: str) -> None:
        """Parse instance document content and extract contexts, facts, and units."""
        self.instance_parser.parse_instance_content(content)
        self._after_instance()

    def parse_inline_footnotes_content(self, content: Union[str, bytes]) -> int:
        """Read footnotes from an inline XBRL document when the instance had none."""
        return self.instance_parser.extract_inline_footnotes(content)

    def _after_instance(self) -> None:
        """What every instance read is followed by."""
        self._fill_period_types_from_facts()
        self.definition_parser.mark_observed_typed_dimensions()

    def _fill_period_types_from_facts(self) -> None:
        """
        Give each catalog entry that has no period type the one its facts carry.

        An element declared in a schema the filing does not contain (us-gaap,
        dei, srt) reaches the catalog only through its labels, with no period
        type. XBRL 2.1 (5.1.1.1) requires every fact of an instant element to
        have an instant context, and every fact of a duration element a duration
        or forever one, so the facts are the filing's own statement of it. An
        element with no facts, or whose facts disagree, keeps None.
        """
        period_types: Dict[str, Optional[str]] = {}
        for fact in self.facts.values():
            context = self.contexts.get(fact.context_ref)
            period_type = context.period.get('type') if context else None
            if period_type == 'forever':
                period_type = 'duration'
            if period_type not in ('instant', 'duration'):
                continue
            element_id = element_catalog_key(fact.element_id)
            if period_types.setdefault(element_id, period_type) != period_type:
                period_types[element_id] = None

        for element_id, period_type in period_types.items():
            entry = self.element_catalog.get(element_id)
            if entry is not None and entry.period_type is None:
                entry.period_type = period_type

    def count_facts(self, content: str) -> tuple:
        """Count the number of facts in the instance document."""
        return self.instance_parser.count_facts(content)
