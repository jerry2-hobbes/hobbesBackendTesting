import json
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime

from services.gemini_service import GeminiService
from .models import ExtractedElement, UserFlow, VideoFrame, UIElement
from .storage_utils import StorageUtils

logger = logging.getLogger(__name__)

class GeminiVideoProcessor:
    """Handles video processing using Gemini AI for comprehensive analysis"""
    
    def __init__(self):
        self.gemini = GeminiService()
        self.storage_utils = StorageUtils()
    
    async def process_video_with_gemini(self, video_url: str, video_storage_path: str = None) -> Dict[str, Any]:
        """
        Process video using Gemini AI for comprehensive analysis
        
        Args:
            video_url: URL to the video file
            video_storage_path: Storage path for the video file
            
        Returns:
            Dictionary containing video analysis results
        """
        try:
            logger.info(f"Processing video with Gemini: {video_url}")
            
            # Use the existing Gemini service for video processing
            result = self.gemini.process_walkthrough_video(video_url, video_storage_path)
            
            if result["status"] == "success":
                # Parse the context to extract structured data
                video_analysis = await self._parse_gemini_video_analysis(result["context"])
                
                return {
                    "status": "success",
                    "raw_context": result["context"],
                    "structured_analysis": video_analysis
                }
            else:
                return result
                
        except Exception as e:
            logger.error(f"Error processing video with Gemini: {e}")
            return {
                "status": "error",
                "message": str(e)
            }
    
    async def _parse_gemini_video_analysis(self, context: str) -> Dict[str, Any]:
        """
        Parse Gemini's video analysis to extract structured data
        
        Args:
            context: Raw context from Gemini analysis
            
        Returns:
            Structured analysis data
        """
        try:
            # Use Gemini to extract structured data from the context
            parsing_prompt = f"""
            You are a data extraction expert. Parse the following walkthrough video analysis and extract structured data.

            Original Analysis:
            {context}

            Extract and return the following information in JSON format:

            {{
                "ui_elements": [
                    {{
                        "element_type": "button|input|link|form|nav|text|image|dropdown|etc",
                        "text": "visible text or label",
                        "purpose": "what this element does",
                        "location": "where it appears (page/section)",
                        "interaction_type": "click|input|hover|etc",
                        "timestamp_description": "when it appears in the video"
                    }}
                ],
                "user_flows": [
                    {{
                        "step_number": 1,
                        "action": "what the user did",
                        "target": "what element they interacted with",
                        "purpose": "why they did this action",
                        "page_context": "what page/section this happened on",
                        "timestamp_description": "when this happened"
                    }}
                ],
                "key_pages": [
                    {{
                        "page_name": "name of the page",
                        "purpose": "what this page is for",
                        "key_elements": ["list", "of", "important", "elements"],
                        "user_actions": ["actions", "users", "take", "here"]
                    }}
                ],
                "business_concepts": [
                    {{
                        "concept": "business term or feature",
                        "definition": "what it means",
                        "usage_context": "how it's used in the product"
                    }}
                ],
                "common_patterns": [
                    {{
                        "pattern": "UI or interaction pattern",
                        "description": "how it works",
                        "examples": ["where", "it", "appears"]
                    }}
                ]
            }}

            Focus on extracting actionable, structured data that can be used to train an AI assistant.
            """
            
            response = self.gemini.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=parsing_prompt
            )
            
            # Parse JSON response
            json_text = response.text.strip()
            if json_text.startswith("```json"):
                json_text = json_text[7:]
            if json_text.endswith("```"):
                json_text = json_text[:-3]
            
            structured_data = json.loads(json_text)
            logger.info(f"Extracted {len(structured_data.get('ui_elements', []))} UI elements and {len(structured_data.get('user_flows', []))} user flows")
            
            return structured_data
            
        except Exception as e:
            logger.error(f"Error parsing Gemini video analysis: {e}")
            return {
                "ui_elements": [],
                "user_flows": [],
                "key_pages": [],
                "business_concepts": [],
                "common_patterns": []
            }
    
    async def convert_to_extracted_elements(self, structured_analysis: Dict[str, Any]) -> List[ExtractedElement]:
        """
        Convert structured analysis to ExtractedElement objects
        
        Args:
            structured_analysis: Structured data from Gemini analysis
            
        Returns:
            List of ExtractedElement objects
        """
        try:
            extracted_elements = []
            ui_elements = structured_analysis.get("ui_elements", [])
            
            for i, element_data in enumerate(ui_elements):
                # Generate selector (simplified since we don't have precise DOM info)
                element_type = element_data.get("element_type", "unknown")
                text = element_data.get("text", "")
                
                if text:
                    selector = f'{element_type}:contains("{text[:30]}")'
                    xpath = f'//{element_type}[contains(text(), "{text[:30]}")]'
                else:
                    selector = f'{element_type}[data-element-index="{i}"]'
                    xpath = f'//{element_type}[@data-element-index="{i}"]'
                
                extracted_element = ExtractedElement(
                    selector=selector,
                    xpath=xpath,
                    element_type=element_type,
                    text=text,
                    purpose=element_data.get("purpose", "")
                )
                
                extracted_elements.append(extracted_element)
            
            logger.info(f"Converted {len(extracted_elements)} UI elements to ExtractedElement objects")
            return extracted_elements
            
        except Exception as e:
            logger.error(f"Error converting to extracted elements: {e}")
            return []
    
    async def convert_to_user_flows(self, structured_analysis: Dict[str, Any]) -> List[UserFlow]:
        """
        Convert structured analysis to UserFlow objects
        
        Args:
            structured_analysis: Structured data from Gemini analysis
            
        Returns:
            List of UserFlow objects
        """
        try:
            user_flows = []
            flow_data = structured_analysis.get("user_flows", [])
            ui_elements = structured_analysis.get("ui_elements", [])
            
            # Create a mapping of UI elements by text for element type lookup
            element_type_map = {}
            for ui_element in ui_elements:
                element_text = ui_element.get("text", "").lower().strip()
                element_type = ui_element.get("element_type", "unknown")
                if element_text:
                    element_type_map[element_text] = element_type
            
            for flow_item in flow_data:
                # Get target element details
                target_text = flow_item.get("target", "")
                
                # Try to match element type from UI elements
                element_type = self._match_element_type(target_text, element_type_map, flow_item)
                
                # Create better selectors based on element type
                selector, xpath = self._generate_selectors(element_type, target_text)
                
                element = ExtractedElement(
                    selector=selector,
                    xpath=xpath,
                    element_type=element_type,
                    text=target_text,
                    purpose=flow_item.get("purpose", "")
                )
                
                user_flow = UserFlow(
                    step_number=flow_item.get("step_number", 0),
                    action=flow_item.get("action", ""),
                    element=element,
                    description=flow_item.get("purpose", ""),
                    page_url=flow_item.get("page_context", "")
                )
                
                user_flows.append(user_flow)
            
            logger.info(f"Converted {len(user_flows)} user flows to UserFlow objects")
            return user_flows
            
        except Exception as e:
            logger.error(f"Error converting to user flows: {e}")
            return []
    
    def _match_element_type(self, target_text: str, element_type_map: Dict[str, str], flow_item: Dict[str, Any]) -> str:
        """
        Match element type based on target text and flow context
        
        Args:
            target_text: The target element text
            element_type_map: Mapping of element text to element type
            flow_item: The flow item data
            
        Returns:
            The matched element type or inferred type
        """
        # First try exact match
        target_lower = target_text.lower().strip()
        if target_lower in element_type_map:
            return element_type_map[target_lower]
        
        # Try partial matches
        for element_text, element_type in element_type_map.items():
            if element_text in target_lower or target_lower in element_text:
                return element_type
        
        # Infer element type from action context
        action = flow_item.get("action", "").lower()
        if "click" in action:
            if "button" in target_lower or "btn" in target_lower:
                return "button"
            elif "link" in target_lower or "href" in target_lower:
                return "link"
            elif "menu" in target_lower or "nav" in target_lower:
                return "nav"
            else:
                return "button"  # Default for clickable elements
        elif "input" in action or "type" in action or "enter" in action:
            return "input"
        elif "select" in action or "dropdown" in action:
            return "dropdown"
        elif "check" in action:
            return "checkbox"
        elif "upload" in action:
            return "file_upload"
        
        # Default fallback
        return "unknown"
    
    def _generate_selectors(self, element_type: str, target_text: str) -> tuple[str, str]:
        """
        Generate appropriate selectors based on element type and text
        
        Args:
            element_type: The element type
            target_text: The target element text
            
        Returns:
            Tuple of (selector, xpath)
        """
        # Clean target text for use in selectors
        clean_text = target_text.replace('"', '\\"')[:50]  # Limit length and escape quotes
        
        if element_type == "button":
            selector = f'button:contains("{clean_text}")'
            xpath = f'//button[contains(text(), "{clean_text}")]'
        elif element_type == "input":
            selector = f'input[placeholder*="{clean_text}"], input[value*="{clean_text}"]'
            xpath = f'//input[contains(@placeholder, "{clean_text}") or contains(@value, "{clean_text}")]'
        elif element_type == "link":
            selector = f'a:contains("{clean_text}")'
            xpath = f'//a[contains(text(), "{clean_text}")]'
        elif element_type == "dropdown":
            selector = f'select:contains("{clean_text}"), [role="combobox"]:contains("{clean_text}")'
            xpath = f'//select[contains(text(), "{clean_text}")] | //*[@role="combobox"][contains(text(), "{clean_text}")]'
        elif element_type == "checkbox":
            selector = f'input[type="checkbox"] + label:contains("{clean_text}")'
            xpath = f'//input[@type="checkbox"]/following-sibling::label[contains(text(), "{clean_text}")]'
        elif element_type == "nav":
            selector = f'nav a:contains("{clean_text}"), [role="navigation"] a:contains("{clean_text}")'
            xpath = f'//nav//a[contains(text(), "{clean_text}")] | //*[@role="navigation"]//a[contains(text(), "{clean_text}")]'
        else:
            # Generic fallback
            selector = f'*:contains("{clean_text}")'
            xpath = f'//*[contains(text(), "{clean_text}")]'
        
        return selector, xpath
    
    def _infer_element_type_from_dom(self, interaction: Any) -> str:
        """
        Infer element type from DOM interaction data
        
        Args:
            interaction: DOM interaction object
            
        Returns:
            Inferred element type
        """
        try:
            # Check if interaction has target_selector
            if hasattr(interaction, 'target_selector') and interaction.target_selector:
                selector = interaction.target_selector.lower()
                
                # Infer from tag name in selector
                if selector.startswith('button') or 'button' in selector:
                    return "button"
                elif selector.startswith('input'):
                    if 'checkbox' in selector or 'type="checkbox"' in selector:
                        return "checkbox"
                    elif 'radio' in selector or 'type="radio"' in selector:
                        return "radio"
                    elif 'file' in selector or 'type="file"' in selector:
                        return "file_upload"
                    else:
                        return "input"
                elif selector.startswith('a') or 'href' in selector:
                    return "link"
                elif selector.startswith('select') or 'select' in selector:
                    return "dropdown"
                elif selector.startswith('nav') or 'nav' in selector:
                    return "nav"
                elif selector.startswith('form') or 'form' in selector:
                    return "form"
                elif 'img' in selector or 'image' in selector:
                    return "image"
                elif 'table' in selector:
                    return "table"
                elif 'modal' in selector or 'dialog' in selector:
                    return "modal"
                elif 'menu' in selector:
                    return "menu"
            
            # Check action type
            if hasattr(interaction, 'action_type') and interaction.action_type:
                action = interaction.action_type.lower()
                if action == 'click':
                    return "button"
                elif action == 'input' or action == 'type':
                    return "input"
                elif action == 'navigation':
                    return "nav"
                elif action == 'select':
                    return "dropdown"
            
            # Check value content for additional hints
            if hasattr(interaction, 'value') and interaction.value:
                value = interaction.value.lower()
                if 'submit' in value or 'send' in value or 'save' in value:
                    return "button"
                elif 'search' in value:
                    return "search"
                elif 'login' in value or 'sign' in value:
                    return "button"
                elif '@' in value:  # Email input
                    return "input"
            
            return "unknown"
            
        except Exception as e:
            logger.error(f"Error inferring element type from DOM: {e}")
            return "unknown"
    
    async def enhance_with_dom_data(
        self,
        extracted_elements: List[ExtractedElement],
        user_flows: List[UserFlow],
        dom_interactions: List[Any]
    ) -> tuple[List[ExtractedElement], List[UserFlow]]:
        """
        Enhance Gemini analysis with DOM interaction data for more precise selectors
        
        Args:
            extracted_elements: Elements from Gemini analysis
            user_flows: Flows from Gemini analysis
            dom_interactions: Interactions from DOM processing
            
        Returns:
            Enhanced elements and flows with better selectors
        """
        try:
            # Create a mapping of interactions by text/action for matching
            interaction_map = {}
            for interaction in dom_interactions:
                key = f"{interaction.action_type}_{interaction.value}"
                if key not in interaction_map:
                    interaction_map[key] = []
                interaction_map[key].append(interaction)
            
            # Enhance elements with DOM selectors where possible
            enhanced_elements = []
            for element in extracted_elements:
                # Try to find matching DOM interaction
                possible_keys = [
                    f"click_{element.text}",
                    f"input_{element.text}",
                    f"navigation_{element.text}"
                ]
                
                matching_interaction = None
                for key in possible_keys:
                    if key in interaction_map:
                        matching_interaction = interaction_map[key][0]
                        break
                
                if matching_interaction:
                    # Infer element type from DOM interaction if current type is unknown
                    element_type = element.element_type
                    if element_type == "unknown":
                        element_type = self._infer_element_type_from_dom(matching_interaction)
                    
                    # Use DOM selector
                    enhanced_element = ExtractedElement(
                        selector=matching_interaction.target_selector,
                        xpath=matching_interaction.target_xpath,
                        element_type=element_type,
                        text=element.text,
                        purpose=element.purpose
                    )
                    enhanced_elements.append(enhanced_element)
                else:
                    enhanced_elements.append(element)
            
            # Enhance flows with DOM timing
            enhanced_flows = []
            for flow in user_flows:
                # Try to find matching DOM interaction for timing
                matching_interaction = None
                for interaction in dom_interactions:
                    if (interaction.action_type in flow.action.lower() and
                        interaction.value and interaction.value in flow.element.text):
                        matching_interaction = interaction
                        break
                
                if matching_interaction:
                    # Enhance element type if currently unknown
                    element_type = flow.element.element_type
                    if element_type == "unknown":
                        element_type = self._infer_element_type_from_dom(matching_interaction)
                    
                    # Create enhanced element with DOM data
                    enhanced_element = ExtractedElement(
                        selector=matching_interaction.target_selector,
                        xpath=matching_interaction.target_xpath,
                        element_type=element_type,
                        text=flow.element.text,
                        purpose=flow.element.purpose
                    )
                    
                    # Update with real page URL and enhanced element
                    enhanced_flow = UserFlow(
                        step_number=flow.step_number,
                        action=flow.action,
                        element=enhanced_element,
                        description=flow.description,
                        page_url=matching_interaction.page_url
                    )
                    enhanced_flows.append(enhanced_flow)
                else:
                    enhanced_flows.append(flow)
            
            logger.info(f"Enhanced {len(enhanced_elements)} elements and {len(enhanced_flows)} flows with DOM data")
            return enhanced_elements, enhanced_flows
            
        except Exception as e:
            logger.error(f"Error enhancing with DOM data: {e}")
            return extracted_elements, user_flows
    
    async def generate_comprehensive_context(
        self,
        raw_context: str,
        structured_analysis: Dict[str, Any],
        walkthrough_data: Dict[str, Any]
    ) -> str:
        """
        Generate comprehensive context combining Gemini analysis with walkthrough metadata
        
        Args:
            raw_context: Original Gemini context
            structured_analysis: Structured data extracted from analysis
            walkthrough_data: Original walkthrough metadata
            
        Returns:
            Enhanced context summary
        """
        try:
            enhancement_prompt = f"""
            You are an expert product documentation specialist. Create a comprehensive context summary for AI assistant training.

            Original Walkthrough Data:
            - Title: {walkthrough_data.get('title', 'Unknown')}
            - Description: {walkthrough_data.get('description', '')}
            - Organization: {walkthrough_data.get('organizationId', '')}
            - Duration: {walkthrough_data.get('duration', 0)} seconds

            Gemini Video Analysis:
            {raw_context}

            Structured Elements Found:
            - UI Elements: {len(structured_analysis.get('ui_elements', []))}
            - User Flow Steps: {len(structured_analysis.get('user_flows', []))}
            - Key Pages: {len(structured_analysis.get('key_pages', []))}
            - Business Concepts: {len(structured_analysis.get('business_concepts', []))}

            Create an enhanced context summary that:
            1. Combines the video analysis with metadata
            2. Provides clear AI assistant training guidance
            3. Includes specific examples and patterns
            4. Focuses on actionable insights for user support

            Format as a comprehensive markdown document suitable for AI training.
            """
            
            response = self.gemini.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=enhancement_prompt
            )
            
            return response.text
            
        except Exception as e:
            logger.error(f"Error generating comprehensive context: {e}")
            return raw_context  # Fallback to original context
    
    def get_processing_metrics(self, structured_analysis: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get processing metrics from structured analysis
        
        Args:
            structured_analysis: Structured data from analysis
            
        Returns:
            Processing metrics
        """
        return {
            "ui_elements_count": len(structured_analysis.get("ui_elements", [])),
            "user_flows_count": len(structured_analysis.get("user_flows", [])),
            "key_pages_count": len(structured_analysis.get("key_pages", [])),
            "business_concepts_count": len(structured_analysis.get("business_concepts", [])),
            "common_patterns_count": len(structured_analysis.get("common_patterns", [])),
            "analysis_completeness": self._calculate_completeness_score(structured_analysis)
        }
    
    def _calculate_completeness_score(self, structured_analysis: Dict[str, Any]) -> float:
        """Calculate a completeness score for the analysis"""
        try:
            elements = structured_analysis.get("ui_elements", [])
            flows = structured_analysis.get("user_flows", [])
            pages = structured_analysis.get("key_pages", [])
            
            # Score based on presence and quality of data
            score = 0.0
            
            # Elements scoring
            if elements:
                elements_with_purpose = sum(1 for e in elements if e.get("purpose"))
                score += (elements_with_purpose / len(elements)) * 0.3
            
            # Flows scoring
            if flows:
                flows_with_purpose = sum(1 for f in flows if f.get("purpose"))
                score += (flows_with_purpose / len(flows)) * 0.3
            
            # Pages scoring
            if pages:
                pages_with_elements = sum(1 for p in pages if p.get("key_elements"))
                score += (pages_with_elements / len(pages)) * 0.2
            
            # Base completeness if any data exists
            if elements or flows or pages:
                score += 0.2
            
            return min(score, 1.0)
            
        except Exception as e:
            logger.error(f"Error calculating completeness score: {e}")
            return 0.0