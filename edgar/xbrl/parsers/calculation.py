"""
Calculation parser for XBRL documents.

This module handles parsing of XBRL calculation linkbases and building
calculation trees with weights for validation.

Calculation edges are PER RELATIONSHIP. A concept may roll up into two different
totals under the same role, with a different weight — often a different sign —
under each, so `CalculationTree.all_nodes` (one node per concept) cannot hold
them. `CalculationTree.all_arcs` holds one entry per filed edge beside it.

Relationships are accumulated across every `parse_calculation_content` call and
every `calculationLink` element, then the trees are rebuilt from the accumulated
set. One role may legally be split across several extended links, or files.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from edgar.core import log
from edgar.xbrl.core import catalog_entry, extract_element_id
from edgar.xbrl.models import (
    CalculationArc,
    CalculationNode,
    CalculationTree,
    ElementCatalog,
    Fact,
    XBRLProcessingError,
)

from .base import BaseParser
from .concepts import resolve_balance
from .relationships import arc_candidate, candidate_key, effective_relationships

XLINK = "{http://www.w3.org/1999/xlink}"
LINKBASE = "{http://www.xbrl.org/2003/linkbase}"

# The arcroles of a calculation relationship: XBRL 2.1 section 5.2.5.2 and
# Calculations 1.1 section 4.1. Each is its own network (a different base set),
# and an arc with any other arcrole is not a summation at all.
SUMMATION_ITEM = "http://www.xbrl.org/2003/arcrole/summation-item"
SUMMATION_ITEM_2023 = "https://xbrl.org/2023/arcrole/summation-item"
SUMMATION_ITEM_ARCROLES = frozenset({SUMMATION_ITEM, SUMMATION_ITEM_2023})


class CalculationParser(BaseParser):
    """Parser for XBRL calculation linkbases."""

    def __init__(self, calculation_roles: Dict[str, Dict[str, Any]],
                 calculation_trees: Dict[str, CalculationTree],
                 element_catalog: Dict[str, ElementCatalog],
                 facts: Dict[str, Fact],
                 role_types: Optional[Dict[str, Dict[str, Any]]] = None):
        """
        Initialize calculation parser with data structure references.

        Args:
            calculation_roles: Reference to calculation roles dictionary
            calculation_trees: Reference to calculation trees dictionary
            element_catalog: Reference to element catalog dictionary
            facts: Reference to facts dictionary
            role_types: Shared dict of role type definitions from schema (human-readable definitions)
        """
        super().__init__()

        # Store references to data structures
        self.calculation_roles = calculation_roles
        self.calculation_trees = calculation_trees
        self.element_catalog = element_catalog
        self.facts = facts
        self.role_types = role_types if role_types is not None else {}

        # Every arc seen so far, prohibiting ones included, grouped by the role
        # that declared it. The trees are rebuilt from the effective
        # relationships among them after each parse: a prohibiting arc may sit
        # in a later link or file than the arc it prohibits.
        self._candidates_by_role: Dict[str, List[Dict[str, Any]]] = {}
        self._seen_arcs: set = set()

    def parse_calculation(self, file_path: Union[str, Path]) -> None:
        """Parse calculation linkbase file and build calculation trees."""
        try:
            content = Path(file_path).read_text(encoding="utf-8")
            self.parse_calculation_content(content)
        except Exception as e:
            raise XBRLProcessingError(f"Error parsing calculation file {file_path}: {str(e)}") from e

    def parse_calculation_content(self, content: str) -> None:
        """Parse calculation linkbase content and build calculation trees."""
        try:
            root = self._safe_parse_xml(content)

            for link in root.findall(f'.//{LINKBASE}calculationLink'):
                role = link.get(f'{XLINK}role')
                if not role:
                    continue

                self._record_role(role)
                self._collect_relationships(link, role)

            # Rebuild from everything seen so far, not just this link element:
            # one role may be split across several extended links or files.
            self._rebuild_calculation_trees()

        except Exception as e:
            raise XBRLProcessingError(f"Error parsing calculation content: {str(e)}") from e

    def _record_role(self, role: str) -> None:
        """Store the human-readable identity of an extended link role."""
        self.calculation_roles[role] = self._role_record(role, self.role_types)

    def _collect_relationships(self, link, role: str) -> None:
        """Extract every calculation arc in one extended link into the store."""
        candidates = self._candidates_by_role.setdefault(role, [])

        # Resolve every xlink:label once. Searching the link per arc is
        # quadratic, and an extended link can carry hundreds of each.
        labels = {}
        for element in link.iter():
            label = element.get(f'{XLINK}label')
            if label is not None:
                labels.setdefault(label, element)

        for arc in link.findall(f'.//{LINKBASE}calculationArc'):
            arcrole = arc.get(f'{XLINK}arcrole')
            if arcrole not in SUMMATION_ITEM_ARCROLES:
                continue

            from_ref = arc.get(f'{XLINK}from')
            to_ref = arc.get(f'{XLINK}to')
            if not from_ref or not to_ref:
                continue

            from_loc = labels.get(from_ref)
            to_loc = labels.get(to_ref)
            if from_loc is None or to_loc is None:
                continue

            from_href = from_loc.get(f'{XLINK}href')
            to_href = to_loc.get(f'{XLINK}href')
            if not from_href or not to_href:
                continue

            from_element = extract_element_id(from_href)
            to_element = extract_element_id(to_href)

            candidate = arc_candidate(arc, role, from_element, to_element, {
                'from_element': from_element,
                'to_element': to_element,
                'order': self._parse_order_attribute(arc),
                'weight': self._parse_weight_attribute(arc),
                'arcrole': arcrole,
            })

            # Re-reading the same linkbase must not duplicate an edge
            key = candidate_key(candidate)
            if key in self._seen_arcs:
                continue
            self._seen_arcs.add(key)
            candidates.append(candidate)

    def _parse_weight_attribute(self, arc) -> Optional[float]:
        """The arc's weight, or None when it is missing, unparseable or zero.

        `weight` is required on a calculationArc and MUST NOT be zero (XBRL 2.1
        section 5.2.5.2.1). There is no default to fall back on: reading a
        missing weight as 1.0 invented a contribution the filer never stated.
        """
        raw = arc.get('weight')
        if raw is None:
            return None
        try:
            weight = float(raw)
        except ValueError:
            return None
        return weight if weight != 0 else None

    def _rebuild_calculation_trees(self) -> None:
        """Rebuild every role's tree from all the relationships seen so far."""
        self.calculation_trees.clear()

        for role, candidates in self._candidates_by_role.items():
            relationships = self._one_per_edge(role, effective_relationships(candidates))
            if relationships:
                self._build_calculation_tree(role, relationships)

    @staticmethod
    def _one_per_edge(role: str, relationships: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        One relationship per arcrole, parent and child, or none where they conflict.

        Equivalent relationships are already one by now (XBRL 2.1 section
        3.5.3.9.7.5). Two that differ only in `order` carry the same weight, so
        the first is kept. Two with different weights are a duplicate
        calculation relationship (Calculations 1.1 section 4.2,
        calc11e:duplicateCalculationRelationships): the child's contribution
        to that total is unknowable, so the edge is dropped with a warning
        rather than resolved by document order. An arc with a missing, unusable
        or zero weight is dropped the same way. Relationships with different
        arcroles belong to different networks and are both kept.
        """
        edges: Dict[tuple, List[Dict[str, Any]]] = {}
        for rel in relationships:
            if rel['weight'] is None:
                log.warning("Calculation arc %s -> %s in %s has a missing, unusable or zero "
                            "weight and is not used.", rel['from_element'], rel['to_element'], role)
                continue
            edges.setdefault((rel['arcrole'], rel['from_element'], rel['to_element']), []).append(rel)

        kept = []
        for (_, parent, child), rels in edges.items():
            weights = sorted({rel['weight'] for rel in rels})
            if len(weights) > 1:
                log.warning("Calculation arcs %s -> %s in %s have conflicting weights %s; "
                            "the relationship is not used.", parent, child, role, weights)
                continue
            kept.append(rels[0])
        # `edges` was filled in document order, so `kept` is in document order.
        return kept

    def _build_calculation_tree(self, role: str, relationships: List[Dict[str, Any]]) -> None:
        """
        Build a calculation tree from relationships.

        Args:
            role: Extended link role URI
            relationships: List of relationships (from_element, to_element, order, weight)
        """
        # Group relationships by source element
        from_map = {}
        to_map = {}

        for rel in relationships:
            from_element = rel['from_element']
            to_element = rel['to_element']

            if from_element not in from_map:
                from_map[from_element] = []
            from_map[from_element].append(rel)

            if to_element not in to_map:
                to_map[to_element] = []
            to_map[to_element].append(rel)

        # Find root elements (appear as 'from' but not as 'to')
        # Issue #601: Sort to ensure deterministic ordering across Python processes
        # (set iteration order depends on hash randomization which varies per process)
        root_elements = sorted(set(from_map.keys()) - set(to_map.keys()))

        if not root_elements:
            return  # No root elements found

        # Create calculation tree. all_arcs carries every filed relationship;
        # all_nodes carries one node per concept, so a concept with two parents
        # is one node and two arcs.
        tree = CalculationTree(
            role_uri=role,
            definition=self.calculation_roles[role]['definition'],
            root_element_id=root_elements[0],  # Use first sorted element
            all_nodes={},
            all_arcs=[
                CalculationArc(
                    parent_id=rel['from_element'],
                    child_id=rel['to_element'],
                    weight=rel['weight'],
                    order=rel['order'],
                    arcrole=rel['arcrole'],
                )
                for rel in relationships
            ],
        )

        # Build tree recursively
        for root_id in root_elements:
            self._build_calculation_subtree(root_id, None, from_map, tree.all_nodes)

        # Add tree to collection
        self.calculation_trees[role] = tree

    def _build_calculation_subtree(self, element_id: str, parent_id: Optional[str],
                               from_map: Dict[str, List[Dict[str, Any]]],
                               all_nodes: Dict[str, CalculationNode],
                               ancestors: tuple = ()) -> None:
        """
        Recursively build a calculation subtree.

        Args:
            element_id: Current element ID
            parent_id: Parent element ID
            from_map: Map of relationships by source element
            all_nodes: Dictionary to store all nodes
            ancestors: Element IDs on the path from the root, to stop a cycle.
                Merging relationships across extended links makes a directed
                cycle reachable where building each link separately could not
                produce one. A cycle is not valid XBRL, but it must fail as a
                missing edge rather than as a stack overflow. Tracking the path
                rather than a global visited set keeps a diamond working: a
                concept legitimately reached twice is still built twice.
        """
        if element_id in ancestors:
            return

        # Create node
        node = CalculationNode(
            element_id=element_id,
            parent=parent_id,
            children=[]
        )

        # Add element information if available
        elem_info = catalog_entry(self.element_catalog, element_id)

        node.balance_type = resolve_balance(elem_info.balance if elem_info else None, element_id)
        if elem_info:
            node.period_type = elem_info.period_type

        # Add to collection
        all_nodes[element_id] = node

        # Process children
        if element_id in from_map:
            # Sort children by order
            children = sorted(from_map[element_id], key=lambda r: r['order'])

            for rel in children:
                child_id = rel['to_element']

                # Add child to parent's children list
                node.children.append(child_id)

                # Set weight
                weight = rel['weight']

                # Recursively build child subtree
                self._build_calculation_subtree(
                    child_id, element_id, from_map, all_nodes,
                    ancestors + (element_id,)
                )

                # Update weight and order after child is built
                if child_id in all_nodes:
                    all_nodes[child_id].weight = weight
                    all_nodes[child_id].order = rel['order']
