"""
Weight Manager Module
Manages Hyperspell source weights for organizations
"""
import logging
from typing import Dict, List, Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.knowledge_source_repository import KnowledgeSourceRepository
from db.repositories.hyperspell_credential_repository import HyperspellCredentialRepository
from common.uuid_utils import UUIDUtils


class WeightManager:
    """
    Manages source weights for Hyperspell knowledge queries.
    """
    
    def __init__(self, db_session: AsyncSession):
        """
        Initialize the weight manager with a PostgreSQL session.
        
        Args:
            db_session: PostgreSQL database session
        """
        self.db_session = db_session
        self.logger = logging.getLogger(__name__)
    
    def get_default_values(self) -> Dict[str, float]:
        return {
            "web_crawler": 1.0,
            "vault": 1.0
        }
    
    async def get_source_weights(self, organization_id: str) -> Dict[str, float]:
        """
        Get configured source weights for an organization.
        
        Args:
            organization_id: The organization identifier
            
        Returns:
            Dictionary of source weights
        """
        try:
            org_repo = OrganizationRepository(self.db_session)
            
            # Convert organization_id to UUID if it's a legacy string
            if not UUIDUtils.is_valid_uuid(organization_id):
                organization = await org_repo.get_by_legacy_firestore_id(organization_id)
            else:
                organization = await org_repo.get_by_id(organization_id)
            
            if not organization:
                self.logger.warning(f"Organization {organization_id} not found")
                return {}
            
            # Get source weights from organization's hyperspell credential weights JSON field
            hyperspell_repo = HyperspellCredentialRepository(self.db_session)
            source_weights = await hyperspell_repo.get_all_knowledge_source_weights(str(organization.id))
            
            if not source_weights:
                self.logger.debug(f"No source weights configured for org {organization_id}, using defaults")
                return None
            
            return source_weights
            
        except Exception as e:
            self.logger.error(f"Unexpected error getting source weights: {e}", exc_info=True)
            return None
    
    def determine_sources_to_query(
        self, 
        configured_weights: Dict[str, float],
        available_sources: List[str]
    ) -> Tuple[List[str], Dict[str, Dict[str, float]]]:
        """
        Determine which sources to query and their weights.
        
        Args:
            configured_weights: Weights configured in DB (hyperspell_credentials)
            available_sources: Sources that have content available
            
        Returns:
            Tuple of (sources_to_query, query_options)
        """
        sources_to_query = []
        query_options = {}
        
        if configured_weights:
            # Use configured source weights
            for source, weight in configured_weights.items():
                # Only include sources with non-zero weights
                if weight > 0:
                    sources_to_query.append(source)
                    query_options[source] = {"weight": weight}
            
            self.logger.debug(f"Using configured sources and weights: {query_options}")
            
        elif available_sources:
            # No weights configured - use all available sources with default weight 1.0
            sources_to_query = available_sources
            query_options = {source: {"weight": 1.0} for source in available_sources}
            self.logger.debug(f"No source weights configured, using all available sources with weight 1.0")
            
        else:
            # No sources available at all
            self.logger.warning("No knowledge sources available")
        
        return sources_to_query, query_options
    
    async def get_web_crawler_url(self, organization_id: str) -> Optional[str]:
        """
        Get a web crawler URL for the organization.
        
        Args:
            organization_id: The organization identifier
            
        Returns:
            URL string or None if not found
        """
        try:
            knowledge_source_repo = KnowledgeSourceRepository(self.db_session)
            
            # Convert organization_id to UUID if it's a legacy string
            org_uuid = organization_id
            if not UUIDUtils.is_valid_uuid(organization_id):
                org_repo = OrganizationRepository(self.db_session)
                organization = await org_repo.get_by_legacy_firestore_id(organization_id)
                if not organization:
                    self.logger.warning(f"Organization {organization_id} not found")
                    return None
                org_uuid = str(organization.id)
            
            # Get knowledge sources for the organization
            # Look for web crawler type sources
            knowledge_sources = await knowledge_source_repo.get_by_organization_id(org_uuid)
            
            for source in knowledge_sources:
                if (source.crawler_service == 'lambda' and 
                    source.source_url and
                    source.source_type in ['web_crawler', 'website']):
                    
                    self.logger.debug(f"Found web_crawler URL: {source.source_url}")
                    return source.source_url
            
            self.logger.debug("No web_crawler sources found for organization")
            return None
                
        except Exception as e:
            self.logger.error(f"Unexpected error fetching web_crawler URL: {e}", exc_info=True)
            return None
    
    def should_use_source(self, source: str, weight: float) -> bool:
        """
        Determine if a source should be used based on its weight.
        
        Args:
            source: Source name
            weight: Source weight
            
        Returns:
            True if source should be used
        """
        return weight > 0