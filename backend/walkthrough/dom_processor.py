import json
import gzip
from typing import List, Dict, Any, Optional
import logging
from urllib.parse import urljoin, urlparse

from .models import DOMEvent, Interaction

logger = logging.getLogger(__name__)

class DOMProcessor:
    """Handles DOM data processing including RRWEB event parsing and interaction extraction"""
    
    def __init__(self):
        self.current_page_url = ""
        self.selector_map = {}  # Maps node IDs to selectors
        
    async def parse_rrweb_events(self, dom_data: Dict[str, Any]) -> List[DOMEvent]:
        """
        Parse RRWEB events from decompressed DOM data
        
        Args:
            dom_data: Decompressed DOM data from RRWEB
            
        Returns:
            List of DOMEvent objects
        """
        events = []
        
        try:
            # RRWEB data structure typically contains an 'events' array
            rrweb_events = dom_data.get('events', [])
            
            for event_data in rrweb_events:
                event = DOMEvent(
                    timestamp=event_data.get('timestamp', 0) / 1000,  # Convert to seconds
                    event_type=self._get_event_type(event_data),
                    data=event_data
                )
                events.append(event)
                
                # Update page URL tracking
                if event.event_type == 'fullSnapshot':
                    self._update_page_url(event_data)
                elif event.event_type == 'incrementalSnapshot':
                    self._process_incremental_snapshot(event_data)
            
            logger.info(f"Parsed {len(events)} DOM events")
            
        except Exception as e:
            logger.error(f"Error parsing RRWEB events: {e}")
            raise
        
        return events
    
    def _get_event_type(self, event_data: Dict[str, Any]) -> str:
        """Determine event type from RRWEB event data"""
        event_type = event_data.get('type', 0)
        
        type_mapping = {
            0: 'domContentLoaded',
            1: 'load',
            2: 'fullSnapshot',
            3: 'incrementalSnapshot',
            4: 'meta',
            5: 'custom'
        }
        
        return type_mapping.get(event_type, 'unknown')
    
    def _update_page_url(self, event_data: Dict[str, Any]):
        """Update current page URL from full snapshot"""
        try:
            data = event_data.get('data', {})
            if 'href' in data:
                self.current_page_url = data['href']
        except Exception as e:
            logger.error(f"Error updating page URL: {e}")
    
    def _process_incremental_snapshot(self, event_data: Dict[str, Any]):
        """Process incremental snapshot for URL changes"""
        try:
            data = event_data.get('data', {})
            source = data.get('source', 0)
            
            # Source 0 is mutation, source 1 is mousemove, source 2 is mouseInteraction, etc.
            if source == 2:  # Mouse interaction
                # Check for navigation events
                interaction_data = data.get('data', {})
                if interaction_data.get('type') == 'navigation':
                    self.current_page_url = interaction_data.get('href', self.current_page_url)
        except Exception as e:
            logger.error(f"Error processing incremental snapshot: {e}")
    
    async def extract_user_interactions(self, dom_events: List[DOMEvent]) -> List[Interaction]:
        """
        Extract user interactions from DOM events
        
        Args:
            dom_events: List of DOMEvent objects
            
        Returns:
            List of Interaction objects
        """
        interactions = []
        
        for event in dom_events:
            if event.event_type == 'incrementalSnapshot':
                interaction = self._extract_interaction_from_event(event)
                if interaction:
                    interactions.append(interaction)
        
        logger.info(f"Extracted {len(interactions)} user interactions")
        return interactions
    
    def _extract_interaction_from_event(self, event: DOMEvent) -> Optional[Interaction]:
        """Extract interaction from a single DOM event"""
        try:
            data = event.data.get('data', {})
            source = data.get('source', -1)
            
            # Mouse interactions
            if source == 2:
                return self._extract_mouse_interaction(event, data)
            
            # Input interactions
            elif source == 5:
                return self._extract_input_interaction(event, data)
            
            # Scroll interactions
            elif source == 3:
                return self._extract_scroll_interaction(event, data)
            
            # Navigation interactions
            elif source == 6:
                return self._extract_navigation_interaction(event, data)
            
        except Exception as e:
            logger.error(f"Error extracting interaction: {e}")
        
        return None
    
    def _extract_mouse_interaction(self, event: DOMEvent, data: Dict[str, Any]) -> Optional[Interaction]:
        """Extract mouse interaction"""
        interaction_data = data.get('data', {})
        interaction_type = interaction_data.get('type', 0)
        
        # Type 0 = mouseup, 1 = mousedown, 2 = click, 3 = contextmenu, etc.
        if interaction_type == 2:  # Click
            node_id = interaction_data.get('id')
            selector = self._get_selector_for_node(node_id)
            xpath = self._get_xpath_for_node(node_id)
            
            return Interaction(
                timestamp=event.timestamp,
                action_type='click',
                target_selector=selector,
                target_xpath=xpath,
                page_url=self.current_page_url
            )
        
        return None
    
    def _extract_input_interaction(self, event: DOMEvent, data: Dict[str, Any]) -> Optional[Interaction]:
        """Extract input interaction"""
        interaction_data = data.get('data', {})
        node_id = interaction_data.get('id')
        text = interaction_data.get('text', '')
        
        selector = self._get_selector_for_node(node_id)
        xpath = self._get_xpath_for_node(node_id)
        
        return Interaction(
            timestamp=event.timestamp,
            action_type='input',
            target_selector=selector,
            target_xpath=xpath,
            value=text,
            page_url=self.current_page_url
        )
    
    def _extract_scroll_interaction(self, event: DOMEvent, data: Dict[str, Any]) -> Optional[Interaction]:
        """Extract scroll interaction"""
        interaction_data = data.get('data', {})
        
        return Interaction(
            timestamp=event.timestamp,
            action_type='scroll',
            target_selector='body',
            target_xpath='//body',
            value=f"x:{interaction_data.get('x', 0)},y:{interaction_data.get('y', 0)}",
            page_url=self.current_page_url
        )
    
    def _extract_navigation_interaction(self, event: DOMEvent, data: Dict[str, Any]) -> Optional[Interaction]:
        """Extract navigation interaction"""
        interaction_data = data.get('data', {})
        href = interaction_data.get('href', '')
        
        return Interaction(
            timestamp=event.timestamp,
            action_type='navigation',
            target_selector='',
            target_xpath='',
            value=href,
            page_url=href
        )
    
    def _get_selector_for_node(self, node_id: int) -> str:
        """Get CSS selector for a node ID"""
        # This is a simplified implementation
        # In a real implementation, you would maintain a mapping of node IDs to selectors
        # based on the DOM structure from RRWEB events
        return self.selector_map.get(node_id, f"[data-rrweb-id='{node_id}']")
    
    def _get_xpath_for_node(self, node_id: int) -> str:
        """Get XPath for a node ID"""
        # This is a simplified implementation
        # In a real implementation, you would maintain a mapping of node IDs to XPaths
        # based on the DOM structure from RRWEB events
        return f"//*[@data-rrweb-id='{node_id}']"
    
    def build_selector_map(self, dom_events: List[DOMEvent]):
        """Build a mapping of node IDs to selectors from DOM events"""
        for event in dom_events:
            if event.event_type == 'fullSnapshot':
                self._build_selector_map_from_snapshot(event.data)
            elif event.event_type == 'incrementalSnapshot':
                self._update_selector_map_from_incremental(event.data)
    
    def _build_selector_map_from_snapshot(self, snapshot_data: Dict[str, Any]):
        """Build selector map from full snapshot"""
        try:
            data = snapshot_data.get('data', {})
            node = data.get('node', {})
            self._process_node_for_selector(node, [])
        except Exception as e:
            logger.error(f"Error building selector map from snapshot: {e}")
    
    def _process_node_for_selector(self, node: Dict[str, Any], path: List[str]):
        """Process a node to build selector path"""
        try:
            node_id = node.get('id')
            tag_name = node.get('tagName', '').lower()
            attributes = node.get('attributes', {})
            
            if node_id and tag_name:
                # Build CSS selector
                selector_parts = path + [tag_name]
                
                # Add ID if present
                if 'id' in attributes:
                    selector_parts[-1] += f"#{attributes['id']}"
                
                # Add classes if present
                if 'class' in attributes:
                    classes = attributes['class'].split()
                    if classes:
                        selector_parts[-1] += '.' + '.'.join(classes)
                
                selector = ' > '.join(selector_parts)
                self.selector_map[node_id] = selector
                
                # Process child nodes
                child_nodes = node.get('childNodes', [])
                for child in child_nodes:
                    if isinstance(child, dict):
                        self._process_node_for_selector(child, selector_parts)
        
        except Exception as e:
            logger.error(f"Error processing node for selector: {e}")
    
    def _update_selector_map_from_incremental(self, incremental_data: Dict[str, Any]):
        """Update selector map from incremental snapshot"""
        try:
            data = incremental_data.get('data', {})
            source = data.get('source', -1)
            
            # Process mutations (source 0)
            if source == 0:
                adds = data.get('adds', [])
                for add in adds:
                    node = add.get('node', {})
                    if node:
                        parent_id = add.get('parentId')
                        if parent_id in self.selector_map:
                            parent_selector = self.selector_map[parent_id]
                            self._process_node_for_selector(node, parent_selector.split(' > '))
        
        except Exception as e:
            logger.error(f"Error updating selector map from incremental: {e}")
    
    def extract_form_fields(self, dom_events: List[DOMEvent]) -> List[Dict[str, Any]]:
        """Extract form field information from DOM events"""
        form_fields = []
        
        for event in dom_events:
            if event.event_type == 'fullSnapshot':
                fields = self._extract_form_fields_from_snapshot(event.data)
                form_fields.extend(fields)
        
        return form_fields
    
    def _extract_form_fields_from_snapshot(self, snapshot_data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Extract form fields from snapshot data"""
        fields = []
        
        try:
            data = snapshot_data.get('data', {})
            node = data.get('node', {})
            self._find_form_fields_in_node(node, fields)
        except Exception as e:
            logger.error(f"Error extracting form fields: {e}")
        
        return fields
    
    def _find_form_fields_in_node(self, node: Dict[str, Any], fields: List[Dict[str, Any]]):
        """Recursively find form fields in node"""
        try:
            tag_name = node.get('tagName', '').lower()
            attributes = node.get('attributes', {})
            
            if tag_name in ['input', 'textarea', 'select']:
                field_info = {
                    'tag': tag_name,
                    'type': attributes.get('type', ''),
                    'name': attributes.get('name', ''),
                    'id': attributes.get('id', ''),
                    'placeholder': attributes.get('placeholder', ''),
                    'required': 'required' in attributes,
                    'node_id': node.get('id')
                }
                fields.append(field_info)
            
            # Process child nodes
            child_nodes = node.get('childNodes', [])
            for child in child_nodes:
                if isinstance(child, dict):
                    self._find_form_fields_in_node(child, fields)
        
        except Exception as e:
            logger.error(f"Error finding form fields in node: {e}")
    
    def extract_page_structure(self, dom_events: List[DOMEvent]) -> Dict[str, Any]:
        """Extract page structure and navigation flow"""
        structure = {
            'pages': [],
            'navigation_flow': []
        }
        
        current_page = None
        
        for event in dom_events:
            if event.event_type == 'fullSnapshot':
                page_info = self._extract_page_info(event.data)
                structure['pages'].append(page_info)
                current_page = page_info['url']
            
            elif event.event_type == 'incrementalSnapshot':
                navigation = self._extract_navigation_from_event(event)
                if navigation and navigation.get('target_url') != current_page:
                    structure['navigation_flow'].append({
                        'from': current_page,
                        'to': navigation.get('target_url'),
                        'timestamp': event.timestamp,
                        'action': navigation.get('action', 'unknown')
                    })
                    current_page = navigation.get('target_url')
        
        return structure
    
    def _extract_page_info(self, snapshot_data: Dict[str, Any]) -> Dict[str, Any]:
        """Extract page information from snapshot"""
        data = snapshot_data.get('data', {})
        
        return {
            'url': data.get('href', ''),
            'title': self._extract_title_from_node(data.get('node', {})),
            'timestamp': snapshot_data.get('timestamp', 0) / 1000
        }
    
    def _extract_title_from_node(self, node: Dict[str, Any]) -> str:
        """Extract page title from DOM node"""
        try:
            if node.get('tagName', '').lower() == 'title':
                child_nodes = node.get('childNodes', [])
                for child in child_nodes:
                    if child.get('type') == 3:  # Text node
                        return child.get('textContent', '')
            
            # Search in child nodes
            child_nodes = node.get('childNodes', [])
            for child in child_nodes:
                if isinstance(child, dict):
                    title = self._extract_title_from_node(child)
                    if title:
                        return title
        
        except Exception as e:
            logger.error(f"Error extracting title: {e}")
        
        return ''
    
    def _extract_navigation_from_event(self, event: DOMEvent) -> Optional[Dict[str, Any]]:
        """Extract navigation information from event"""
        try:
            data = event.data.get('data', {})
            source = data.get('source', -1)
            
            if source == 6:  # Navigation
                return {
                    'action': 'navigation',
                    'target_url': data.get('href', ''),
                    'timestamp': event.timestamp
                }
        
        except Exception as e:
            logger.error(f"Error extracting navigation: {e}")
        
        return None