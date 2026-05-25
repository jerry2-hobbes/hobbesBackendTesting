"""
Onboarding Video Processor Service.

Extracts business and product information from videos for agent onboarding.
Unlike GeminiVideoProcessor (which focuses on UI/UX), this service extracts
business-focused facets: product info, value propositions, features, etc.
"""

import asyncio
import json
import logging
import os
import tempfile
import time
import requests
from typing import Dict, Any, Optional, List

import google.genai as genai
from onboarding.services.interview_planner_service import (
    COMPANY_PROMPT_FIELD,
    TOOLS_POLICY_FIELD,
    normalize_prompt_confidence_fields,
)

# Maximum video file size: 500 MB
MAX_VIDEO_FILE_BYTES = 500 * 1024 * 1024

# Gemini rate limit retry settings
GEMINI_MAX_RETRIES = 3
GEMINI_BASE_RETRY_DELAY = 5  # seconds

logger = logging.getLogger(__name__)


class OnboardingVideoProcessor:
    """Processes videos to extract business/product information for agent configuration."""

    def __init__(self):
        """Initialize the video processor with Gemini client."""
        self.api_key = os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables")
        self.client = genai.Client(api_key=self.api_key)

    async def process_video(
        self,
        video_url: str,
        video_storage_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Process video to extract business information and facets.

        Args:
            video_url: URL to the video file (Supabase storage or direct URL)
            video_storage_path: Optional storage path for reference

        Returns:
            Dictionary with status, facets, completeness_score, field_confidence_mapping
        """
        try:
            logger.info(f"Processing onboarding video: {video_url}")

            # Step 1: Analyze video with Gemini
            raw_analysis = await self._analyze_video_with_gemini(video_url)

            if not raw_analysis:
                return {
                    "status": "failed",
                    "error": "Failed to analyze video with Gemini",
                    "facets": None,
                    "completeness_score": 0.0,
                    "field_confidence_mapping": {}
                }

            # Step 2: Extract structured facets from analysis
            facets = await self._extract_facets(raw_analysis)

            # Step 3: Calculate completeness score
            completeness_score = self.calculate_completeness_score(facets)

            # Step 4: Map facets to agent template field confidence
            field_confidence = self.map_facets_to_agent_fields(facets)

            logger.info(
                f"Video processing complete. Completeness: {completeness_score:.2f}, "
                f"Fields mapped: {len(field_confidence)}"
            )

            return {
                "status": "completed",
                "facets": facets,
                "completeness_score": completeness_score,
                "field_confidence_mapping": field_confidence,
                "raw_analysis": raw_analysis
            }

        except Exception as e:
            logger.error(f"Error processing video: {e}", exc_info=True)
            return {
                "status": "failed",
                "error": str(e),
                "facets": None,
                "completeness_score": 0.0,
                "field_confidence_mapping": {}
            }

    async def _analyze_video_with_gemini(self, video_url: str) -> Optional[str]:
        """
        Upload video to Gemini and perform initial analysis.

        Args:
            video_url: URL to download the video

        Returns:
            Raw analysis text from Gemini
        """
        temp_video_path = None
        uploaded_file = None

        try:
            logger.info(f"Downloading video from: {video_url}")

            # Download video to temporary file using streaming to avoid
            # buffering the entire file in RAM.
            with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as temp_file:
                temp_video_path = temp_file.name
                response = requests.get(video_url, timeout=300, stream=True)
                response.raise_for_status()
                downloaded_bytes = 0
                try:
                    for chunk in response.iter_content(chunk_size=8 * 1024 * 1024):
                        downloaded_bytes += len(chunk)
                        if downloaded_bytes > MAX_VIDEO_FILE_BYTES:
                            raise ValueError(
                                f"Video file exceeds {MAX_VIDEO_FILE_BYTES // (1024 * 1024)}MB limit. "
                                "Please use a shorter or lower-resolution video."
                            )
                        temp_file.write(chunk)
                finally:
                    response.close()

            logger.info(f"Downloaded video to: {temp_video_path} ({downloaded_bytes // (1024 * 1024)}MB)")

            # Upload to Gemini
            uploaded_file = self.client.files.upload(file=temp_video_path)
            logger.info(f"Uploaded to Gemini: {uploaded_file.name}")

            # Wait for file to become active
            max_wait_time = 300  # 5 minutes
            wait_time = 0

            while wait_time < max_wait_time:
                file_info = self.client.files.get(name=uploaded_file.name)
                logger.debug(f"File state: {file_info.state}")

                if file_info.state == "ACTIVE":
                    logger.info("File is active and ready")
                    break
                elif file_info.state == "FAILED":
                    raise Exception(f"Gemini file processing failed: {file_info.state}")

                await asyncio.sleep(10)
                wait_time += 10

            if wait_time >= max_wait_time:
                raise Exception("Video file did not become active within timeout")

            # Generate business-focused analysis with retry for rate limits
            prompt = self._get_business_analysis_prompt()

            last_error: Exception | None = None
            for attempt in range(GEMINI_MAX_RETRIES):
                try:
                    response = self.client.models.generate_content(
                        model="gemini-3.1-pro-preview",
                        contents=[uploaded_file, prompt]
                    )
                    return response.text
                except Exception as gen_err:
                    error_str = str(gen_err)
                    if "RESOURCE_EXHAUSTED" in error_str or "429" in error_str:
                        last_error = gen_err
                        delay = GEMINI_BASE_RETRY_DELAY * (2 ** attempt)
                        logger.warning(
                            "Gemini rate limit during analysis, retrying in %ds (attempt %d/%d)",
                            delay, attempt + 1, GEMINI_MAX_RETRIES,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise

            raise Exception(
                f"Gemini rate limit exceeded after {GEMINI_MAX_RETRIES} retries: {last_error}"
            )

        except requests.RequestException as e:
            logger.error(f"Failed to download video: {e}")
            raise
        except Exception as e:
            logger.error(f"Error in Gemini video analysis: {e}")
            raise
        finally:
            # Cleanup temporary file
            if temp_video_path and os.path.exists(temp_video_path):
                try:
                    os.unlink(temp_video_path)
                    logger.debug(f"Cleaned up temp file: {temp_video_path}")
                except Exception as e:
                    logger.warning(f"Failed to cleanup temp file: {e}")

            # Delete uploaded file from Gemini
            if uploaded_file:
                try:
                    self.client.files.delete(name=uploaded_file.name)
                    logger.debug(f"Deleted Gemini file: {uploaded_file.name}")
                except Exception as e:
                    logger.warning(f"Failed to delete Gemini file: {e}")

    def _get_business_analysis_prompt(self) -> str:
        """Get the prompt for business-focused video analysis."""
        return """
You are an expert business analyst extracting comprehensive product and company information from a video.
This video may be a sales demo, product walkthrough, promotional video, or training content.

Your goal is to extract ALL business-relevant information that would help configure an AI sales assistant.
Focus on understanding the product, company, value proposition, and how it should be sold.

## Extract the following information:

### 1. Product Information
- What is the product/service name?
- What does it do? (core functionality)
- What category/industry does it serve?
- What is its primary function or use case?

### 2. Value Propositions
- What are the main benefits highlighted?
- What problems does it solve?
- What evidence or proof points are mentioned?
- What makes it different from alternatives?

### 3. Features
- List all features demonstrated or mentioned
- For each feature, note:
  - Feature name
  - What it does
  - Who benefits from it
  - When in the video it was mentioned (approximate timestamp description)

### 4. Use Cases
- What scenarios or use cases are shown?
- Who is using the product in these scenarios?
- What problems are being solved?

### 5. Target Audience
- Who is this product for? (job titles, company types)
- What company sizes are targeted (startup, SMB, enterprise)?
- What industries or verticals?
- What pain points do these users have?

### 6. Messaging & Tone
- How does the presenter/narrator talk about the product?
- What tone is used (professional, friendly, technical, casual)?
- What key phrases or taglines are used?
- How is the product positioned in the market?

### 7. Pricing (if mentioned)
- What pricing model is mentioned (subscription, usage-based, one-time, freemium)?
- Are any specific tiers or prices mentioned?
- Any pricing-related selling points?

### 8. Objections & Responses
- Are any potential objections addressed?
- How are concerns about cost, complexity, or competition handled?
- What reassurances are provided?

### 9. Integrations
- What other tools or platforms does it integrate with?
- What data sources or APIs are mentioned?

### 10. Calls to Action
- What actions are users encouraged to take?
- Are there any demos, trials, or meetings mentioned?
- What are the next steps suggested?

### 11. Additional Context
- Company background or history mentioned
- Social proof (customer names, testimonials, case studies)
- Demo flow or typical sales process shown

Please be thorough and extract as much relevant information as possible.
Include timestamps or descriptions of when information appeared when relevant.
If something is not clearly mentioned, note that it was not discussed.

Provide your analysis in a clear, organized format following these sections.
"""

    async def _extract_facets(self, raw_analysis: str) -> Dict[str, Any]:
        """
        Extract structured facets from raw Gemini analysis.

        Args:
            raw_analysis: Raw analysis text from Gemini

        Returns:
            Structured facets dictionary
        """
        try:
            extraction_prompt = f"""
You are a data extraction expert. Parse the following video analysis and extract structured JSON data.

Analysis to parse:
---
{raw_analysis}
---

Extract and return ONLY a valid JSON object with this exact structure:

{{
    "document_type": "demo_video|pitch_deck|case_study|sales_collateral|support_docs|other",
    "summary": "A 3-5 sentence summary of what this video covers, its key points, and its purpose",
    "product": {{
        "name": "Product name or null if not found",
        "description": "What the product does",
        "category": "Industry/category",
        "primary_function": "Core functionality"
    }},
    "value_propositions": [
        {{"statement": "value prop statement", "benefit": "specific benefit", "evidence": "proof point if any"}}
    ],
    "features": [
        {{"name": "feature name", "description": "what it does", "use_case": "who benefits", "mentioned_at": "when mentioned"}}
    ],
    "use_cases": [
        {{"scenario": "use case scenario", "solution": "how product helps", "persona": "who uses it"}}
    ],
    "target_audience": {{
        "primary_personas": ["job titles or roles"],
        "company_size": "startup/SMB/enterprise/all",
        "industries": ["industry names"],
        "pain_points": ["problems they have"]
    }},
    "messaging": {{
        "tone": "professional|casual|technical|friendly",
        "key_phrases": ["important phrases used"],
        "positioning": "how product is positioned",
        "differentiators": ["what makes it different"]
    }},
    "pricing": {{
        "model": "subscription|usage-based|one-time|freemium|not mentioned",
        "tiers_mentioned": ["tier names if any"],
        "pricing_info": "any specific pricing details"
    }},
    "objections": [
        {{"objection": "potential concern", "response": "how it was addressed"}}
    ],
    "integrations": ["tool or platform names"],
    "calls_to_action": ["CTAs mentioned"],
    "additional_context": {{
        "company_background": "company info mentioned",
        "social_proof": ["customer names, testimonials"],
        "demo_flow": "description of demo flow shown"
    }}
}}

Important:
- Return ONLY valid JSON, no markdown code blocks
- Use null for missing string values
- Use empty arrays [] for missing list values
- Be thorough but only include information actually mentioned
"""

            response = self.client.models.generate_content(
                model="gemini-3.1-pro-preview",
                contents=extraction_prompt
            )

            # Parse JSON response
            json_text = response.text.strip()

            # Clean up markdown formatting if present
            if json_text.startswith("```json"):
                json_text = json_text[7:]
            if json_text.startswith("```"):
                json_text = json_text[3:]
            if json_text.endswith("```"):
                json_text = json_text[:-3]

            facets = json.loads(json_text.strip())

            logger.info(f"Extracted facets with {len(facets.get('features', []))} features")
            return facets

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse facets JSON: {e}")
            return self._get_empty_facets()
        except Exception as e:
            logger.error(f"Error extracting facets: {e}")
            return self._get_empty_facets()

    def _get_empty_facets(self) -> Dict[str, Any]:
        """Return empty facets structure."""
        return {
            "product": {"name": None, "description": None, "category": None, "primary_function": None},
            "value_propositions": [],
            "features": [],
            "use_cases": [],
            "target_audience": {"primary_personas": [], "company_size": None, "industries": [], "pain_points": []},
            "messaging": {"tone": None, "key_phrases": [], "positioning": None, "differentiators": []},
            "pricing": {"model": "not mentioned", "tiers_mentioned": [], "pricing_info": None},
            "objections": [],
            "integrations": [],
            "calls_to_action": [],
            "additional_context": {"company_background": None, "social_proof": [], "demo_flow": None}
        }

    def calculate_completeness_score(self, facets: Dict[str, Any]) -> float:
        """
        Calculate how complete the extracted facets are.

        Args:
            facets: Extracted facets dictionary

        Returns:
            Completeness score from 0.0 to 1.0
        """
        scores = []

        # Product info (weight: 20%)
        product = facets.get("product", {})
        product_score = 0
        if product.get("name"):
            product_score += 0.3
        if product.get("description"):
            product_score += 0.4
        if product.get("primary_function"):
            product_score += 0.3
        scores.append(("product", product_score, 0.20))

        # Value propositions (weight: 15%)
        value_props = facets.get("value_propositions", [])
        vp_score = min(1.0, len(value_props) / 3)  # 3+ value props = full score
        scores.append(("value_props", vp_score, 0.15))

        # Features (weight: 15%)
        features = facets.get("features", [])
        features_score = min(1.0, len(features) / 5)  # 5+ features = full score
        scores.append(("features", features_score, 0.15))

        # Use cases (weight: 10%)
        use_cases = facets.get("use_cases", [])
        use_cases_score = min(1.0, len(use_cases) / 3)
        scores.append(("use_cases", use_cases_score, 0.10))

        # Target audience (weight: 15%)
        audience = facets.get("target_audience", {})
        audience_score = 0
        if audience.get("primary_personas"):
            audience_score += 0.4
        if audience.get("industries"):
            audience_score += 0.3
        if audience.get("pain_points"):
            audience_score += 0.3
        scores.append(("audience", audience_score, 0.15))

        # Messaging (weight: 10%)
        messaging = facets.get("messaging", {})
        messaging_score = 0
        if messaging.get("tone"):
            messaging_score += 0.4
        if messaging.get("key_phrases"):
            messaging_score += 0.3
        if messaging.get("positioning"):
            messaging_score += 0.3
        scores.append(("messaging", messaging_score, 0.10))

        # Objections (weight: 10%)
        objections = facets.get("objections", [])
        objections_score = min(1.0, len(objections) / 3)
        scores.append(("objections", objections_score, 0.10))

        # Integrations (weight: 5%)
        integrations = facets.get("integrations", [])
        integrations_score = min(1.0, len(integrations) / 3)
        scores.append(("integrations", integrations_score, 0.05))

        # Calculate weighted average
        total_score = sum(score * weight for _, score, weight in scores)

        return round(total_score, 3)

    def map_facets_to_agent_fields(self, facets: Dict[str, Any]) -> Dict[str, float]:
        """
        Map extracted facets to OnboardingAgentTemplate field confidence scores.

        Args:
            facets: Extracted facets dictionary

        Returns:
            Dictionary mapping field names to confidence scores (0.0 - 1.0)
        """
        confidence = {}
        product = facets.get("product", {})
        value_props = facets.get("value_propositions", [])
        features = facets.get("features", [])
        audience = facets.get("target_audience", {})
        messaging = facets.get("messaging", {})
        objections = facets.get("objections", [])
        integrations = facets.get("integrations", [])
        additional = facets.get("additional_context", {})

        # Company coaching block
        if product.get("description") and product.get("primary_function"):
            confidence[COMPANY_PROMPT_FIELD] = 0.8
        elif product.get("description"):
            confidence[COMPANY_PROMPT_FIELD] = 0.5
        else:
            confidence[COMPANY_PROMPT_FIELD] = 0.1

        # company_name field
        if product.get("name") or additional.get("company_background"):
            confidence["company_name"] = 0.7
        else:
            confidence["company_name"] = 0.1

        # Objections and FAQs contribute to the editable company block
        if len(objections) >= 3:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.6)
        elif len(objections) > 0:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.3)

        # Demo flow and use cases inform both the editable company block and org tool preferences
        use_cases = facets.get("use_cases", [])
        if additional.get("demo_flow") and len(use_cases) >= 2:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.6)
            confidence[TOOLS_POLICY_FIELD] = 0.6
        elif additional.get("demo_flow") or len(use_cases) >= 2:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.4)
            confidence[TOOLS_POLICY_FIELD] = 0.4
        else:
            confidence[TOOLS_POLICY_FIELD] = 0.1

        # Target audience -> ICP guidance
        if audience.get("primary_personas") and audience.get("pain_points"):
            confidence["icp_criteria"] = 0.5
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.4)
        elif audience.get("primary_personas") or audience.get("pain_points"):
            confidence["icp_criteria"] = 0.3
        else:
            confidence["icp_criteria"] = 0.1

        # Objections also strengthen the company block
        if len(objections) >= 3:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.7)
        elif len(objections) > 0:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.4)

        # Integrations inform the company block
        if len(integrations) >= 5:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.8)
        elif len(integrations) >= 2:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.5)
        elif len(integrations) > 0:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.3)

        # tone field (from messaging)
        if messaging.get("tone"):
            confidence["tone"] = 0.7
        else:
            confidence["tone"] = 0.2

        # Calls to action support next-step guidance
        ctas = facets.get("calls_to_action", [])
        if ctas:
            confidence["calendar_link"] = 0.4
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0.0), 0.3)
        else:
            confidence["calendar_link"] = 0.1

        # Entry modal fields (need branding discussion)
        confidence["entry_modal_title"] = 0.2 if product.get("name") else 0.1
        confidence["entry_modal_description"] = 0.2 if product.get("description") else 0.1

        return normalize_prompt_confidence_fields(confidence)
