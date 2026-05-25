"""
Fast suggestion generator service for real-time follow-up suggestions.

Uses Gemini 3.1 Flash Lite for speed - generates 2-3 short suggestions based on
conversation context in ~200-400ms.
"""

import os
import json
import re
import asyncio
from typing import List, Optional, Dict, Any
from google import genai
from google.genai import types
from loguru import logger
from services.langfuse_service import trace_generation


# Configuration constants
class SuggestionConfig:
    """Configuration for suggestion generation."""
    DEBOUNCE_DELAY_SECONDS = 0.5  # Wait before generating suggestions
    MAX_SUGGESTIONS = 3  # Number of suggestions to generate
    MAX_SHOWN_CONTENT_HISTORY = 10  # Max items to track in shown content
    MAX_RESPONSE_SIZE_BYTES = 10000  # Max LLM response size to parse (10KB) - security limit
    DEFAULT_SUGGESTIONS = ["Tell me more", "What else can you show me?", "How does this work?"]
    DEFAULT_DISCOVERY_SUGGESTIONS = ["Show me a quick demo", "Tell me about the product", "What problems does it solve?"]
    DEFAULT_BOOKING_SUGGESTIONS = ["Could I talk to your team?", "Can we book a demo?", "What do you mean?"]


class SuggestionGeneratorService:
    """
    Lightweight service for generating follow-up suggestions in real-time.

    Uses Gemini 2.5 Flash Lite for minimal latency. Runs in parallel with the
    main LLM response generation.
    """

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.model = os.environ.get("SUGGESTION_GENERATION_MODEL", "gemini-3.1-flash-lite")

        if not self.api_key:
            logger.warning("[SUGGESTIONS] No Gemini API key configured")
            self.client = None
        else:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                logger.error(f"[SUGGESTIONS] Failed to initialize Gemini client: {e}")
                self.client = None

    async def generate_suggestions(
        self,
        user_message: str,
        agent_response: str = "",
        recent_transcript: str = "",
        available_content: Dict[str, Any] = None,
        max_suggestions: int = SuggestionConfig.MAX_SUGGESTIONS,
    ) -> List[str]:
        """
        Generate follow-up suggestions based on conversation context.
        """
        if not self.client:
            return []

        # Determine conversation phase for appropriate defaults
        is_discovery = (
            not (available_content or {}).get("current_content")
            and len((available_content or {}).get("shown_content", [])) == 0
        )
        default_suggestions = (
            SuggestionConfig.DEFAULT_DISCOVERY_SUGGESTIONS.copy()
            if is_discovery
            else SuggestionConfig.DEFAULT_SUGGESTIONS.copy()
        )
        if self._is_personal_info_request(agent_response):
            logger.info("[SUGGESTIONS] Suppressing chips - personal info prompt detected")
            return []

        try:
            prompt = self._build_prompt(
                user_message or "",
                agent_response or "",
                available_content,
                recent_transcript or "",
            )

            # Log prompt for debugging (truncated)
            logger.debug(f"[SUGGESTIONS] Prompt:\n{prompt[:500]}...")

            response = None
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    response = await self.client.aio.models.generate_content(
                        model=self.model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.7,
                            response_mime_type="application/json",
                        ),
                    )
                    break
                except Exception as e:
                    last_error = e
                    error_text = str(e)
                    is_retryable = "503" in error_text and "UNAVAILABLE" in error_text.upper()
                    if attempt == 0 and is_retryable:
                        logger.warning("[SUGGESTIONS] Transient generation failure, retrying once: {}", error_text)
                        await asyncio.sleep(0.35)
                        continue
                    raise

            if last_error and response is None:
                raise last_error

            if not response or not response.text:
                return default_suggestions

            suggestions = self._parse_response(response.text, max_suggestions=max_suggestions)

            if not suggestions:
                suggestions = default_suggestions

            suggestions = self._post_process_suggestions(
                suggestions,
                user_message=user_message or "",
                agent_response=agent_response or "",
                available_content=available_content or {},
                is_discovery=is_discovery,
                max_suggestions=max_suggestions,
            )

            # Extract token usage from Gemini response
            usage = None
            if hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage = {
                    "input_tokens": getattr(response.usage_metadata, 'prompt_token_count', None),
                    "output_tokens": getattr(response.usage_metadata, 'candidates_token_count', None),
                    "total_tokens": getattr(response.usage_metadata, 'total_token_count', None),
                }

            # Trace to Langfuse
            current_content = (available_content or {}).get("current_content") or {}
            suggestion_instructions = (
                (available_content or {}).get("suggestion_instructions") or ""
            ).strip()
            trace_generation(
                name="suggestion-generation",
                model=self.model,
                input={"user_message": user_message or "", "agent_response": agent_response or ""},
                output={"suggestions": suggestions},
                usage=usage,
                metadata={
                    "num_suggestions": len(suggestions),
                    "current_content": current_content.get("title") if current_content else None,
                    "phase": "discovery" if is_discovery else "demo",
                    "custom_guidance_active": bool(suggestion_instructions),
                },
            )

            logger.info(f"[SUGGESTIONS] Generated ({('discovery' if is_discovery else 'demo')} phase): {suggestions}")
            return suggestions

        except Exception as e:
            logger.error(f"[SUGGESTIONS] Failed to generate suggestions: {e}")
            # Trace failure
            trace_generation(
                name="suggestion-generation",
                model=self.model,
                input={"user_message": user_message or "", "agent_response": agent_response or ""},
                output={"error": str(e)},
                level="ERROR",
            )
            return default_suggestions

    def _is_personal_info_request(self, agent_response: str) -> bool:
        """Detect prompts requesting personal/contact info where chips should be hidden."""
        text = (agent_response or "").lower()
        if not text:
            return False

        patterns = (
            r"\bwhat(?:'s| is)\s+your\s+name\b",
            r"\bwhat\s+should\s+i\s+call\s+you\b",
            r"\bmay i have your name\b",
            r"\bcould i get your name\b",
            r"\b(?:what(?:'s| is)|which is)\s+(?:your|the best)\s+email\b",
            r"\b(?:what(?:'s| is)|which is)\s+(?:your|the best)\s+phone(?:\s+number)?\b",
            r"\b(?:can|could|may)\s+i\s+(?:get|have)\s+(?:your|the)\s+email\b",
            r"\b(?:can|could|may)\s+i\s+(?:get|have)\s+(?:your|the)\s+phone(?:\s+number)?\b",
            r"\bshare\s+(?:your|the)\s+email\b",
            r"\bshare\s+(?:your|the)\s+phone(?:\s+number)?\b",
            r"\bbest number to reach\b",
            r"\bcontact\s+(?:details|info|information)\b",
        )
        return any(re.search(pattern, text) for pattern in patterns)

    def _build_prompt(
        self,
        user_message: str,
        agent_response: str,
        available_content: Dict[str, Any] = None,
        recent_transcript: str = "",
    ) -> str:
        """Build prompt focused on agent's response as the primary context."""
        available_content = available_content or {}
        current_content = available_content.get("current_content")
        shown_content = available_content.get("shown_content", [])

        # Use discovery prompt when no content has been shown yet
        is_discovery_phase = not current_content and len(shown_content) == 0
        if is_discovery_phase:
            return self._build_discovery_prompt(
                user_message, agent_response, recent_transcript, available_content
            )

        prompt = "Generate 3 clickable follow-up suggestions for a sales demo widget.\n\n"
        prompt += self._build_product_context_section(available_content)
        prompt += self._build_customer_guidance_section(available_content)
        prompt += self._build_conversation_history_section(recent_transcript)
        prompt += self._build_context_section(current_content, shown_content, user_message, agent_response)
        prompt += self._build_doc_content_section(current_content)
        prompt += self._build_task_section(available_content)
        prompt += self._build_available_content_section(available_content, current_content, shown_content)
        prompt += self._build_rules_section(len(shown_content), available_content)

        return prompt

    def _build_discovery_prompt(
        self,
        user_message: str,
        agent_response: str,
        recent_transcript: str,
        available_content: Dict[str, Any],
    ) -> str:
        """Build prompt for discovery phase (before any content has been shown).

        During discovery, the agent asks the user's name and then discovery
        questions about their use case. Suggestions should DIRECTLY RESPOND
        to whatever the agent just asked — not always be about motivations.
        """
        company_name = available_content.get("company_name") or "the product"
        product_description = (
            available_content.get("company_summary")
            or available_content.get("product_description")
            or ""
        )
        visitor_company = available_content.get("visitor_company") or ""
        visitor_industry = available_content.get("visitor_industry") or ""
        visitor_what_they_do = available_content.get("visitor_what_they_do") or ""
        visitor_who_they_sell_to = available_content.get("visitor_who_they_sell_to") or ""

        prompt = "Generate 3 clickable response suggestions for a user in a sales demo conversation.\n\n"

        # Product context — this is the product being SOLD, not the visitor's product
        prompt += f"## PRODUCT BEING DEMOED (this is what's being sold):\n"
        prompt += f"Company/Product: {company_name}\n"
        if product_description:
            prompt += f"What it does: {product_description}\n"
        prompt += "\n"

        if visitor_company:
            prompt += f"## VISITOR CONTEXT:\n"
            prompt += f"Company: {visitor_company}\n"
            if visitor_industry:
                prompt += f"Industry: {visitor_industry}\n"
            if visitor_what_they_do:
                prompt += f"What they do: {visitor_what_they_do}\n"
            if visitor_who_they_sell_to:
                prompt += f"Who they sell to: {visitor_who_they_sell_to}\n"
                prompt += f"They are evaluating {company_name} for their own use.\n\n"

        prompt += self._build_customer_guidance_section(available_content)

        if recent_transcript:
            prompt += f"""## CONVERSATION SO FAR:
\"\"\"
{recent_transcript}
\"\"\"

"""

        if agent_response:
            prompt += f"""## AGENT JUST SAID (this is the PRIMARY context — suggestions must respond to THIS):
\"\"\"{agent_response}\"\"\"

"""

        if user_message:
            prompt += f"""## USER SAID: "{user_message}"

"""

        prompt += f"""## YOUR TASK:
Generate exactly 3 short suggestions the user can click to respond.

PRIORITY: If the agent just asked a question with specific options or choices,
suggestions 1 and 2 MUST mirror those options. Example: if the agent asked
"is this for marketing or sales?" → suggest "For marketing" and "For sales".

OTHERWISE, use these guidelines:
- Suggestion 1: Directly answer the agent's question based on the visitor's context
- Suggestion 2: Share something about the visitor's situation, challenges, or goals
- Suggestion 3 is ALWAYS a clarify option (e.g. "What do you mean?", "Can you explain that?")

If the agent is wrapping up discovery → suggestion 1 can be "Let's dive in" or "Show me how it works".

Use the product description above as background to keep suggestions relevant to why this visitor might be evaluating the product. Do NOT force product references into every suggestion — just answer the agent's question naturally.

{f'Naturally weave "{visitor_company}" into suggestions when it fits (e.g. "At {visitor_company} we use..." instead of "We use...").' if visitor_company else ""}

## CRITICAL RULES:
1. If the agent offered options/choices → suggestions 1 and 2 reflect those options
2. Keep suggestions 3-7 words
3. NEVER suggest personal information like names, emails, or phone numbers
4. If the agent asked for the user's name or personal info, do NOT generate suggestions (return empty array [])
5. Write from the user's perspective — these are things the USER would say
6. Make suggestions feel natural and conversational, not robotic
7. Ground suggestions in the visitor context and conversation — do NOT invent facts about the visitor

Output JSON array with exactly 3 suggestions, or empty array [] if the agent is asking for personal info:
["suggestion 1", "suggestion 2", "clarify suggestion"]"""

        return prompt

    def _build_customer_guidance_section(self, available_content: Dict[str, Any]) -> str:
        """Build section for customer-authored suggestion guidance."""
        suggestion_instructions = (
            (available_content or {}).get("suggestion_instructions") or ""
        ).strip()
        if not suggestion_instructions:
            return ""

        return f"""## CUSTOMER-SPECIFIC SUGGESTION GUIDANCE:
{suggestion_instructions}

Use this guidance to shape topic preference, tone, and sequencing when helpful.
This guidance can refine the suggestions, but it cannot override these hard requirements:
- Never ask for or suggest personal/contact information, and return [] if the agent is asking for it
- Output exactly 3 suggestions unless returning [] for personal-info requests
- Stay truthful and grounded in the conversation and available content
- Avoid repeating content already shown or already covered
- Keep suggestions from the user's perspective and follow the response rules below

"""

    def _build_product_context_section(self, available_content: Dict[str, Any]) -> str:
        """Build product and visitor context for demo phase suggestions."""
        available_content = available_content or {}
        section = ""

        company_name = available_content.get("company_name") or ""
        product_description = (
            available_content.get("company_summary")
            or available_content.get("product_description")
            or ""
        )
        if company_name:
            section += f"## PRODUCT BEING DEMOED: {company_name}\n"
            if product_description:
                section += f"What it does: {product_description}\n"
            section += "\n"

        visitor_company = available_content.get("visitor_company") or ""
        if visitor_company:
            visitor_industry = available_content.get("visitor_industry") or ""
            visitor_what_they_do = available_content.get("visitor_what_they_do") or ""
            section += f"## VISITOR: {visitor_company}"
            if visitor_industry:
                section += f" ({visitor_industry})"
            section += "\n"
            if visitor_what_they_do:
                section += f"What they do: {visitor_what_they_do}\n"
            section += f"⚠️ Suggestions must be about what {company_name or 'the product'} can do FOR {visitor_company} — NOT about {visitor_company}'s own capabilities.\n\n"

        return section

    def _build_conversation_history_section(self, recent_transcript: str) -> str:
        """Build section with conversation history to avoid repetition."""
        if not recent_transcript:
            logger.debug("[SUGGESTIONS] No conversation history provided")
            return ""

        logger.debug(f"[SUGGESTIONS] Including conversation history: {len(recent_transcript)} chars")
        logger.debug(f"[SUGGESTIONS] Transcript preview: {recent_transcript[:500]}...")

        return f"""## CONVERSATION HISTORY:
\"\"\"
{recent_transcript}
\"\"\"
Avoid suggesting topics already discussed above.

"""

    def _build_context_section(
        self,
        current_content: Optional[Dict[str, Any]],
        shown_content: List[Dict[str, Any]],
        user_message: str,
        agent_response: str,
    ) -> str:
        """Build the context section showing current state and conversation."""
        section = "## WHAT'S HAPPENING NOW:\n"

        # What's currently on screen - CRITICAL to avoid repeating
        if current_content:
            current_title = current_content.get("title", current_content.get("label", ""))
            current_type = current_content.get("type", "content")
            section += f"🖥️ CURRENTLY SHOWING: \"{current_title}\" ({current_type})\n"
            section += f"⛔ DO NOT suggest anything about \"{current_title}\" - user is already seeing it!\n\n"

        # What's been shown already
        if shown_content:
            shown_titles = [c.get("title", c.get("label", "")) for c in shown_content]
            section += f"Already shown ({len(shown_titles)} items): {', '.join(shown_titles)}\n"
            section += "⛔ DO NOT suggest any of these - user already saw them!\n\n"

        # The agent's response - the PRIMARY driver for suggestions
        section += f"""## AGENT JUST SAID (PRIMARY — suggestions must respond to THIS):
\"\"\"{agent_response}\"\"\"

## User asked: "{user_message}"

"""
        return section

    def _build_doc_content_section(self, current_content: Optional[Dict[str, Any]]) -> str:
        """Build section with documentation content if available."""
        if not current_content or current_content.get("type") != "documentation":
            return ""

        doc_content = current_content.get("doc_content", "")
        if not doc_content:
            return ""

        logger.debug(f"[SUGGESTIONS] Including doc content: {len(doc_content)} chars")
        return f"""## 📄 CURRENT PAGE CONTENT (use this to suggest related topics):
\"\"\"
{doc_content}
\"\"\"

"""

    def _build_task_section(self, available_content: Dict[str, Any]) -> str:
        """Build the task description section."""
        current_content = available_content.get("current_content") or {}
        playlist_group = current_content.get("playlist_group") or ""
        lane_text = (
            f"The current workflow lane is '{playlist_group}'. Stay in that lane unless the agent clearly pivots away from it.\n"
            if playlist_group
            else ""
        )
        return """## YOUR TASK:
Generate exactly 3 short suggestions the user can click to continue the conversation.

PRIORITY: If the agent just asked a question with specific options or choices,
suggestions 1 and 2 MUST mirror those options. Example: if the agent asked
"is this for marketing or sales?" → suggest "For marketing" and "For sales".

OTHERWISE, use these guidelines:
- First infer the CURRENT THREAD from the latest user message, the latest agent response, and the content currently on screen.
- Suggestion 1: the strongest next move to go deeper on that exact thread
- Suggestion 2: the best adjacent next step that still stays in the same lane / workflow / proof point
- If there is no clearly relevant adjacent content, use suggestion 2 for another deeper question about the same thread instead of switching areas.
- Suggestion 3: a clarify question, implementation/fit question, or only when clearly earned, a low-friction next step like talking to the team

The purpose of these suggestions is to keep the visitor engaged, help them learn more, and gently move them toward a conversation with the team when the moment is right.

GOOD suggestions feel like the visitor is naturally leaning in.
BAD suggestions feel like random catalog browsing just because a feature exists.

Examples:
- If the thread is personalization, good suggestions are "How would this work for our team?", "Show me another personalization example", or "How does it adapt by role?"
- If the thread is integrations or workflow setup, good suggestions are "How does this connect to our systems?", "Show me the setup flow", or "What can trigger this process?"
- Bad suggestions jump to unrelated areas like branding controls, security, or pricing unless the user or agent has already moved the conversation there.
- Treat the content list below as optional support, not a checklist. Only use it when it clearly helps the visitor continue the thread they are already on.

""" + lane_text + """
## Available NEW content (not yet shown):
"""

    def _build_available_content_section(
        self,
        available_content: Dict[str, Any],
        current_content: Optional[Dict[str, Any]],
        shown_content: List[Dict[str, Any]],
    ) -> str:
        """Build section listing available content that hasn't been shown."""
        section = ""
        shown_titles_lower = {c.get("title", c.get("label", "")).lower() for c in shown_content}
        current_title_lower = current_content.get("title", current_content.get("label", "")).lower() if current_content else ""
        current_group = (current_content or {}).get("playlist_group") or ""

        # Add available videos (not yet shown)
        videos = available_content.get("videos", [])
        unshown_videos = [
            v for v in videos
            if v.get("label", "").lower() not in shown_titles_lower
            and v.get("label", "").lower() != current_title_lower
        ]
        prioritized_videos = [
            v for v in unshown_videos
            if current_group and v.get("playlist_group") == current_group
        ]
        other_videos = [
            v for v in unshown_videos
            if not current_group or v.get("playlist_group") != current_group
        ]

        if prioritized_videos:
            section += "Most relevant next video topics (use only if they clearly deepen the current thread):\n"
            for v in prioritized_videos[:4]:
                label = v.get("label", "")
                desc = v.get("description", "")
                tags = v.get("tags", [])
                tag_str = f" [{', '.join(tags[:3])}]" if tags else ""
                if desc:
                    section += f"  - {label}: {desc[:80]}{tag_str}\n"
                else:
                    section += f"  - {label}{tag_str}\n"

        if other_videos:
            section += "Other available videos (LAST resort, only if the user clearly pivots to a new area):\n"
            for v in other_videos[:4]:
                label = v.get("label", "")
                desc = v.get("description", "")
                tags = v.get("tags", [])
                tag_str = f" [{', '.join(tags[:3])}]" if tags else ""
                if desc:
                    section += f"  - {label}: {desc[:80]}{tag_str}\n"
                else:
                    section += f"  - {label}{tag_str}\n"

        # Add available docs (not yet shown)
        docs = available_content.get("documentation", [])
        unshown_docs = [d for d in docs
                        if d.get("title", "").lower() not in shown_titles_lower
                        and d.get("title", "").lower() != current_title_lower]
        if unshown_docs:
            section += "Docs:\n"
            for d in unshown_docs[:5]:
                title = d.get("title", "")
                desc = d.get("description", "")
                headings = d.get("section_headings", [])
                parts = [title]
                if desc:
                    parts.append(desc[:60])
                if headings:
                    parts.append(f"(sections: {', '.join(headings[:4])})")
                section += f"  - {' - '.join(parts)}\n"

        # Add slides (not yet shown)
        slides = available_content.get("slides", [])
        unshown_slides = [s for s in slides
                         if s.get("title", "").lower() not in shown_titles_lower
                         and s.get("title", "").lower() != current_title_lower]
        if unshown_slides:
            section += "Slides:\n"
            for s in unshown_slides[:5]:
                title = s.get("title", "")
                topics = s.get("topics", [])
                topic_str = f" [{', '.join(topics[:3])}]" if topics else ""
                section += f"  - {title}{topic_str}\n"

        return section

    def _build_rules_section(self, num_shown: int, available_content: Dict[str, Any] = None) -> str:
        """Build the rules and output format section."""
        booking_rule = (
            "Do not suggest booking or talking to the team yet unless the agent explicitly invites it"
            if num_shown < 4
            else "Booking or talking to the team is allowed only if it feels like a natural next step"
        )
        company_name = (available_content or {}).get("company_name") or "the product"
        visitor_company = (available_content or {}).get("visitor_company") or ""
        current_content = (available_content or {}).get("current_content") or {}
        current_group = current_content.get("playlist_group") or ""

        visitor_rule = ""
        if visitor_company:
            visitor_rule = f"\n6. Suggestions must be about {company_name}'s features/capabilities — NOT about {visitor_company}'s own products or capabilities"

        personalization_rule = ""
        if visitor_company:
            personalization_rule = f"\n7. Mention \"{visitor_company}\" only when it makes the suggestion more relevant or concrete. Do not force it into every suggestion."
            grounding_num = 8
        else:
            grounding_num = 6
        grounding_rule = f"\n{grounding_num}. If you use available content as a suggestion, it must come from the list above. Do NOT invent features or capabilities not listed."
        phrasing_num = grounding_num + 1
        phrasing_rule = f"\n{phrasing_num}. Do NOT regurgitate content titles. Rephrase as natural questions a user would ask (e.g. \"How do I track my metrics?\" not \"Show me Dashboard Overview\")"
        engagement_num = phrasing_num + 1
        engagement_rule = f"\n{engagement_num}. Optimize for engagement: stay on the user's current thread, go deeper before changing topics, and only branch out when it clearly helps them learn more."
        lane_num = engagement_num + 1
        lane_rule = (
            f"\n{lane_num}. Prefer suggestions from the current workflow lane '{current_group}' before suggesting a different area."
            if current_group
            else ""
        )

        return f"""
## RULES:
1. If the agent offered options/choices → suggestions 1 and 2 reflect those options
2. Otherwise: suggestion 1 = follow up on current topic, suggestion 2 = the most relevant next step, suggestion 3 = clarify or earned next action
3. Write from user perspective: "Show me X", "How does Y work?"
4. Keep suggestions 3-7 words
5. Do NOT suggest a feature only because it is available and unseen
6. Cross-area suggestions are only allowed if the user or agent already signaled that pivot
7. Favor questions that help the visitor understand value, fit, implementation, or next proof points over generic browsing chips
8. If the strongest next move is to stay on the same thread with another question, do that instead of forcing a content jump
9. {booking_rule}{visitor_rule}{personalization_rule}{grounding_rule}{phrasing_rule}{engagement_rule}{lane_rule}

Output JSON array with exactly 3 suggestions:
["suggestion 1", "suggestion 2", "clarify suggestion"]"""

    def _post_process_suggestions(
        self,
        suggestions: List[str],
        *,
        user_message: str,
        agent_response: str,
        available_content: Dict[str, Any],
        is_discovery: bool,
        max_suggestions: int,
    ) -> List[str]:
        """Deduplicate and enforce basic engagement/booking constraints."""
        cleaned: list[str] = []
        seen: set[str] = set()

        for suggestion in suggestions:
            text = re.sub(r"\s+", " ", str(suggestion or "")).strip()
            if not text:
                continue
            normalized = self._normalize_suggestion(text)
            if normalized in seen:
                continue
            seen.add(normalized)
            cleaned.append(text)

        booking_allowed = self._booking_is_appropriate(
            agent_response=agent_response,
            available_content=available_content,
            is_discovery=is_discovery,
        )
        if not booking_allowed:
            cleaned = [s for s in cleaned if not self._looks_like_booking_suggestion(s)]

        if len(cleaned) < max_suggestions:
            for fallback in self._fallback_suggestions(
                available_content=available_content,
                is_discovery=is_discovery,
                booking_allowed=booking_allowed,
            ):
                normalized = self._normalize_suggestion(fallback)
                if normalized in seen:
                    continue
                seen.add(normalized)
                cleaned.append(fallback)
                if len(cleaned) >= max_suggestions:
                    break

        return cleaned[:max_suggestions]

    def _fallback_suggestions(
        self,
        *,
        available_content: Dict[str, Any],
        is_discovery: bool,
        booking_allowed: bool,
    ) -> List[str]:
        if is_discovery:
            return SuggestionConfig.DEFAULT_DISCOVERY_SUGGESTIONS

        current_content = available_content.get("current_content") or {}
        current_group = current_content.get("playlist_group") or ""
        videos = available_content.get("videos") or []
        same_group = [
            v for v in videos
            if current_group and v.get("playlist_group") == current_group
        ]
        fallbacks: list[str] = []
        if same_group:
            fallbacks.append("What happens next there?")
            fallbacks.append("Show me the next step")
        else:
            fallbacks.extend(SuggestionConfig.DEFAULT_SUGGESTIONS[:2])
        fallbacks.append("Can you explain that?")
        if booking_allowed:
            fallbacks.insert(2, SuggestionConfig.DEFAULT_BOOKING_SUGGESTIONS[0])
        return fallbacks

    @staticmethod
    def _normalize_suggestion(text: str) -> str:
        normalized = re.sub(r"[^a-z0-9\s]", "", text.lower())
        normalized = re.sub(r"\b(specifically|further|more|there|next)\b", "", normalized)
        return re.sub(r"\s+", " ", normalized).strip()

    @staticmethod
    def _looks_like_booking_suggestion(text: str) -> bool:
        return bool(re.search(r"\b(book|booking|schedule|talk to|speak with|chat with|meet|demo)\b", text.lower()))

    def _booking_is_appropriate(
        self,
        *,
        agent_response: str,
        available_content: Dict[str, Any],
        is_discovery: bool,
    ) -> bool:
        if is_discovery:
            return False

        shown_count = len((available_content or {}).get("shown_content") or [])
        response_text = (agent_response or "").lower()
        if shown_count < 4 and not re.search(r"\b(book|schedule|demo|team|talk)\b", response_text):
            return False
        return True

    def _parse_response(self, text: str, max_suggestions: int) -> List[str]:
        """Parse the JSON response into a list of suggestions."""
        text = text.strip()

        # Security: Limit response size to prevent memory issues
        if len(text) > SuggestionConfig.MAX_RESPONSE_SIZE_BYTES:
            logger.warning(f"[SUGGESTIONS] Response too large ({len(text)} bytes), skipping parse")
            return []

        try:
            suggestions = json.loads(text)
            if isinstance(suggestions, list):
                return [s.strip() for s in suggestions[:max_suggestions] if isinstance(s, str) and s.strip()]
        except json.JSONDecodeError:
            pass

        # Try to extract array from text
        match = re.search(r'\[.*?\]', text, re.DOTALL)
        if match:
            try:
                suggestions = json.loads(match.group())
                if isinstance(suggestions, list):
                    return [s.strip() for s in suggestions[:max_suggestions] if isinstance(s, str) and s.strip()]
            except json.JSONDecodeError:
                pass

        logger.warning(f"[SUGGESTIONS] Failed to parse response: {text[:100]}")
        return []


# Singleton instance for reuse
_suggestion_service: Optional[SuggestionGeneratorService] = None


def get_suggestion_service() -> SuggestionGeneratorService:
    """Get or create the singleton suggestion service."""
    global _suggestion_service
    if _suggestion_service is None:
        _suggestion_service = SuggestionGeneratorService()
    return _suggestion_service
