"""
DOM Processing utilities for preparing DOM structure for LLM context.
"""
import logging
from typing import Dict, Any, List

logger = logging.getLogger(__name__)


class DOMProcessor:
    """Handles DOM structure processing and summarization for LLM context."""
    
    def prepare_dom_summary(self, dom_structure: Dict[str, Any]) -> str:
        """Prepare DOM summary for LLM context with detailed element information."""
        if not dom_structure:
            return "No DOM structure available"
            
        elements = dom_structure.get('elements', [])
        
        # Group by type for better context
        buttons = []
        links = []
        inputs = []
        navigation_elements = []
        tabs = []
        headings = []
        labels = []
        other_interactive = []
        
        for elem in elements:
            if not elem.get('visible', True):
                continue
            
            tag = elem.get('tagName', '').lower()
            text = elem.get('text', '').strip()
            selector = elem.get('selector', '')
            role = elem.get('role', '')
            
            # Skip empty text elements unless they're inputs
            if not text and tag not in ['input', 'textarea', 'select']:
                continue
            
            elem_info = {
                'text': text,
                'selector': selector,
                'tag': tag,
                'role': role,
                'aria_label': elem.get('ariaLabel', '')
            }
            
            # Categorize elements
            if tag == 'button' or role == 'button':
                buttons.append(elem_info)
            elif tag == 'a' or role == 'link':
                links.append(elem_info)
            elif tag in ['input', 'textarea', 'select']:
                input_type = elem.get('type', 'text')
                elem_info['type'] = input_type
                elem_info['placeholder'] = elem.get('placeholder', '')
                inputs.append(elem_info)
            elif role in ['navigation', 'menu', 'menubar']:
                navigation_elements.append(elem_info)
            elif role == 'tab' or elem.get('class', '').lower().find('tab') != -1:
                tabs.append(elem_info)
            elif tag in ['h1', 'h2', 'h3', 'h4', 'h5', 'h6'] or role == 'heading':
                headings.append(elem_info)
            elif tag in ['label', 'legend']:
                labels.append(elem_info)
            elif elem.get('interactive'):
                other_interactive.append(elem_info)
        
        # Build summary
        summary_parts = []
        
        if headings:
            summary_parts.append("Page headings:")
            for h in headings[:5]:  # Limit to first 5
                summary_parts.append(f"- {h['text']} [{h['selector']}]")
        
        if navigation_elements:
            summary_parts.append("\nNavigation elements:")
            for nav in navigation_elements[:10]:
                summary_parts.append(f"- {nav['text'] or nav['aria_label']} [{nav['selector']}]")
        
        if tabs:
            summary_parts.append("\nTabs available:")
            for tab in tabs[:10]:
                summary_parts.append(f"- {tab['text']} [{tab['selector']}]")
        
        if buttons:
            summary_parts.append("\nButtons available:")
            for btn in buttons[:15]:  # Limit to first 15 buttons
                summary_parts.append(f"- {btn['text'] or btn['aria_label']} [{btn['selector']}]")
        
        if links:
            summary_parts.append("\nLinks available:")
            for link in links[:10]:  # Limit to first 10 links
                summary_parts.append(f"- {link['text']} [{link['selector']}]")
        
        if inputs:
            summary_parts.append("\nInput fields:")
            for inp in inputs[:10]:
                field_desc = inp['placeholder'] or inp['type']
                summary_parts.append(f"- {inp['text'] or field_desc} [{inp['selector']}]")
        
        if labels:
            summary_parts.append("\nLabels and text elements:")
            for label in labels[:10]:
                summary_parts.append(f"- {label['text']} [{label['selector']}]")
        
        if other_interactive:
            summary_parts.append("\nOther interactive elements:")
            for elem in other_interactive[:10]:
                summary_parts.append(f"- {elem['text'] or elem['aria_label']} [{elem['selector']}]")
        
        if not summary_parts:
            return "Page has no interactive elements detected"
        
        return "\n".join(summary_parts)
    
    def find_elements_by_criteria(
        self,
        dom_structure: Dict[str, Any],
        text: str = None,
        tag: str = None,
        role: str = None,
        selector_contains: str = None
    ) -> List[Dict[str, Any]]:
        """Find elements in DOM structure matching given criteria."""
        if not dom_structure:
            return []
        
        elements = dom_structure.get('elements', [])
        matching = []
        
        for elem in elements:
            if not elem.get('visible', True):
                continue
            
            # Check each criterion
            if text and text.lower() not in elem.get('text', '').lower():
                continue
            
            if tag and elem.get('tagName', '').lower() != tag.lower():
                continue
            
            if role and elem.get('role', '').lower() != role.lower():
                continue
            
            if selector_contains and selector_contains not in elem.get('selector', ''):
                continue
            
            matching.append(elem)
        
        return matching
    
    def group_elements_by_type(self, dom_structure: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """Group DOM elements by their type for easier processing."""
        if not dom_structure:
            return {}
        
        groups = {
            'buttons': [],
            'links': [],
            'inputs': [],
            'navigation': [],
            'tabs': [],
            'headings': [],
            'labels': [],
            'interactive': []
        }
        
        elements = dom_structure.get('elements', [])
        
        for elem in elements:
            if not elem.get('visible', True):
                continue
            
            tag = elem.get('tagName', '').lower()
            role = elem.get('role', '')
            
            if tag == 'button' or role == 'button':
                groups['buttons'].append(elem)
            elif tag == 'a' or role == 'link':
                groups['links'].append(elem)
            elif tag in ['input', 'textarea', 'select']:
                groups['inputs'].append(elem)
            elif role in ['navigation', 'menu', 'menubar']:
                groups['navigation'].append(elem)
            elif role == 'tab' or 'tab' in elem.get('class', '').lower():
                groups['tabs'].append(elem)
            elif tag in ['h1', 'h2', 'h3', 'h4', 'h5', 'h6'] or role == 'heading':
                groups['headings'].append(elem)
            elif tag in ['label', 'legend']:
                groups['labels'].append(elem)
            elif elem.get('interactive'):
                groups['interactive'].append(elem)
        
        return groups