"""
Query Builder Module
Builds contextual queries for Hyperspell searches
"""
import logging
from typing import Dict, Any, Optional


class QueryBuilder:
    """
    Builds contextual queries for better relevance in Hyperspell searches.
    """
    
    def __init__(self):
        """Initialize the query builder."""
        self.logger = logging.getLogger(__name__)
        
        # Generic terms that benefit from context
        self.generic_terms = [
            "product", "service", "pricing", "features", "help", "support",
            "how to", "what is", "documentation", "tutorial", "guide"
        ]
    
    def build_contextual_query(
        self,
        user_query: str,
        company_name: str,
        company_summary: Optional[str] = None
    ) -> str:
        """
        Build a contextual query that includes company information for better relevance.
        
        Args:
            user_query: The original user query
            company_name: The company name
            company_summary: Brief summary of the company
            
        Returns:
            Enhanced query with context
        """
        query_lower = user_query.lower()
        
        # Check if the query is already specific enough
        if company_name.lower() in query_lower:
            # Company name already mentioned, just add platform context
            return f"{user_query} (for {company_name} platform)"
        
        # Check for generic terms that need context
        needs_context = any(term in query_lower for term in self.generic_terms)
        
        if needs_context or len(user_query.split()) < 5:
            # Add full context for generic or short queries
            if company_summary:
                return f"For {company_name} ({company_summary}): {user_query}"
            else:
                return f"For {company_name} platform: {user_query}"
        
        # For longer, specific queries, just append company name
        return f"{user_query} (related to {company_name})"
    
    def truncate_for_logging(self, query: str, max_length: int = 100) -> str:
        """
        Truncate a query for logging purposes.
        
        Args:
            query: The query to truncate
            max_length: Maximum length before truncation
            
        Returns:
            Truncated query string
        """
        if len(query) <= max_length:
            return query
        return f"{query[:max_length]}..."
    
    def extract_company_context(self, organization_data: Dict[str, Any]) -> Dict[str, str]:
        """
        Extract company context from organization data.
        
        Args:
            organization_data: Organization document from PostgreSQL
            
        Returns:
            Dictionary with company name and summary
        """
        # For PostgreSQL, company info is in the organization name and company_profile relationship
        company_name = organization_data.get("name", "this company")
        company_summary = ""
        
        # Check if there's company profile data (would be loaded separately)
        # For now, use organization name as company name
        
        return {
            "company_name": company_name,
            "company_summary": company_summary
        }