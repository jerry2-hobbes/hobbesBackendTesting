"""
Prompt Uploader Service.

Uploads optimized prompts to Langfuse with staging labels.
"""

import logging
from typing import Optional, Any

logger = logging.getLogger(__name__)


class PromptUploader:
    """
    Uploads optimized prompts to Langfuse.
    
    Features:
    - Upload prompts with staging label
    - Preserve prompt metadata
    - Track version numbers
    """
    
    async def upload_prompt(
        self,
        prompt_name: str,
        prompt_text: str,
        label: str = "staging",
        metadata: Optional[dict] = None,
        config: Optional[dict] = None,
    ) -> tuple[bool, Optional[str]]:
        """
        Upload a prompt to Langfuse.
        
        Args:
            prompt_name: Name of the prompt
            prompt_text: Full prompt text
            label: Label to apply (default: staging)
            metadata: Optional metadata
            config: Optional config dict (e.g., organization_id, company_name)
            
        Returns:
            Tuple of (success, version_string)
        """
        try:
            from services.langfuse_service import _get_langfuse
            
            langfuse = _get_langfuse()
            if not langfuse:
                logger.error("Langfuse client not available")
                return False, None
            
            # Build labels
            labels = [label]
            if metadata:
                if metadata.get("optimization_run_id"):
                    labels.append(f"opt-run-{metadata['optimization_run_id'][:8]}")
            
            # Create prompt args
            create_args: dict[str, Any] = {
                "name": prompt_name,
                "prompt": prompt_text,
                "type": "text",
                "labels": labels,
            }
            
            # Add config if provided
            if config:
                create_args["config"] = config
            
            # Create the prompt
            prompt = langfuse.create_prompt(**create_args)
            
            version = getattr(prompt, "version", None)
            
            logger.info(f"Uploaded prompt '{prompt_name}' with label '{label}' (version: {version})")
            
            return True, str(version) if version else None
            
        except Exception as e:
            logger.error(f"Failed to upload prompt: {e}")
            return False, None
    
    async def upload_org_prompt(
        self,
        organization_id: str,
        prompt_text: str,
        company_name: Optional[str] = None,
        label: str = "staging",
        optimization_run_id: Optional[str] = None,
    ) -> tuple[bool, Optional[str], str]:
        """
        Upload an organization-specific prompt to Langfuse.
        
        Uses the standard naming convention for org prompts.
        Automatically includes config with organization metadata.
        
        Args:
            organization_id: Organization UUID
            prompt_text: Full prompt text
            company_name: Optional company name
            label: Label to apply (default: staging)
            optimization_run_id: Optional run ID for tracking
            
        Returns:
            Tuple of (success, version_string, prompt_name)
        """
        from prompt_optimizer.services.prompt_service import PromptService
        
        prompt_service = PromptService()
        prompt_name = prompt_service.get_org_prompt_name(organization_id, company_name)
        
        metadata = {}
        if optimization_run_id:
            metadata["optimization_run_id"] = optimization_run_id
        
        # Build config with organization metadata
        config = {
            "source": "prompt-optimizer",
            "organization_id": organization_id,
        }
        if company_name:
            config["company_name"] = company_name
        if optimization_run_id:
            config["optimization_run_id"] = optimization_run_id
        
        success, version = await self.upload_prompt(
            prompt_name=prompt_name,
            prompt_text=prompt_text,
            label=label,
            metadata=metadata,
            config=config,
        )
        
        return success, version, prompt_name
    
    async def promote_to_production(
        self,
        prompt_name: str,
        version: str,
    ) -> bool:
        """
        Promote a staging prompt version to production.
        
        Args:
            prompt_name: Name of the prompt
            version: Version to promote
            
        Returns:
            True if successful
        """
        try:
            from services.langfuse_service import _get_langfuse
            
            langfuse = _get_langfuse()
            if not langfuse:
                logger.error("Langfuse client not available")
                return False
            
            # Update the prompt labels
            if hasattr(langfuse, "update_prompt"):
                langfuse.update_prompt(
                    name=prompt_name,
                    version=int(version),
                    new_labels=["production", "staging"],  # Keep both
                )
                logger.info(f"Promoted prompt '{prompt_name}' version {version} to production")
                return True
            else:
                logger.warning("Langfuse client does not support update_prompt")
                return False
            
        except Exception as e:
            logger.error(f"Failed to promote prompt: {e}")
            return False
