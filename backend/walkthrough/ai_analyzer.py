import json
import base64
from typing import List, Dict, Any, Optional
import logging
from datetime import datetime

from services.gemini_service import GeminiService
from .models import ExtractedElement, UserFlow, UIElement, Interaction, TimelineEntry, ProcessingResults

logger = logging.getLogger(__name__)

class AIAnalyzer:
    """AI-powered analysis of walkthrough data using Gemini"""
    
    def __init__(self):
        self.gemini = GeminiService()
    
    def _convert_numpy_types(self, obj):
        """Convert numpy types to JSON-serializable types (simplified since we removed numpy)"""
        if isinstance(obj, dict):
            return {key: self._convert_numpy_types(value) for key, value in obj.items()}
        elif isinstance(obj, list):
            return [self._convert_numpy_types(item) for item in obj]
        else:
            return obj
    
    async def ai_extract_elements(
        self,
        ui_elements: List[UIElement],
        interactions: List[Interaction],
        video_frames: List[bytes] = None
    ) -> List[ExtractedElement]:
        """
        Use AI to extract and categorize UI elements with semantic understanding
        
        Args:
            ui_elements: List of detected UI elements
            interactions: List of user interactions
            video_frames: Optional list of video frame data
            
        Returns:
            List of ExtractedElement objects with AI-generated descriptions
        """
        try:
            # Group elements by timestamp for better context
            element_groups = self._group_elements_by_timestamp(ui_elements, interactions)
            
            extracted_elements = []
            
            for group in element_groups:
                # Process each group with AI
                group_elements = await self._process_element_group(group, video_frames)
                extracted_elements.extend(group_elements)
            
            # Remove duplicates and merge similar elements
            unique_elements = self._merge_similar_elements(extracted_elements)
            
            logger.info(f"AI extracted {len(unique_elements)} unique elements from {len(ui_elements)} detected elements")
            return unique_elements
            
        except Exception as e:
            logger.error(f"Error in AI element extraction: {e}")
            raise
    
    def _group_elements_by_timestamp(
        self,
        ui_elements: List[UIElement],
        interactions: List[Interaction],
        time_window: float = 3.0
    ) -> List[Dict[str, Any]]:
        """Group elements and interactions by timestamp for contextual analysis"""
        groups = []
        
        # Sort all items by timestamp
        all_items = []
        
        for element in ui_elements:
            all_items.append({
                'type': 'ui_element',
                'timestamp': element.frame_timestamp,
                'data': element
            })
        
        for interaction in interactions:
            all_items.append({
                'type': 'interaction',
                'timestamp': interaction.timestamp,
                'data': interaction
            })
        
        all_items.sort(key=lambda x: x['timestamp'])
        
        # Group items within time windows
        current_group = []
        current_time = None
        
        for item in all_items:
            if current_time is None or item['timestamp'] - current_time <= time_window:
                current_group.append(item)
                if current_time is None:
                    current_time = item['timestamp']
            else:
                if current_group:
                    groups.append({
                        'timestamp': current_time,
                        'items': current_group
                    })
                current_group = [item]
                current_time = item['timestamp']
        
        # Add the last group
        if current_group:
            groups.append({
                'timestamp': current_time,
                'items': current_group
            })
        
        return groups
    
    async def _process_element_group(
        self,
        group: Dict[str, Any],
        video_frames: List[bytes] = None
    ) -> List[ExtractedElement]:
        """Process a group of related elements with AI analysis"""
        ui_elements = [item['data'] for item in group['items'] if item['type'] == 'ui_element']
        interactions = [item['data'] for item in group['items'] if item['type'] == 'interaction']
        
        if not ui_elements:
            return []
        
        # Create context for AI analysis
        context = self._create_element_context(ui_elements, interactions, group['timestamp'])
        
        # Get AI analysis
        analysis = await self._analyze_elements_with_ai(context)
        
        # Convert to ExtractedElement objects
        extracted_elements = []
        
        for i, element in enumerate(ui_elements):
            element_analysis = analysis.get('elements', [])
            
            if i < len(element_analysis):
                ai_data = element_analysis[i]
                
                # Generate selector and xpath (simplified)
                selector = self._generate_selector(element, ai_data)
                xpath = self._generate_xpath(element, ai_data)
                
                extracted_element = ExtractedElement(
                    selector=selector,
                    xpath=xpath,
                    element_type=ai_data.get('element_type', element.element_type),
                    text=element.text,
                    purpose=ai_data.get('purpose', '')
                )
                
                extracted_elements.append(extracted_element)
        
        return extracted_elements
    
    def _create_element_context(
        self,
        ui_elements: List[UIElement],
        interactions: List[Interaction],
        timestamp: float
    ) -> Dict[str, Any]:
        """Create context for AI element analysis"""
        context = {
            'timestamp': timestamp,
            'ui_elements': [],
            'interactions': [],
            'page_context': ''
        }
        
        # Format UI elements
        for element in ui_elements:
            element_data = {
                'text': element.text,
                'element_type': element.element_type,
                'bounds': self._convert_numpy_types(element.bounds),
                'confidence': self._convert_numpy_types(element.confidence)
            }
            context['ui_elements'].append(element_data)
        
        # Format interactions
        for interaction in interactions:
            interaction_data = {
                'action_type': interaction.action_type,
                'target_selector': interaction.target_selector,
                'value': interaction.value,
                'page_url': interaction.page_url
            }
            context['interactions'].append(interaction_data)
        
        return self._convert_numpy_types(context)
    
    async def _analyze_elements_with_ai(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """Use AI to analyze UI elements and determine their purpose"""
        prompt = f"""
        You are an expert UI/UX analyst. Analyze the following UI elements and user interactions to determine the purpose and functionality of each element.

        Context:
        - Timestamp: {context['timestamp']}
        - Page URL: {context.get('page_context', 'Unknown')}

        UI Elements:
        {json.dumps(context['ui_elements'], indent=2)}

        User Interactions:
        {json.dumps(context['interactions'], indent=2)}

        For each UI element, provide:
        1. A refined element_type (button, input, link, form, nav, text, image, dropdown, checkbox, radio, slider, toggle, search, menu, icon, label, table, chart, modal, tooltip, breadcrumb, pagination, tab, accordion, card, list, grid, header, footer, sidebar, notification, alert, dialog, datepicker, calendar, progress, badge, tag, separator, spacer, video, audio, file_upload, rating, social_share, comment, review, carousel, timeline, stepper, wizard, tree, code, embed, map, other)
        2. A detailed purpose description (what the element does, its role in the UI)
        3. A semantic meaning (what it represents in the user's workflow)
        4. Interaction context (how users are expected to interact with it)

        Respond in JSON format:
        {{
            "elements": [
                {{
                    "element_type": "refined_type",
                    "purpose": "Detailed description of what this element does",
                    "semantic_meaning": "What this represents in the user workflow",
                    "interaction_pattern": "How users interact with this element"
                }}
            ]
        }}
        """
        
        try:
            response = self.gemini.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt
            )
            
            # Parse JSON response
            json_text = response.text.strip()
            if json_text.startswith("```json"):
                json_text = json_text[7:]
            if json_text.endswith("```"):
                json_text = json_text[:-3]
            
            return json.loads(json_text)
            
        except Exception as e:
            logger.error(f"Error in AI element analysis: {e}")
            return {"elements": []}
    
    def _generate_selector(self, element: UIElement, ai_data: Dict[str, Any]) -> str:
        """Generate CSS selector for element"""
        # This is a simplified implementation
        # In a real implementation, you would use the DOM data to generate accurate selectors
        element_type = ai_data.get('element_type', element.element_type)
        
        if element.text:
            # Create a text-based selector
            return f'{element_type}:contains("{element.text[:20]}")'
        else:
            # Create a position-based selector
            return f'{element_type}[data-bounds="{element.bounds["x"]},{element.bounds["y"]}"]'
    
    def _generate_xpath(self, element: UIElement, ai_data: Dict[str, Any]) -> str:
        """Generate XPath for element"""
        # This is a simplified implementation
        element_type = ai_data.get('element_type', element.element_type)
        
        if element.text:
            return f'//{element_type}[contains(text(), "{element.text[:20]}")]'
        else:
            return f'//{element_type}[@data-bounds="{element.bounds["x"]},{element.bounds["y"]}"]'
    
    
    def _merge_similar_elements(self, elements: List[ExtractedElement]) -> List[ExtractedElement]:
        """Merge similar elements to reduce duplicates"""
        if not elements:
            return []
        
        merged = []
        processed = set()
        
        for i, element in enumerate(elements):
            if i in processed:
                continue
            
            # Find similar elements
            similar = [element]
            for j, other in enumerate(elements[i+1:], i+1):
                if j in processed:
                    continue
                
                if self._elements_are_similar(element, other):
                    similar.append(other)
                    processed.add(j)
            
            # Merge similar elements
            if len(similar) > 1:
                merged_element = self._merge_elements(similar)
                merged.append(merged_element)
            else:
                merged.append(element)
            
            processed.add(i)
        
        return merged
    
    def _elements_are_similar(self, elem1: ExtractedElement, elem2: ExtractedElement) -> bool:
        """Check if two elements are similar enough to merge"""
        # Similar if they have the same text and element type
        return (elem1.text == elem2.text and 
                elem1.element_type == elem2.element_type and
                elem1.text is not None and
                len(elem1.text) > 3)
    
    def _merge_elements(self, elements: List[ExtractedElement]) -> ExtractedElement:
        """Merge a list of similar elements"""
        base_element = elements[0]
        
        # Combine purposes
        purposes = [elem.purpose for elem in elements if elem.purpose]
        combined_purpose = "; ".join(set(purposes))
        
        return ExtractedElement(
            selector=base_element.selector,
            xpath=base_element.xpath,
            element_type=base_element.element_type,
            text=base_element.text,
            purpose=combined_purpose,
            timestamp=base_element.timestamp,
            screenshot=base_element.screenshot
        )
    
    async def ai_analyze_user_flows(self, timeline_entries: List[TimelineEntry]) -> List[UserFlow]:
        """
        Use AI to analyze user interactions and create structured user flows
        
        Args:
            timeline_entries: Synchronized timeline entries
            
        Returns:
            List of UserFlow objects representing user actions
        """
        try:
            # Group timeline entries into logical flows
            flow_groups = self._group_timeline_into_flows(timeline_entries)
            
            user_flows = []
            
            for i, group in enumerate(flow_groups):
                # Analyze each flow group with AI
                flow_analysis = await self._analyze_flow_group(group, i + 1)
                
                if flow_analysis:
                    user_flows.extend(flow_analysis)
            
            logger.info(f"AI analyzed {len(user_flows)} user flows from {len(timeline_entries)} timeline entries")
            return user_flows
            
        except Exception as e:
            logger.error(f"Error in AI user flow analysis: {e}")
            raise
    
    def _group_timeline_into_flows(self, timeline_entries: List[TimelineEntry]) -> List[List[TimelineEntry]]:
        """Group timeline entries into logical user flows"""
        flows = []
        current_flow = []
        
        for entry in timeline_entries:
            if entry.event_type == 'key_moment':
                moment_type = entry.data.get('moment_type')
                
                if moment_type == 'page_load':
                    # Start new flow on page load
                    if current_flow:
                        flows.append(current_flow)
                    current_flow = [entry]
                else:
                    current_flow.append(entry)
            else:
                current_flow.append(entry)
        
        # Add the last flow
        if current_flow:
            flows.append(current_flow)
        
        return flows
    
    async def _analyze_flow_group(self, flow_entries: List[TimelineEntry], flow_number: int) -> List[UserFlow]:
        """Analyze a group of timeline entries to create user flows"""
        # Extract interactions from the flow
        interactions = []
        context = {}
        
        for entry in flow_entries:
            if entry.event_type == 'interaction':
                interactions.append(entry.data)
            elif entry.event_type == 'key_moment':
                context[entry.data.get('moment_type', 'unknown')] = entry.data
        
        if not interactions:
            return []
        
        # Create AI prompt for flow analysis
        # Convert to JSON-serializable format
        context_serializable = self._convert_numpy_types(context)
        interactions_serializable = self._convert_numpy_types(interactions)
        
        prompt = f"""
        You are an expert user experience analyst. Analyze the following sequence of user interactions to create structured user flow steps.

        Flow Context:
        {json.dumps(context_serializable, indent=2)}

        User Interactions:
        {json.dumps(interactions_serializable, indent=2)}

        Create a structured user flow with the following for each significant interaction:
        1. Step number (sequential)
        2. Action description (what the user did)
        3. Element description (what UI element was interacted with)
        4. User goal/intent (why the user performed this action)
        5. Page URL or location

        Focus on meaningful interactions that represent user intent, not just technical events.
        Combine rapid-fire interactions (like typing) into single logical steps.
        
        Respond in JSON format:
        {{
            "flow_steps": [
                {{
                    "step_number": 1,
                    "action": "User action description",
                    "element_description": "UI element description",
                    "user_intent": "Why the user performed this action",
                    "page_url": "URL or page location",
                    "timestamp": timestamp_value
                }}
            ]
        }}
        """
        
        try:
            response = self.gemini.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt
            )
            
            # Parse JSON response
            json_text = response.text.strip()
            if json_text.startswith("```json"):
                json_text = json_text[7:]
            if json_text.endswith("```"):
                json_text = json_text[:-3]
            
            analysis = json.loads(json_text)
            
            # Convert to UserFlow objects
            user_flows = []
            
            for step_data in analysis.get('flow_steps', []):
                # Create a dummy ExtractedElement for the flow
                element = ExtractedElement(
                    selector='',
                    xpath='',
                    element_type='unknown',
                    text=step_data.get('element_description', ''),
                    purpose=step_data.get('user_intent', '')
                )
                
                user_flow = UserFlow(
                    step_number=step_data.get('step_number', 0),
                    action=step_data.get('action', ''),
                    element=element,
                    description=step_data.get('user_intent', ''),
                    page_url=step_data.get('page_url', '')
                )
                
                user_flows.append(user_flow)
            
            return user_flows
            
        except Exception as e:
            logger.error(f"Error in AI flow analysis: {e}")
            return []
    
    async def ai_generate_context(
        self,
        walkthrough_data: Dict[str, Any],
        user_flows: List[UserFlow]
    ) -> str:
        """
        Generate comprehensive context summary using AI
        
        Args:
            walkthrough_data: Original walkthrough data
            user_flows: Analyzed user flows
            
        Returns:
            AI-generated context summary
        """
        try:
            # Prepare data for AI analysis
            context_data = {
                'walkthrough_info': {
                    'title': walkthrough_data.get('title', 'Unknown'),
                    'description': walkthrough_data.get('description', ''),
                    'organization': walkthrough_data.get('organizationId', ''),
                    'created_at': walkthrough_data.get('createdAt', ''),
                    'duration': walkthrough_data.get('duration', 0)
                },
                'user_flows': [flow.to_dict() for flow in user_flows],
                'flow_summary': {
                    'total_steps': len(user_flows),
                    'unique_pages': len(set(flow.page_url for flow in user_flows if flow.page_url)),
                    'interaction_types': list(set(flow.action for flow in user_flows))
                }
            }
            
            # Convert to JSON-serializable format
            context_data_serializable = self._convert_numpy_types(context_data)
            
            prompt = f"""
            You are an expert product documentation analyst. Create a comprehensive context summary for an AI assistant training based on the following walkthrough data.

            Walkthrough Data:
            {json.dumps(context_data_serializable, indent=2)}

            Create a detailed context summary that includes:

            1. **Product Overview**
               - What product/platform is being demonstrated
               - Key features and capabilities shown
               - Target user persona and use cases

            2. **User Journey Analysis**
               - Primary workflow demonstrated
               - Key decision points and user goals
               - Pain points or friction areas observed

            3. **Feature Documentation**
               - Specific features and functions demonstrated
               - How each feature fits into the overall workflow
               - Business value and user benefits

            4. **UI/UX Patterns**
               - Common interface patterns used
               - Navigation structure and information architecture
               - Interaction patterns and user behaviors

            5. **Training Insights**
               - Key concepts users need to understand
               - Common questions or confusion points
               - Best practices and tips demonstrated

            6. **AI Assistant Guidance**
               - How an AI should guide users through similar workflows
               - Important context to maintain during conversations
               - Escalation triggers and human handoff points

            Format the response as a comprehensive markdown document that can be used to train an AI assistant.
            """
            
            response = self.gemini.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt
            )
            
            logger.info(f"Generated context summary of {len(response.text)} characters")
            return response.text
            
        except Exception as e:
            logger.error(f"Error generating AI context: {e}")
            return f"Error generating context summary: {str(e)}"
    
    async def analyze_walkthrough_completeness(
        self,
        extracted_elements: List[ExtractedElement],
        user_flows: List[UserFlow],
        timeline_entries: List[TimelineEntry]
    ) -> Dict[str, Any]:
        """
        Analyze the completeness and quality of walkthrough data
        
        Args:
            extracted_elements: List of extracted UI elements
            user_flows: List of user flows
            timeline_entries: Timeline entries
            
        Returns:
            Completeness analysis report
        """
        try:
            analysis = {
                'completeness_score': 0,
                'data_quality': {},
                'missing_elements': [],
                'recommendations': []
            }
            
            # Analyze data quality
            analysis['data_quality'] = {
                'total_elements': len(extracted_elements),
                'total_flows': len(user_flows),
                'total_timeline_entries': len(timeline_entries),
                'elements_with_purpose': len([e for e in extracted_elements if e.purpose]),
                'flows_with_descriptions': len([f for f in user_flows if f.description]),
                'unique_pages': len(set(f.page_url for f in user_flows if f.page_url))
            }
            
            # Calculate completeness score
            completeness_factors = []
            
            # Element completeness
            if extracted_elements:
                element_completeness = analysis['data_quality']['elements_with_purpose'] / len(extracted_elements)
                completeness_factors.append(element_completeness)
            
            # Flow completeness
            if user_flows:
                flow_completeness = analysis['data_quality']['flows_with_descriptions'] / len(user_flows)
                completeness_factors.append(flow_completeness)
            
            # Timeline completeness
            if timeline_entries:
                interaction_ratio = len([e for e in timeline_entries if e.event_type == 'interaction']) / len(timeline_entries)
                completeness_factors.append(min(interaction_ratio * 2, 1.0))  # Cap at 1.0
            
            analysis['completeness_score'] = sum(completeness_factors) / len(completeness_factors) if completeness_factors else 0
            
            # Identify missing elements
            if analysis['completeness_score'] < 0.8:
                analysis['missing_elements'] = self._identify_missing_elements(
                    extracted_elements, user_flows, timeline_entries
                )
            
            # Generate recommendations
            analysis['recommendations'] = self._generate_recommendations(analysis)
            
            return analysis
            
        except Exception as e:
            logger.error(f"Error analyzing walkthrough completeness: {e}")
            return {'error': str(e)}
    
    def _identify_missing_elements(
        self,
        extracted_elements: List[ExtractedElement],
        user_flows: List[UserFlow],
        timeline_entries: List[TimelineEntry]
    ) -> List[str]:
        """Identify missing or incomplete elements"""
        missing = []
        
        # Check for elements without purpose
        elements_without_purpose = [e for e in extracted_elements if not e.purpose]
        if elements_without_purpose:
            missing.append(f"{len(elements_without_purpose)} elements missing purpose descriptions")
        
        # Check for flows without descriptions
        flows_without_descriptions = [f for f in user_flows if not f.description]
        if flows_without_descriptions:
            missing.append(f"{len(flows_without_descriptions)} user flows missing descriptions")
        
        # Check for timeline gaps
        interactions = [e for e in timeline_entries if e.event_type == 'interaction']
        if len(interactions) < 5:
            missing.append("Insufficient user interactions captured")
        
        return missing
    
    def _generate_recommendations(self, analysis: Dict[str, Any]) -> List[str]:
        """Generate recommendations based on analysis"""
        recommendations = []
        
        score = analysis['completeness_score']
        
        if score < 0.5:
            recommendations.append("Consider re-recording the walkthrough with more detailed interactions")
        elif score < 0.8:
            recommendations.append("Add more detailed descriptions to elements and flows")
        
        # Specific recommendations based on missing elements
        for missing in analysis.get('missing_elements', []):
            if 'purpose descriptions' in missing:
                recommendations.append("Review and enhance UI element purpose descriptions")
            elif 'flow descriptions' in missing:
                recommendations.append("Add more detailed user flow descriptions")
            elif 'interactions' in missing:
                recommendations.append("Ensure all important user interactions are captured")
        
        return recommendations