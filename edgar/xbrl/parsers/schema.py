"""
Schema parser for XBRL documents.

This module handles parsing of XBRL taxonomy schemas and element catalog
creation with element definitions and properties.
"""

from pathlib import Path
from typing import Dict, Union

from lxml import etree as ET

from edgar.core import log
from edgar.xbrl.models import ElementCatalog, XBRLProcessingError

from .base import BaseParser

XBRLDT_NS = "{http://xbrl.org/2005/xbrldt}"
# Extensible enumerations 2.0 and 1.0, matched by namespace URI because a
# filing may bind them to any prefix (GH #1255).
ENUM_NAMESPACES = ("{http://xbrl.org/2020/extensible-enumerations-2.0}",
                   "{http://xbrl.org/2014/extensible-enumerations}")


def enum_attribute(element, local_name: str):
    """An extensible-enumeration attribute of an xs:element, from either enum namespace."""
    for namespace in ENUM_NAMESPACES:
        value = element.get(f"{namespace}{local_name}")
        if value is not None:
            return value
    return None


class SchemaParser(BaseParser):
    """Parser for XBRL taxonomy schemas."""

    def __init__(self, element_catalog: Dict[str, ElementCatalog],
                 role_types: Dict[str, Dict] = None):
        """
        Initialize schema parser with data structure references.

        Args:
            element_catalog: Reference to element catalog dictionary
            role_types: Shared dict for role type definitions (human-readable definitions from schema)
        """
        super().__init__()

        # Store references to data structures
        self.element_catalog = element_catalog
        self.target_namespaces: set[str] = set()
        self.role_types = role_types if role_types is not None else {}

        # Will be set by coordinator when needed
        self.parse_labels_content = None
        self.parse_presentation_content = None
        self.parse_calculation_content = None
        self.parse_definition_content = None

    def set_linkbase_parsers(self, labels_parser, presentation_parser, calculation_parser, definition_parser):
        """
        Set references to other parsers for embedded linkbase processing.

        Args:
            labels_parser: LabelsParser instance
            presentation_parser: PresentationParser instance
            calculation_parser: CalculationParser instance
            definition_parser: DefinitionParser instance
        """
        self.parse_labels_content = labels_parser.parse_labels_content
        self.parse_presentation_content = presentation_parser.parse_presentation_content
        self.parse_calculation_content = calculation_parser.parse_calculation_content
        self.parse_definition_content = definition_parser.parse_definition_content

    def parse_schema(self, file_path: Union[str, Path]) -> None:
        """Parse schema file and extract element information."""
        try:
            content = Path(file_path).read_text(encoding="utf-8")
            self.parse_schema_content(content)
        except Exception as e:
            raise XBRLProcessingError(f"Error parsing schema file {file_path}: {str(e)}") from e

    @staticmethod
    def _catalog_entry(element_id: str, element) -> ElementCatalog:
        """Read one xs:element declaration into an ElementCatalog entry."""
        # Check for balance and period type
        # First check as attributes on the element (modern XBRL style)
        balance_type = element.get('{http://www.xbrl.org/2003/instance}balance')
        period_type = element.get('{http://www.xbrl.org/2003/instance}periodType')
        # xs:boolean: "true" and "1" are both true (XBRL 2.1 section 5.1.1)
        abstract = element.get('abstract', 'false').strip().lower() in ('true', '1')

        # If not found as attributes, look in nested annotations (legacy style)
        if not balance_type or not period_type:
            annotation = element.find('.//{http://www.w3.org/2001/XMLSchema}annotation')
            if annotation is not None:
                for appinfo in annotation.findall('.//{http://www.w3.org/2001/XMLSchema}appinfo'):
                    if not balance_type:
                        balance_element = appinfo.find('.//{http://www.xbrl.org/2003/instance}balance')
                        if balance_element is not None:
                            balance_type = balance_element.text

                    if not period_type:
                        period_element = appinfo.find('.//{http://www.xbrl.org/2003/instance}periodType')
                        if period_element is not None:
                            period_type = period_element.text

        return ElementCatalog(
            name=element_id,
            data_type=element.get('type', ''),
            period_type=period_type or "duration",  # Default to duration
            balance=balance_type,
            abstract=abstract,
            labels={},
            substitution_group=element.get('substitutionGroup'),
            # A dimension is typed when its declaration carries
            # xbrldt:typedDomainRef; without reading it, every dimension
            # looks explicit and the False is a default, not an answer.
            typed_domain_ref=element.get(f'{XBRLDT_NS}typedDomainRef'),
            enum_domain=enum_attribute(element, 'domain'),
            enum_linkrole=enum_attribute(element, 'linkrole'),
            enum_head_usable=enum_attribute(element, 'headUsable'),
        )

    def _record_schema_declarations(self, root) -> None:
        """Record the schema's target namespace and declared elements."""
        target_namespace = root.get('targetNamespace')
        if target_namespace:
            self.target_namespaces.add(target_namespace)

        for element in root.findall('.//{http://www.w3.org/2001/XMLSchema}element'):
            element_id = element.get('id') or element.get('name')
            if element_id:
                self.element_catalog[element_id] = self._catalog_entry(element_id, element)

    def parse_schema_content(self, content: str) -> None:
        """Parse schema content and extract element information."""
        try:
            # Use the safe XML parsing helper
            root = self._safe_parse_xml(content)
            self._record_namespace_bindings(root)

            self._record_schema_declarations(root)

            # Extract embedded linkbases if present
            embedded_linkbases = self._extract_embedded_linkbases(content)

            # Propagate role type definitions (human-readable names) to shared dict
            if embedded_linkbases and 'role_types' in embedded_linkbases:
                self.role_types.update(embedded_linkbases['role_types'])

            # If embedded linkbases were found, parse them
            if embedded_linkbases and 'linkbases' in embedded_linkbases:
                if 'label' in embedded_linkbases['linkbases'] and self.parse_labels_content:
                    label_content = embedded_linkbases['linkbases']['label']
                    self.parse_labels_content(label_content)

                if 'presentation' in embedded_linkbases['linkbases'] and self.parse_presentation_content:
                    presentation_content = embedded_linkbases['linkbases']['presentation']
                    self.parse_presentation_content(presentation_content)

                if 'calculation' in embedded_linkbases['linkbases'] and self.parse_calculation_content:
                    calculation_content = embedded_linkbases['linkbases']['calculation']
                    self.parse_calculation_content(calculation_content)

                if 'definition' in embedded_linkbases['linkbases'] and self.parse_definition_content:
                    definition_content = embedded_linkbases['linkbases']['definition']
                    self.parse_definition_content(definition_content)

        except Exception as e:
            raise XBRLProcessingError(f"Error parsing schema content: {str(e)}") from e

    def _extract_embedded_linkbases(self, schema_content: str) -> Dict[str, Dict[str, str]]:
        """
        Extract embedded linkbases and role types from the schema file.

        Args:
            schema_content: XML content of the schema file

        Returns:
            Dictionary containing embedded linkbases and role type information
        """
        embedded_data = {
            'linkbases': {},
            'role_types': {}
        }

        try:
            # Use the safe XML parsing helper
            root = self._safe_parse_xml(schema_content)

            # Create namespace map for use with XPath
            nsmap = {
                'xsd': 'http://www.w3.org/2001/XMLSchema',
                'link': 'http://www.xbrl.org/2003/linkbase'
            }

            # Find all appinfo elements using optimized XPath
            for appinfo in root.xpath('.//xsd:appinfo', namespaces=nsmap):
                # Extract role types
                for role_type in appinfo.xpath('./link:roleType', namespaces=nsmap):
                    role_uri = role_type.get('roleURI')
                    role_id = role_type.get('id')

                    # Use optimized XPath to find definition
                    definition = role_type.find('./link:definition', nsmap)
                    definition_text = definition.text if definition is not None else ""

                    # Use optimized XPath to find usedOn elements
                    used_on = [elem.text for elem in role_type.xpath('./link:usedOn', namespaces=nsmap) if elem.text]

                    if role_uri:
                        embedded_data['role_types'][role_uri] = {
                            'id': role_id,
                            'definition': definition_text,
                            'used_on': used_on
                        }

                # Find the linkbase element with optimized XPath
                linkbase = appinfo.find('./link:linkbase', nsmap)
                if linkbase is not None:
                    # Extract the entire linkbase element as a string - with proper encoding
                    linkbase_string = ET.tostring(linkbase, encoding='unicode', method='xml')

                    # Extract each type of linkbase with optimized XPath
                    for linkbase_type in ['presentation', 'label', 'calculation', 'definition']:
                        # Use direct child XPath for better performance
                        xpath_expr = f'./link:{linkbase_type}Link'
                        linkbase_elements = linkbase.xpath(xpath_expr, namespaces=nsmap)

                        if linkbase_elements:
                            # Convert all linkbase elements of this type to strings
                            linkbase_strings = [
                                ET.tostring(elem, encoding='unicode', method='xml')
                                for elem in linkbase_elements
                            ]

                            # Join multiple linkbase elements efficiently
                            linkbase_header = linkbase_string.split('>', 1)[0] + '>'
                            embedded_data['linkbases'][linkbase_type] = (
                                f"{linkbase_header}\n" +
                                '\n'.join(linkbase_strings) +
                                "\n</link:linkbase>"
                            )

            return embedded_data
        except Exception as e:
            # Log the error but don't fail - just return empty embedded data
            log.warning(f"Warning: Error extracting embedded linkbases: {str(e)}")
            return embedded_data
