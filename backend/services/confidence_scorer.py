import logging
import re
import os
from typing import Dict, Any, List, Optional, Tuple
from enum import Enum


class ConfidenceScorer:
    """
    Multi-signal confidence scoring system for determining response reliability.
    Combines signals from Hyperspell, walkthroughs, and LLM self-assessment.
    """
    
    def __init__(self):
        # Single threshold for support redirection
        self.LOW_CONFIDENCE_THRESHOLD = float(os.getenv("LOW_CONFIDENCE_THRESHOLD", "0.3"))
        
        # Component weights (should sum to 1.0)
        self.WEIGHT_DOCUMENTS = 0.3      # Hyperspell document relevance
        self.WEIGHT_ANSWER = 0.2         # Hyperspell answer quality
        self.WEIGHT_WALKTHROUGH = 0.15   # Walkthrough relevance
        self.WEIGHT_LLM = 0.15           # LLM self-assessment
        self.WEIGHT_RESPONSE_QUALITY = 0.2  # Response specificity and completeness
    
    def calculate_document_confidence(self, documents: List[Dict[str, Any]], hyperspell_error: bool = False) -> Tuple[float, str]:
        """
        Calculate confidence from Hyperspell document scores.
        
        Args:
            documents: List of document dictionaries with scores
            hyperspell_error: Whether Hyperspell had an error/issue
            
        Returns:
            Tuple of (confidence score, explanation)
        """
        # If Hyperspell had an error, return neutral confidence (model should respond normally)
        if hyperspell_error:
            return 0.7, "Hyperspell unavailable - using general knowledge"
            
        if not documents:
            return 0.0, "No documents found"
        
        scores = [doc.get('score', 0) for doc in documents]
        
        # Get top scores
        sorted_scores = sorted(scores, reverse=True)
        max_score = sorted_scores[0]
        
        # Average of top 3 (or all if less than 3)
        top_n = min(3, len(sorted_scores))
        top_avg = sum(sorted_scores[:top_n]) / top_n
        
        # Count high relevance documents
        high_relevance_count = sum(1 for s in scores if s > 0.8)
        
        # Calculate weighted score
        # - 50% from max score
        # - 30% from top 3 average
        # - 20% bonus for multiple high-relevance docs
        base_score = (max_score * 0.5) + (top_avg * 0.3)
        bonus = min(0.2, high_relevance_count * 0.1)  # Max 0.2 bonus
        
        final_score = min(1.0, base_score + bonus)
        
        explanation = f"Max: {max_score:.2f}, Top-{top_n} avg: {top_avg:.2f}, High-rel docs: {high_relevance_count}"
        
        return final_score, explanation
    
    def calculate_answer_confidence(self, answer: Optional[str]) -> Tuple[float, str]:
        """
        Calculate confidence from Hyperspell AI-generated answer.
        
        Args:
            answer: The AI-generated answer text
            
        Returns:
            Tuple of (confidence score, explanation)
        """
        if not answer:
            return 0.0, "No AI answer generated"
        
        # Simple heuristics for answer quality
        answer_length = len(answer)
        
        # Check for uncertainty phrases
        uncertainty_phrases = [
            "i'm not sure", "i don't know", "unable to find",
            "no information", "cannot determine", "unclear"
        ]
        has_uncertainty = any(phrase in answer.lower() for phrase in uncertainty_phrases)
        
        # Score based on length and certainty
        if answer_length < 50:
            base_score = 0.3  # Very short answer
        elif answer_length < 200:
            base_score = 0.6  # Moderate answer
        else:
            base_score = 0.9  # Comprehensive answer
        
        # Penalize uncertainty
        if has_uncertainty:
            base_score *= 0.5
        
        explanation = f"Answer length: {answer_length}, Uncertain: {has_uncertainty}"
        
        return base_score, explanation
    
    def calculate_walkthrough_confidence(self, walkthrough_content: str, query: str) -> Tuple[float, str]:
        """
        Calculate confidence from walkthrough relevance.
        
        Args:
            walkthrough_content: The walkthrough content included
            query: User's query
            
        Returns:
            Tuple of (confidence score, explanation)
        """
        if not walkthrough_content:
            return 0.0, "No walkthrough content"
        
        # Simple keyword matching between query and walkthrough
        query_words = set(query.lower().split())
        walkthrough_words = set(walkthrough_content.lower().split())
        
        # Remove common words
        common_words = {'the', 'a', 'an', 'is', 'are', 'was', 'were', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by'}
        query_words -= common_words
        walkthrough_words -= common_words
        
        # Calculate overlap
        if not query_words:
            return 0.5, "Query too generic to match"
        
        overlap = len(query_words & walkthrough_words)
        overlap_ratio = overlap / len(query_words)
        
        # Score based on overlap
        if overlap_ratio > 0.5:
            score = 0.9
            explanation = f"High relevance ({overlap} matching keywords)"
        elif overlap_ratio > 0.2:
            score = 0.6
            explanation = f"Moderate relevance ({overlap} matching keywords)"
        else:
            score = 0.3
            explanation = f"Low relevance ({overlap} matching keywords)"
        
        return score, explanation
    
    def extract_llm_confidence(self, response_text: str) -> Tuple[float, str]:
        """
        Extract LLM's self-assessed confidence from response.
        
        Args:
            response_text: The LLM's response text
            
        Returns:
            Tuple of (confidence score, explanation)
        """
        # Look for confidence tag (legacy support)
        confidence_match = re.search(r'\[CONFIDENCE:\s*([\d.]+)\]', response_text)
        
        if confidence_match:
            try:
                score = float(confidence_match.group(1))
                return score, f"LLM self-reported: {score:.2f}"
            except ValueError:
                pass
        
        # Infer confidence from response content
        response_lower = response_text.lower()
        
        # Strong uncertainty phrases
        strong_uncertainty = [
            "i'm not entirely sure", "i cannot", "i don't have", "unable to",
            "not confident", "might want to double-check", "please verify",
            "i'm not certain", "it's unclear"
        ]
        
        # Mild uncertainty phrases
        mild_uncertainty = [
            "not sure", "may not be", "possibly", "might be",
            "it seems", "appears to be", "likely", "probably"
        ]
        
        # Confident phrases
        confident_phrases = [
            "definitely", "certainly", "absolutely", "yes,",
            "you can", "here's how", "to do this", "the answer is"
        ]
        
        if any(phrase in response_lower for phrase in strong_uncertainty):
            return 0.2, "Response contains strong uncertainty"
        elif any(phrase in response_lower for phrase in mild_uncertainty):
            return 0.4, "Response contains mild uncertainty"
        elif any(phrase in response_lower for phrase in confident_phrases):
            return 0.7, "Response appears confident"
        
        # Default to moderate confidence
        return 0.5, "Neutral confidence level"
    
    def calculate_response_quality_confidence(self, response_text: str, query: str) -> Tuple[float, str]:
        """
        Calculate confidence based on response quality indicators.
        
        Args:
            response_text: The model's response
            query: The user's original query
            
        Returns:
            Tuple of (confidence score, explanation)
        """
        if not response_text:
            return 0.0, "No response provided"
        
        response_lower = response_text.lower()
        query_lower = query.lower()
        
        # Specificity indicators - UI elements and navigation
        ui_elements = [
            "button", "click", "select", "menu", "tab", "dropdown",
            "settings", "option", "page", "section", "panel", "link",
            "top right", "left menu", "navigation", "sidebar"
        ]
        
        # Procedural indicators - step-by-step instructions
        procedural_words = [
            "first", "then", "next", "after", "finally",
            "step 1", "step 2", "follow these", "to do this"
        ]
        
        # Action verbs indicating specific guidance
        action_verbs = [
            "navigate to", "go to", "open", "access", "update",
            "modify", "change", "configure", "enable", "disable"
        ]
        
        # Count indicators
        ui_count = sum(1 for elem in ui_elements if elem in response_lower)
        procedural_count = sum(1 for word in procedural_words if word in response_lower)
        action_count = sum(1 for verb in action_verbs if verb in response_lower)
        
        # Check if query is action-oriented
        is_action_query = any(phrase in query_lower for phrase in ["how to", "how do", "how can", "change", "update", "configure"])
        
        # Calculate score based on response characteristics
        score = 0.5  # Base score
        explanation_parts = []
        
        # High specificity - mentions specific UI elements
        if ui_count >= 3:
            score += 0.3
            explanation_parts.append(f"highly specific ({ui_count} UI references)")
        elif ui_count >= 1:
            score += 0.15
            explanation_parts.append(f"some specificity ({ui_count} UI references)")
        
        # Procedural completeness
        if procedural_count >= 2:
            score += 0.2
            explanation_parts.append("clear procedure")
        elif procedural_count >= 1:
            score += 0.1
            explanation_parts.append("some structure")
        
        # Action-oriented response for action query
        if is_action_query and action_count >= 2:
            score += 0.2
            explanation_parts.append("action-oriented")
        elif action_count >= 1:
            score += 0.1
            explanation_parts.append("contains actions")
        
        # Cap at 1.0
        score = min(1.0, score)
        
        # Check for vagueness (reduces score)
        vague_phrases = ["might", "possibly", "typically", "usually", "generally", "somewhere"]
        vague_count = sum(1 for phrase in vague_phrases if phrase in response_lower)
        if vague_count > 2:
            score *= 0.7
            explanation_parts.append("contains uncertainty")
        
        explanation = ", ".join(explanation_parts) if explanation_parts else "generic response"
        
        return score, explanation
    
    def calculate_composite_confidence(
        self,
        documents: List[Dict[str, Any]],
        answer: Optional[str],
        walkthrough_content: str,
        query: str,
        response_text: str,
        hyperspell_error: bool = False
    ) -> Dict[str, Any]:
        """
        Calculate composite confidence score from all signals.
        
        Returns:
            Dictionary with detailed confidence breakdown
        """
        # Calculate individual components
        doc_conf, doc_explanation = self.calculate_document_confidence(documents, hyperspell_error)
        
        # If Hyperspell had an error, adjust answer confidence accordingly
        if hyperspell_error:
            ans_conf, ans_explanation = 0.7, "Using general knowledge due to service unavailability"
        else:
            ans_conf, ans_explanation = self.calculate_answer_confidence(answer)
        walk_conf, walk_explanation = self.calculate_walkthrough_confidence(walkthrough_content, query)
        llm_conf, llm_explanation = self.extract_llm_confidence(response_text)
        quality_conf, quality_explanation = self.calculate_response_quality_confidence(response_text, query)
        
        # Calculate weighted composite
        composite_score = (
            doc_conf * self.WEIGHT_DOCUMENTS +
            ans_conf * self.WEIGHT_ANSWER +
            walk_conf * self.WEIGHT_WALKTHROUGH +
            llm_conf * self.WEIGHT_LLM +
            quality_conf * self.WEIGHT_RESPONSE_QUALITY
        )
        
        # Simple determination: low confidence or not
        is_low_confidence = composite_score < self.LOW_CONFIDENCE_THRESHOLD
        
        return {
            "composite_score": composite_score,
            "threshold": self.LOW_CONFIDENCE_THRESHOLD,
            "is_low_confidence": is_low_confidence,
            "components": {
                "documents": {
                    "score": doc_conf,
                    "weight": self.WEIGHT_DOCUMENTS,
                    "explanation": doc_explanation
                },
                "answer": {
                    "score": ans_conf,
                    "weight": self.WEIGHT_ANSWER,
                    "explanation": ans_explanation
                },
                "walkthrough": {
                    "score": walk_conf,
                    "weight": self.WEIGHT_WALKTHROUGH,
                    "explanation": walk_explanation
                },
                "llm": {
                    "score": llm_conf,
                    "weight": self.WEIGHT_LLM,
                    "explanation": llm_explanation
                },
                "response_quality": {
                    "score": quality_conf,
                    "weight": self.WEIGHT_RESPONSE_QUALITY,
                    "explanation": quality_explanation
                }
            },
            "confidence_gap": self.LOW_CONFIDENCE_THRESHOLD - composite_score if is_low_confidence else 0
        }
    
    def format_low_confidence_message(self) -> str:
        """
        Generate message for low confidence responses.
        
        Returns:
            Message to prepend to response when confidence is low
        """
        # More natural, conversational uncertainty expressions
        return (
            "I'm not entirely sure about this, so you might want to double-check with our support team for the most accurate information. "
            "Here's what I can share based on what I know:\n\n"
        )