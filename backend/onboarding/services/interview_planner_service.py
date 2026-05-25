"""
Interview Planner Service.

Analyzes processed assets and generates an interview rubric with topics,
questions, and confidence tracking for each OnboardingAgentTemplate field.
"""

import logging
from typing import Dict, Any, List, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.models.organization_knowledge_asset import OrganizationKnowledgeAsset

logger = logging.getLogger(__name__)

COMPANY_PROMPT_FIELD = "company_prompt_body"
TOOLS_POLICY_FIELD = "tools_policy_prompt"


def normalize_prompt_confidence_fields(confidence: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Validate and deduplicate confidence scores, keeping the max per field."""
    normalized: Dict[str, float] = {}
    for raw_key, raw_value in (confidence or {}).items():
        if not isinstance(raw_value, (int, float)):
            continue
        key = str(raw_key)
        value = float(raw_value)
        normalized[key] = max(normalized.get(key, 0.0), value)

    return normalized


# ========================================
# INTERVIEW TOPICS DEFINITION
# ========================================

# Each topic maps to specific SalesAgent/Template fields
# and has base questions to guide the interview
INTERVIEW_TOPICS = [
    {
        "id": "product_overview",
        "name": "Product Overview",
        "description": "Understanding your product and company",
        "target_fields": [COMPANY_PROMPT_FIELD, "company_name", "agent_name"],
        "base_confidence_from_assets": 0.7,
        "initial_questions": [
            {
                "question": "Can you describe your product in a few sentences? What problem does it solve and who is it for?",
                "follow_ups": [
                    "What makes your product different from alternatives?",
                    "What's the main value proposition you want to communicate?",
                ]
            },
            {
                "question": "What name would you like your AI sales agent to use when talking to prospects?",
                "follow_ups": [
                    "Should the agent have a specific personality or tone?",
                ]
            },
        ],
        "extraction_hints": ["product name", "value proposition", "target market", "key differentiators"]
    },
    {
        "id": "customer_questions",
        "name": "Customer Questions",
        "description": "Common questions prospects ask",
        "target_fields": [COMPANY_PROMPT_FIELD, "pricing_summary"],
        "base_confidence_from_assets": 0.5,
        "initial_questions": [
            {
                "question": "What are the most common questions prospects ask during sales conversations?",
                "follow_ups": [
                    "What questions do you wish prospects would ask?",
                    "Are there any technical questions that come up frequently?",
                ]
            },
            {
                "question": "What pricing questions do prospects typically ask? How do you handle them?",
                "follow_ups": [
                    "Are there any pricing details the agent should or shouldn't share?",
                ]
            },
        ],
        "extraction_hints": ["FAQ", "common questions", "pricing questions", "technical questions"]
    },
    {
        "id": "sales_process",
        "name": "Sales Process",
        "description": "Your sales flow and booking process",
        "target_fields": [COMPANY_PROMPT_FIELD, "calendar_link"],
        "base_confidence_from_assets": 0.4,
        "initial_questions": [
            {
                "question": "Walk me through your ideal sales conversation flow. What steps should the agent guide prospects through?",
                "follow_ups": [
                    "What discovery questions should the agent ask?",
                    "At what point should the agent try to book a meeting?",
                ]
            },
            {
                "question": "What does a qualified lead look like for you? What criteria should be met before booking?",
                "follow_ups": [
                    "Do you have a calendar link or booking system the agent should direct people to?",
                ]
            },
        ],
        "extraction_hints": ["sales process", "qualification criteria", "booking flow", "demo process", "example conversations", "sample interactions"]
    },
    {
        "id": "product_demos",
        "name": "Product Demos",
        "description": "How uploaded product demos should be used",
        "target_fields": [COMPANY_PROMPT_FIELD, TOOLS_POLICY_FIELD],
        "base_confidence_from_assets": 0.5,
        "initial_questions": [
            {
                "question": "Thinking about the product demos you've uploaded, which workflows or moments are most important for prospects to see first?",
                "follow_ups": [
                    "Which demo paths are best for different buyer types or use cases?",
                    "Are there any clips or workflows the agent should avoid unless specifically asked?",
                ]
            },
            {
                "question": "How should the agent talk through those demos? What should it emphasize before, during, and after showing the product?",
                "follow_ups": [
                    "What key takeaways should the agent reinforce after each demo segment?",
                    "How should the agent decide what to show next based on what the prospect says?",
                ]
            },
        ],
        "extraction_hints": ["demo strategy", "demo path", "what to show", "narration guidance", "feature emphasis", "demo sequencing"]
    },
    {
        "id": "ideal_customer",
        "name": "Ideal Customer",
        "description": "Who you're trying to reach",
        "target_fields": [COMPANY_PROMPT_FIELD, "icp_criteria"],
        "base_confidence_from_assets": 0.1,
        "initial_questions": [
            {
                "question": "Describe your ideal customer profile (ICP). What company size, industry, or role are you targeting?",
                "follow_ups": [
                    "What pain points do your best customers typically have?",
                    "What signals indicate someone is a good fit vs. a poor fit?",
                ]
            },
            {
                "question": "What qualifying questions should the agent ask to determine if someone is a good fit?",
                "follow_ups": [
                    "Are there any deal-breakers that should disqualify a prospect?",
                ]
            },
        ],
        "extraction_hints": ["ICP", "target audience", "qualification criteria", "buyer persona"]
    },
    {
        "id": "objections",
        "name": "Objection Handling",
        "description": "Common pushback and how to handle it",
        "target_fields": [COMPANY_PROMPT_FIELD],
        "base_confidence_from_assets": 0.3,
        "initial_questions": [
            {
                "question": "What are the most common objections or concerns prospects raise? How do you typically handle them?",
                "follow_ups": [
                    "How do you handle pricing objections?",
                    "What do you say when someone mentions a competitor?",
                ]
            },
            {
                "question": "Are there any topics the agent should avoid or be careful about?",
                "follow_ups": [
                    "What should the agent do if asked something it can't answer?",
                ]
            },
        ],
        "extraction_hints": ["objections", "concerns", "competitor mentions", "sensitive topics"]
    },
    {
        "id": "technical",
        "name": "Technical Details",
        "description": "Integrations and technical capabilities",
        "target_fields": [COMPANY_PROMPT_FIELD, "privacy_compliance"],
        "base_confidence_from_assets": 0.8,
        "initial_questions": [
            {
                "question": "What integrations does your product offer? (CRM, APIs, third-party tools)",
                "follow_ups": [
                    "Are there any technical requirements or limitations prospects should know about?",
                ]
            },
        ],
        "extraction_hints": ["integrations", "APIs", "technical requirements", "compatibility"]
    },
    {
        "id": "branding",
        "name": "Branding & Messaging",
        "description": "How you want to be perceived",
        "target_fields": [
            COMPANY_PROMPT_FIELD,
            "tone",
            "response_style"
        ],
        "base_confidence_from_assets": 0.2,
        "initial_questions": [
            {
                "question": "How would you like the agent to greet prospects when they first interact?",
                "follow_ups": [
                    "What tone should the agent use? (Professional, friendly, casual, technical)",
                ]
            },
        ],
        "extraction_hints": ["brand voice", "tone", "greeting", "call-to-action"]
    },
    {
        "id": "pricing",
        "name": "Pricing",
        "description": "Pricing model, tiers, and disclosure policy",
        "target_fields": [COMPANY_PROMPT_FIELD, "pricing_summary", "pricing_disclosure_status"],
        "base_confidence_from_assets": 0.3,
        "initial_questions": [
            {
                "question": "Can you walk me through your pricing model? What tiers or plans do you offer?",
                "follow_ups": [
                    "Are there any pricing details the agent should or shouldn't share with prospects?",
                    "How should the agent handle requests for discounts or custom pricing?",
                ]
            },
            {
                "question": "How do you want the agent to respond when prospects ask about pricing compared to competitors?",
                "follow_ups": [
                    "Are there specific competitors whose pricing comes up often?",
                ]
            },
        ],
        "extraction_hints": ["pricing model", "pricing tiers", "discounts", "competitor pricing", "pricing objections"]
    },
]


# Maps interview topic IDs → synthesis JSONB section keys relevant to each topic.
# Used by the sidebar to show contextual knowledge when a topic is active.
# Synthesis keys: company_profile, positioning, product_understanding, customer_context,
#                 sales_context, messaging, demo_strategy, confidence_assessment, source_map
TOPIC_SYNTHESIS_SECTIONS: Dict[str, List[str]] = {
    "product_overview": ["company_profile", "product_understanding"],
    "customer_questions": ["product_understanding", "sales_context"],
    "sales_process": ["sales_context", "demo_strategy"],
    "product_demos": ["demo_strategy", "product_understanding"],
    "ideal_customer": ["customer_context", "positioning"],
    "objections": ["sales_context", "positioning"],
    "technical": ["product_understanding"],
    "branding": ["messaging", "company_profile"],
    "pricing": ["sales_context"],
}


# All template fields that need confidence tracking
TEMPLATE_FIELDS = [
    # Identity
    "name", "description", "agent_name", "company_name",
    "contact_email", "recap_email",
    # Personality
    "tone", "response_style", "language",
    # Prompt blocks (block-based architecture)
    COMPANY_PROMPT_FIELD, TOOLS_POLICY_FIELD,
    # Structured business fields that remain editable independently
    "calendar_link", "icp_criteria", "pricing_summary",
    "pricing_disclosure_status", "features", "use_cases",
    "partners", "clients", "privacy_compliance",
    # Entry modal
    "entry_modal_title", "entry_modal_description", "entry_modal_button_text",
]


class InterviewPlannerService:
    """
    Service for generating interview plans based on processed assets.

    Analyzes asset facets to calculate initial confidence scores and
    generates a customized interview rubric to fill knowledge gaps.
    """

    def __init__(self, db_session: AsyncSession):
        """
        Initialize the planner service.

        Args:
            db_session: SQLAlchemy async database session
        """
        self.db_session = db_session
        self.repository = OnboardingRepository(db_session)

    async def generate_interview_rubric(
        self,
        session_id: UUID
    ) -> Dict[str, Any]:
        """
        Generate an interview rubric based on processed assets.

        Args:
            session_id: The onboarding session UUID

        Returns:
            Interview rubric with topics, questions, and initial confidence
        """
        logger.info(f"Generating interview rubric for session {session_id}")

        # Get session and resolve assets via interviewer's knowledge_asset_ids
        session = await self.repository.get_session_by_id(session_id)
        if not session:
            raise ValueError(f"Session {session_id} not found")

        assets: List[OrganizationKnowledgeAsset] = []
        interviewer = None
        if session.interviewer_id:
            interviewer = await self.repository.get_interviewer_by_id(session.interviewer_id)
            if interviewer and interviewer.knowledge_asset_ids:
                asset_repo = KnowledgeAssetRepository(self.db_session)
                assets = await asset_repo.get_by_ids(
                    interviewer.knowledge_asset_ids, interviewer.organization_id
                )
        profile_confidence = (
            interviewer.knowledge_profile.confidence_by_area
            if interviewer and getattr(interviewer, "knowledge_profile", None) else {}
        ) or {}
        profile_open_questions = (
            interviewer.knowledge_profile.open_questions
            if interviewer and getattr(interviewer, "knowledge_profile", None) else []
        ) or []

        completed_assets = [a for a in assets if a.processing_status == "completed"]

        # Calculate initial confidence from asset facets
        initial_confidence = await self._calculate_initial_confidence(completed_assets)
        for field, score in profile_confidence.items():
            if field in initial_confidence and isinstance(score, (int, float)):
                initial_confidence[field] = max(initial_confidence[field], float(score))

        # Identify knowledge gaps (fields with low confidence)
        knowledge_gaps = self._identify_knowledge_gaps(initial_confidence)
        unresolved_questions_by_topic = self._collect_unresolved_questions_by_topic(
            existing_open_questions=profile_open_questions,
        )

        # Build customized topic list based on gaps and any extracted video context
        combined_facets = self._combine_asset_facets(completed_assets)
        demo_video_facets = (
            ((interviewer.facets or {}).get("demo_video_context") if interviewer and interviewer.facets else None)
            or (interviewer.video_overview or {}).get("facets") if interviewer and interviewer.video_overview else None
        )
        topics = self._build_topic_list(
            initial_confidence,
            knowledge_gaps,
            facets=combined_facets,
            demo_video_facets=demo_video_facets,
            unresolved_questions_by_topic=unresolved_questions_by_topic,
        )

        # Create the rubric
        rubric = {
            "topics": topics,
            "initial_confidence": initial_confidence,
            "knowledge_gaps": knowledge_gaps,
            "total_topics": len(topics),
            "asset_summary": self._summarize_assets(completed_assets),
        }
        if profile_open_questions:
            rubric["canonical_open_questions"] = profile_open_questions

        logger.info(
            f"Generated rubric with {len(topics)} topics, "
            f"{len(knowledge_gaps)} knowledge gaps"
        )

        return rubric

    async def _calculate_initial_confidence(
        self,
        assets: List[OrganizationKnowledgeAsset]
    ) -> Dict[str, float]:
        """
        Calculate initial confidence scores from asset facets.

        Args:
            assets: List of processed assets

        Returns:
            Dictionary mapping field names to confidence scores (0.0 - 1.0)
        """
        confidence = {field: 0.0 for field in TEMPLATE_FIELDS}

        if not assets:
            logger.warning("No processed assets for confidence calculation")
            return confidence

        # Aggregate facets from all assets
        for asset in assets:
            facets = asset.facets or {}
            asset_confidence = normalize_prompt_confidence_fields(
                self._map_facets_to_confidence(facets, asset.asset_type)
            )

            # Merge with existing confidence (take max)
            for field, score in asset_confidence.items():
                if field in confidence:
                    confidence[field] = max(confidence[field], score)

        # Apply topic base confidence for fields not covered by assets
        for topic in INTERVIEW_TOPICS:
            base_conf = topic["base_confidence_from_assets"]
            for field in topic["target_fields"]:
                if field in confidence and confidence[field] < base_conf * 0.5:
                    # Only apply base if current confidence is very low
                    confidence[field] = max(confidence[field], base_conf * 0.3)

        logger.debug(f"Initial confidence: {confidence}")
        return confidence

    def _map_facets_to_confidence(
        self,
        facets: Dict[str, Any],
        asset_type: str
    ) -> Dict[str, float]:
        """
        Map asset facets to field confidence scores.

        Args:
            facets: Extracted facets from an asset
            asset_type: Type of asset (sales_deck, video, url)

        Returns:
            Dictionary mapping fields to confidence scores
        """
        confidence = {}

        # Product information
        product = facets.get("product", {})
        if product.get("description") and product.get("primary_function"):
            confidence[COMPANY_PROMPT_FIELD] = 0.8
        elif product.get("description"):
            confidence[COMPANY_PROMPT_FIELD] = 0.5

        if product.get("name"):
            confidence["company_name"] = 0.7

        # Value propositions -> product description
        value_props = facets.get("value_propositions", [])
        if len(value_props) >= 3:
            confidence[COMPANY_PROMPT_FIELD] = max(
                confidence.get(COMPANY_PROMPT_FIELD, 0),
                0.75
            )

        # Features -> company block / structured feature confidence
        features = facets.get("features", [])
        if len(features) >= 5:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.6)
            confidence["features"] = 0.7
        elif len(features) >= 2:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.4)
            confidence["features"] = 0.5

        # Objections -> company block
        objections = facets.get("objections", [])
        if len(objections) >= 5:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.7)
        elif len(objections) >= 2:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.4)

        # Target audience -> ICP + company block
        target = facets.get("target_audience", {})
        if target.get("primary_personas") and target.get("pain_points"):
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.6)
            confidence["icp_criteria"] = 0.6
        elif target.get("primary_personas"):
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.3)
            confidence["icp_criteria"] = 0.4

        # Integrations -> company block
        integrations = facets.get("integrations", [])
        if len(integrations) >= 3:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.8)
        elif integrations:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.5)

        # Messaging -> tone
        messaging = facets.get("messaging", {})
        if messaging.get("tone"):
            confidence["tone"] = 0.6

        # Use cases -> company block / structured use-cases confidence
        use_cases = facets.get("use_cases", [])
        if len(use_cases) >= 3:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.5)
            confidence["use_cases"] = 0.6
        elif use_cases:
            confidence["use_cases"] = 0.4

        # Pricing info
        pricing = facets.get("pricing", {})
        if pricing.get("model") and pricing.get("model") != "not mentioned":
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.5)
            confidence["pricing_summary"] = 0.5

        # CTAs -> company block / calendar flow
        ctas = facets.get("calls_to_action", [])
        if ctas:
            confidence[COMPANY_PROMPT_FIELD] = max(confidence.get(COMPANY_PROMPT_FIELD, 0), 0.4)
            confidence["calendar_link"] = 0.3

        return confidence

    def _identify_knowledge_gaps(
        self,
        confidence: Dict[str, float]
    ) -> List[Dict[str, Any]]:
        """
        Identify fields with low confidence that need interview attention.

        Args:
            confidence: Current confidence scores

        Returns:
            List of knowledge gaps with field info and priority
        """
        gaps = []

        # Threshold for considering a field a "gap"
        LOW_CONFIDENCE_THRESHOLD = 0.5

        for field, score in confidence.items():
            if score < LOW_CONFIDENCE_THRESHOLD:
                # Find which topic this field belongs to
                topic_id = None
                topic_name = None
                for topic in INTERVIEW_TOPICS:
                    if field in topic["target_fields"]:
                        topic_id = topic["id"]
                        topic_name = topic["name"]
                        break

                gaps.append({
                    "field": field,
                    "current_confidence": score,
                    "priority": "high" if score < 0.2 else "medium",
                    "topic_id": topic_id,
                    "topic_name": topic_name,
                })

        # Sort by priority (high first) then by confidence (lowest first)
        gaps.sort(key=lambda g: (0 if g["priority"] == "high" else 1, g["current_confidence"]))

        return gaps

    def _build_topic_list(
        self,
        confidence: Dict[str, float],
        gaps: List[Dict[str, Any]],
        facets: Optional[Dict[str, Any]] = None,
        demo_video_facets: Optional[Dict[str, Any]] = None,
        unresolved_questions_by_topic: Optional[Dict[str, List[str]]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Build the topic list in canonical definition order.

        Uses the INTERVIEW_TOPICS definition order as the natural interview
        flow. Only uses confidence to skip topics that are already
        well-understood (>= 0.8), not to reorder.

        Args:
            confidence: Current confidence scores
            gaps: Identified knowledge gaps

        Returns:
            Ordered list of topics for the interview
        """
        topics = []
        unresolved_questions_by_topic = unresolved_questions_by_topic or {}
        focused_topic_ids = set(unresolved_questions_by_topic.keys())

        for topic in INTERVIEW_TOPICS:
            if topic["id"] == "product_demos" and not self._has_demo_video_context(demo_video_facets):
                logger.debug("Skipping topic product_demos - no video context available")
                continue

            # Calculate topic's current confidence
            field_scores = [
                confidence.get(f, 0)
                for f in topic["target_fields"]
            ]
            topic_confidence = sum(field_scores) / len(field_scores) if field_scores else 0
            unresolved_questions = unresolved_questions_by_topic.get(topic["id"], [])

            if focused_topic_ids and topic["id"] not in focused_topic_ids:
                logger.debug(
                    "Skipping topic %s - follow-up mode is focused on unresolved canonical questions",
                    topic["id"],
                )
                continue

            # Skip topics with very high confidence (>= 0.8)
            if topic_confidence >= 0.8 and not unresolved_questions:
                logger.debug(f"Skipping topic {topic['id']} - confidence {topic_confidence:.2f}")
                continue

            # Build the topic entry
            topic_entry = {
                "id": topic["id"],
                "name": topic["name"],
                "description": topic["description"],
                "target_fields": topic["target_fields"],
                "current_confidence": topic_confidence,
                "questions": self._build_topic_questions(
                    topic,
                    facets=facets,
                    demo_video_facets=demo_video_facets,
                    unresolved_questions=unresolved_questions,
                ),
                "extraction_hints": topic["extraction_hints"],
            }
            if unresolved_questions:
                topic_entry["forced_by_open_questions"] = True
            topics.append(topic_entry)

        return topics

    def _summarize_assets(
        self,
        assets: List[OrganizationKnowledgeAsset]
    ) -> Dict[str, Any]:
        """
        Create a summary of processed assets for context.

        Args:
            assets: List of processed assets

        Returns:
            Summary dictionary
        """
        summary = {
            "total_count": len(assets),
            "by_type": {},
            "key_info_extracted": [],
        }

        for asset in assets:
            asset_type = asset.asset_type
            summary["by_type"][asset_type] = summary["by_type"].get(asset_type, 0) + 1

            # Extract key info from facets
            facets = asset.facets or {}

            if facets.get("product", {}).get("name"):
                summary["key_info_extracted"].append(
                    f"Product: {facets['product']['name']}"
                )

            if facets.get("value_propositions"):
                vp_count = len(facets["value_propositions"])
                summary["key_info_extracted"].append(
                    f"{vp_count} value proposition(s)"
                )

            if facets.get("features"):
                feat_count = len(facets["features"])
                summary["key_info_extracted"].append(
                    f"{feat_count} feature(s)"
                )

            if facets.get("objections"):
                obj_count = len(facets["objections"])
                summary["key_info_extracted"].append(
                    f"{obj_count} objection response(s)"
                )

        # Deduplicate
        summary["key_info_extracted"] = list(set(summary["key_info_extracted"]))

        return summary

    def generate_rubric_from_facets(
        self,
        facets: Dict[str, Any],
        synthesis: Optional[Dict[str, Any]] = None,
        demo_video_facets: Optional[Dict[str, Any]] = None,
        existing_confidence: Optional[Dict[str, float]] = None,
        existing_open_questions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Generate an interview rubric directly from pre-extracted facets.

        Used by the simplified interviewer flow where content is extracted
        at interviewer creation time rather than per-session.

        When synthesis is available, its confidence_assessment provides
        much better gap identification than rule-based confidence mapping:
        - well_understood → high confidence, minimal questions
        - partially_understood → medium confidence, probe for specifics
        - unknown → low confidence, prioritize in interview
        - conflicts → surface as interview questions

        Args:
            facets: Structured business facets from URL extraction
            synthesis: Optional cross-document synthesis output

        Returns:
            Interview rubric with topics, questions, and initial confidence
        """
        logger.info("Generating rubric from pre-extracted facets")

        # Calculate initial confidence
        confidence = {field: 0.0 for field in TEMPLATE_FIELDS}
        field_confidence = normalize_prompt_confidence_fields(
            self._map_facets_to_confidence(facets, "url")
        )
        for field, score in field_confidence.items():
            if field in confidence:
                confidence[field] = max(confidence[field], score)

        # Apply topic base confidence
        for topic in INTERVIEW_TOPICS:
            base_conf = topic["base_confidence_from_assets"]
            for field in topic["target_fields"]:
                if field in confidence and confidence[field] < base_conf * 0.5:
                    confidence[field] = max(confidence[field], base_conf * 0.3)

        for field, score in normalize_prompt_confidence_fields(existing_confidence or {}).items():
            if field in confidence and isinstance(score, (int, float)):
                confidence[field] = max(confidence[field], float(score))

        # If synthesis has confidence_assessment, use it to refine
        synthesis_gaps = []
        synthesis_conflicts = []
        if synthesis:
            confidence_assessment = synthesis.get("confidence_assessment", {})

            # Boost confidence for explicitly tagged well-understood topics.
            for area in confidence_assessment.get("well_understood", []):
                self._boost_confidence_for_topic(confidence, area, 0.8)

            # Lower confidence for unknown areas
            for area in confidence_assessment.get("unknown", []):
                synthesis_gaps.append(area)

            # Extract conflicts as interview questions
            for conflict in confidence_assessment.get("conflicts", []):
                synthesis_conflicts.append(conflict)

        unresolved_questions_by_topic = self._collect_unresolved_questions_by_topic(
            existing_open_questions=existing_open_questions,
            synthesis_unknowns=synthesis_gaps,
            synthesis_conflicts=synthesis_conflicts,
        )

        # Identify gaps and build topics
        knowledge_gaps = self._identify_knowledge_gaps(confidence)
        topics = self._build_topic_list(
            confidence,
            knowledge_gaps,
            facets=facets,
            demo_video_facets=demo_video_facets or (facets or {}).get("demo_video_context"),
            unresolved_questions_by_topic=unresolved_questions_by_topic,
        )

        rubric = {
            "topics": topics,
            "initial_confidence": confidence,
            "knowledge_gaps": knowledge_gaps,
            "total_topics": len(topics),
        }

        # Add synthesis-derived context to the rubric
        if synthesis_gaps:
            rubric["synthesis_gaps"] = synthesis_gaps
        if synthesis_conflicts:
            rubric["synthesis_conflicts"] = synthesis_conflicts
        if existing_open_questions:
            rubric["canonical_open_questions"] = existing_open_questions

        logger.info(f"Generated rubric with {len(topics)} topics from facets")
        return rubric

    def _boost_confidence_for_topic(
        self,
        confidence: Dict[str, float],
        area_payload: Any,
        target_score: float,
    ) -> None:
        """Boost confidence for fields related to an explicitly tagged topic."""
        topic_id = self._extract_valid_topic_id(area_payload)
        if not topic_id:
            return
        topic = self.get_topic_by_id(topic_id)
        if not topic:
            return
        for field in topic.get("target_fields") or []:
            if field in confidence:
                confidence[field] = max(confidence[field], target_score)

    def _collect_unresolved_questions_by_topic(
        self,
        *,
        existing_open_questions: Optional[List[Dict[str, Any]]] = None,
        synthesis_unknowns: Optional[List[Any]] = None,
        synthesis_conflicts: Optional[List[Any]] = None,
    ) -> Dict[str, List[str]]:
        unresolved_by_topic: Dict[str, List[str]] = {}

        def add_question(topic_id: Optional[str], question_text: Optional[str]) -> None:
            normalized_topic_id = str(topic_id or "").strip()
            normalized_question = str(question_text or "").strip()
            if not normalized_topic_id or not normalized_question:
                return
            unresolved_by_topic.setdefault(normalized_topic_id, [])
            if normalized_question not in unresolved_by_topic[normalized_topic_id]:
                unresolved_by_topic[normalized_topic_id].append(normalized_question)

        for item in existing_open_questions or []:
            if not isinstance(item, dict):
                continue
            add_question(
                self._extract_valid_topic_id(item),
                item.get("question") or item.get("title") or item.get("topic_name"),
            )

        for item in synthesis_unknowns or []:
            if not isinstance(item, dict):
                continue
            add_question(
                self._extract_valid_topic_id(item),
                item.get("question") or item.get("title") or item.get("topic_name"),
            )

        for item in synthesis_conflicts or []:
            if isinstance(item, dict):
                add_question(
                    self._extract_valid_topic_id(item),
                    item.get("question_to_ask") or item.get("question") or item.get("topic"),
                )

        return unresolved_by_topic

    def _extract_valid_topic_id(self, payload: Any) -> Optional[str]:
        if not isinstance(payload, dict):
            return None
        explicit_topic_id = str(payload.get("topic_id") or "").strip()
        valid_topic_ids = {str(topic.get("id")) for topic in INTERVIEW_TOPICS if topic.get("id")}
        if explicit_topic_id in valid_topic_ids:
            return explicit_topic_id
        return None

    def _combine_asset_facets(
        self,
        assets: List[OrganizationKnowledgeAsset],
    ) -> Dict[str, Any]:
        """Build a lightweight merged facets dict for topic customization."""
        combined: Dict[str, Any] = {}

        for asset in assets:
            facets = asset.facets or {}
            for key, value in facets.items():
                if key not in combined:
                    if isinstance(value, list):
                        combined[key] = list(value)
                    elif isinstance(value, dict):
                        combined[key] = dict(value)
                    else:
                        combined[key] = value
                    continue

                existing = combined[key]
                if isinstance(existing, list) and isinstance(value, list):
                    existing.extend(item for item in value if item not in existing)
                elif isinstance(existing, dict) and isinstance(value, dict):
                    for subkey, subvalue in value.items():
                        if subkey not in existing or not existing[subkey]:
                            existing[subkey] = subvalue

        return combined

    def _has_demo_video_context(self, facets: Optional[Dict[str, Any]]) -> bool:
        """Return True when we have extracted understanding from actual demo videos."""
        if not facets:
            return False

        video_content = facets.get("video_content", {})
        if isinstance(video_content, dict) and any(
            video_content.get(key)
            for key in ("overview", "key_topics", "product_capabilities", "demo_flow_summary")
        ):
            return True

        additional = facets.get("additional_context", {})
        if isinstance(additional, dict) and additional.get("demo_flow"):
            return True

        return bool(facets.get("features") or facets.get("use_cases"))

    def _build_topic_questions(
        self,
        topic: Dict[str, Any],
        *,
        facets: Optional[Dict[str, Any]] = None,
        demo_video_facets: Optional[Dict[str, Any]] = None,
        unresolved_questions: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Build topic questions, customizing demo questions from extracted video understanding."""
        unresolved_questions = [
            question.strip()
            for question in (unresolved_questions or [])
            if isinstance(question, str) and question.strip()
        ]
        forced_questions = [
            {
                "question": question,
                "follow_ups": [
                    "What should the agent say or do once it knows this?",
                ],
            }
            for question in dict.fromkeys(unresolved_questions)
        ][:3]

        if topic["id"] != "product_demos":
            return forced_questions + topic["initial_questions"]

        if not self._has_demo_video_context(demo_video_facets):
            return forced_questions + topic["initial_questions"]

        video_content = (demo_video_facets or {}).get("video_content", {}) or {}
        additional = (demo_video_facets or {}).get("additional_context", {}) or {}
        capabilities = [
            item for item in (video_content.get("product_capabilities") or [])
            if isinstance(item, str) and item.strip()
        ][:3]
        key_topics = [
            item for item in (video_content.get("key_topics") or [])
            if isinstance(item, str) and item.strip()
        ][:3]
        demo_flow = additional.get("demo_flow") or video_content.get("demo_flow_summary")

        understanding_parts: List[str] = []
        if capabilities:
            understanding_parts.append("it appears to demonstrate " + ", ".join(capabilities))
        if key_topics:
            understanding_parts.append("the main topics seem to be " + ", ".join(key_topics))
        if demo_flow:
            understanding_parts.append(f"the demo flow looks like {demo_flow}")

        if understanding_parts:
            primary_question = (
                f"Based on the uploaded product demos, {'; '.join(understanding_parts)}. "
                "What does the agent still need to clarify, correct, or reframe before using those videos with prospects?"
            )
        else:
            primary_question = topic["initial_questions"][0]["question"]

        follow_ups = [
            "Which parts of those uploaded demos should the agent show first for most prospects?",
            "Are there any workflows, claims, or clips in the demos that need extra context before the agent presents them?",
            "How should the agent decide what demo segment to show next based on the prospect's role or use case?",
        ]
        if not demo_flow:
            follow_ups.insert(
                0,
                "What's the ideal sequence the agent should follow when using those uploaded demos?",
            )

        return forced_questions + [
            {
                "question": primary_question,
                "follow_ups": follow_ups,
            },
            {
                "question": (
                    "When the agent talks through those uploaded videos, what should it emphasize, "
                    "and what details usually need clarification from you?"
                ),
                "follow_ups": [
                    "What key takeaways should the agent reinforce after each demo segment?",
                    "Are there any audiences where the same demo needs different framing or narration?",
                ],
            },
        ]

    def get_topic_by_id(self, topic_id: str) -> Optional[Dict[str, Any]]:
        """
        Get a topic definition by its ID.

        Args:
            topic_id: The topic identifier

        Returns:
            Topic definition or None if not found
        """
        for topic in INTERVIEW_TOPICS:
            if topic["id"] == topic_id:
                return topic
        return None

    def get_all_topics(self) -> List[Dict[str, Any]]:
        """
        Get all available interview topics.

        Returns:
            List of all topic definitions
        """
        return INTERVIEW_TOPICS.copy()

    def get_target_fields_for_topic(self, topic_id: str) -> List[str]:
        """
        Get the target fields for a specific topic.

        Args:
            topic_id: The topic identifier

        Returns:
            List of field names this topic covers
        """
        topic = self.get_topic_by_id(topic_id)
        return topic["target_fields"] if topic else []

    @staticmethod
    def build_sidebar_knowledge(
        synthesis: Optional[Dict[str, Any]],
        topics: List[Dict[str, Any]],
        entries: Optional[List] = None,
        corrections: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Build the sidebar knowledge payload from synthesis, entries, and corrections.

        Assembles existing data into a sidebar-friendly shape organized by topic.
        When entries and corrections are provided (resume case), layers their
        extracted_insights and corrections on top of the initial knowledge.

        Args:
            synthesis: The interviewer.synthesis JSONB (may be None)
            topics: List of topic dicts from the interview rubric
            entries: Optional list of OnboardingInterviewerEntry objects
            corrections: Optional dict of session-level corrections (dot-path keyed)

        Returns:
            {
                "company_summary": {"name": ..., "one_liner": ..., "category": ...},
                "topics": {
                    "<topic_id>": {
                        "topic_name": str,
                        "synthesis_sections": {"<section_key>": <section_data>},
                        "live_insights": [{"field": ..., "value": ..., "source_entry_id": ...}],
                    }
                }
            }
        """
        synthesis = synthesis or {}
        corrections = corrections or {}

        # --- Company summary ---
        company_profile = dict(synthesis.get("company_profile", {})) if isinstance(
            synthesis.get("company_profile"), dict
        ) else {}
        # Apply corrections targeting company_profile
        for path, value in corrections.items():
            parts = path.split(".", 1)
            if parts[0] == "company_profile" and len(parts) == 2:
                company_profile[parts[1]] = value

        company_summary = {
            "name": company_profile.get("name"),
            "one_liner": company_profile.get("one_liner"),
            "category": company_profile.get("category"),
        }

        # --- Per-topic knowledge ---
        topic_knowledge: Dict[str, Any] = {}
        for topic in topics:
            topic_id = topic.get("id", "")
            section_keys = TOPIC_SYNTHESIS_SECTIONS.get(topic_id, [])

            # Gather relevant synthesis sections with corrections applied
            synthesis_sections: Dict[str, Any] = {}
            for key in section_keys:
                raw = synthesis.get(key)
                if raw is None:
                    continue
                if isinstance(raw, dict):
                    section_copy = dict(raw)
                    for corr_path, corr_value in corrections.items():
                        corr_parts = corr_path.split(".", 1)
                        if corr_parts[0] == key and len(corr_parts) == 2:
                            section_copy[corr_parts[1]] = corr_value
                    synthesis_sections[key] = section_copy
                else:
                    synthesis_sections[key] = raw

            # Gather live insights from entries for this topic
            live_insights: List[Dict[str, Any]] = []
            if entries:
                for entry in entries:
                    if getattr(entry, "topic_id", None) != topic_id:
                        continue
                    if getattr(entry, "speaker", None) != "user":
                        continue
                    extracted = getattr(entry, "extracted_insights", None) or {}
                    if not extracted:
                        continue
                    for field, value in extracted.items():
                        if value:
                            live_insights.append({
                                "field": field,
                                "value": value,
                                "source_entry_id": str(entry.id) if hasattr(entry, "id") else None,
                            })

            topic_knowledge[topic_id] = {
                "topic_name": topic.get("name", ""),
                "synthesis_sections": synthesis_sections,
                "live_insights": live_insights,
            }

        return {
            "company_summary": company_summary,
            "topics": topic_knowledge,
        }
