"""
LLM utilities for message processing and conversation management.
"""
import logging
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger(__name__)


class LLMUtils:
    """Utility functions for LLM message processing and conversation management."""
    
    @staticmethod
    def extract_function_calls_and_text(response) -> Tuple[bool, str, bool]:
        """
        Extract function calls and text from LLM response.
        
        Returns:
            Tuple of (has_greeting_function, response_text, should_end)
        """
        has_greeting_function = False
        response_text = ""
        should_end = False
        
        if hasattr(response, 'candidates') and response.candidates:
            candidate = response.candidates[0]
            if hasattr(candidate, 'content') and hasattr(candidate.content, 'parts'):
                for part in candidate.content.parts:
                    # Check for text content
                    if hasattr(part, 'text') and part.text:
                        response_text += part.text.strip() + " "
                    
                    # Check for function calls
                    elif hasattr(part, 'function_call') and part.function_call:
                        fc = part.function_call
                        if fc.name == "get_greeting":
                            has_greeting_function = True
                        elif fc.name == "end_conversation":
                            args = dict(fc.args) if fc.args else {}
                            should_end = args.get('end', False)
        
        return has_greeting_function, response_text.strip(), should_end
    
    @staticmethod
    def format_conversation_history(
        messages: List[Dict[str, str]],
        max_messages: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Format conversation history for LLM context.
        
        Args:
            messages: List of message dictionaries with 'role' and 'content'
            max_messages: Maximum number of recent messages to include
            
        Returns:
            Formatted messages for Gemini API
        """
        # Take only the most recent messages
        recent_messages = messages[-max_messages:] if len(messages) > max_messages else messages
        
        formatted = []
        for msg in recent_messages:
            role = "user" if msg.get("role") == "user" else "model"
            formatted.append({
                "role": role,
                "parts": [{"text": msg.get("content", "")}]
            })
        
        return formatted
    
    @staticmethod
    def is_greeting_message(message: str) -> bool:
        """Check if a message is a greeting."""
        greetings = [
            'hello', 'hi', 'hey', 'good morning', 'good afternoon', 
            'good evening', 'greetings', 'howdy', 'bonjour', 'hola'
        ]
        message_lower = message.lower().strip()
        return any(greeting in message_lower for greeting in greetings)
    
    @staticmethod
    def is_workflow_interaction(metadata: Optional[Dict[str, Any]]) -> bool:
        """Check if a message is a workflow interaction."""
        if not metadata:
            return False
        return metadata.get("is_workflow_interaction", False)
    
    @staticmethod
    def build_message_parts(
        text: str,
        dom_snapshot: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Build message parts for Gemini API including optional DOM snapshot."""
        parts = [{"text": text}]
        
        if dom_snapshot:
            try:
                parts.append({
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": dom_snapshot
                    }
                })
            except Exception as e:
                logger.error(f"[LLMUtils] Error adding DOM snapshot: {e}")
        
        return parts
    
    @staticmethod
    def clean_response_text(text: str) -> str:
        """Clean and format response text."""
        if not text:
            return ""
        
        # Remove extra whitespace
        text = " ".join(text.split())
        
        # Remove certain patterns that shouldn't be in responses
        patterns_to_remove = [
            "let's continue with the workflow",
            "continuing with the workflow",
            "now let's proceed with the workflow"
        ]
        
        text_lower = text.lower()
        for pattern in patterns_to_remove:
            if pattern in text_lower:
                # Try to remove the sentence containing this pattern
                sentences = text.split('.')
                filtered = [s for s in sentences if pattern not in s.lower()]
                text = '.'.join(filtered)
        
        return text.strip()