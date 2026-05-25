import os
import google.genai as genai
import json
import requests
import tempfile
import time
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
from exa_py import Exa
from services.langfuse_service import trace_generation


class _VisibleTextParser(HTMLParser):
    """Extract visible text while ignoring non-content tags."""

    IGNORED_TAGS = {"script", "style", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self._ignored_stack: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self.IGNORED_TAGS:
            self._ignored_stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._ignored_stack and self._ignored_stack[-1] == tag:
            self._ignored_stack.pop()

    def handle_data(self, data: str) -> None:
        if self._ignored_stack:
            return
        text = (data or "").strip()
        if text:
            self._chunks.append(text)

    def get_text(self) -> str:
        return "\n".join(self._chunks)


class GeminiService:
    CRAWL_TIMEOUT_SECONDS = 20.0
    MIN_PAGE_TEXT_CHARS = 180
    MAX_CRAWL_PAGES = 6
    MAX_SITEMAP_FILES = 5
    EXA_SUBPAGES = 10
    EXA_SUBPAGE_TARGET = [
        "pricing",
        "plans",
        "product",
        "platform",
        "security",
        "compliance",
        "customers",
        "about",
        "integrations",
        "api",
    ]
    CRAWL_BUCKETS = {
        "pricing": ["pricing", "plans", "plan", "quote", "enterprise"],
        "product": ["product", "platform", "features", "solutions", "software"],
        "integrations": ["integrations", "integration", "partners", "partner", "api"],
        "security": ["security", "trust", "compliance", "privacy"],
        "customers": ["customers", "customer", "case-study", "case-studies", "stories"],
        "about": ["about", "company", "who-we-are", "about-us"],
    }

    def __init__(self):
        self.api_key = os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables")
        self.client = genai.Client(api_key=self.api_key)
        exa_api_key = os.getenv("EXA_API_KEY")
        self.exa = Exa(api_key=exa_api_key) if exa_api_key else None

    def analyze_transcript(self, transcript: str, turn_count: int = 0) -> dict:
        
        resolution_logic = """

        "No Engagement" – Use this if the conversation has less than 3 total turns (e.g., Agent-Human-Agent).
        "Unresolved"    – Use this ONLY if the customer explicitly says they want to speak to a human OR that their objective was not met.
        "Resolved"      – Use this in all other cases. It should be the default.
        """

        if turn_count > 0 and turn_count < 3:
            resolution_logic = """
        "No Engagement" – The conversation has less than 3 turns, so you MUST use this value.
        "Unresolved"    – Do not use.
        "Resolved"      – Do not use.
        """

        prompt = f"""
        You are “Syra‑CX‑Insight‑Engine”, a specialised analyst that converts a customer–support chat transcript into a compact set of CX insights.
        **Focus exclusively on the customer’s words and behaviour. Do NOT evaluate the agent.**
        Produce ONE valid JSON object, nothing else. Follow the exact field order and data types.

        ====================================================
        Output JSON schema (all fields REQUIRED)
        ----------------------------------------------------
        {{
        "conversationTitle": string,              // A 3-5 word title describing the main topic/intent based on the first few substantive user messages. Ignore greetings like "hi", "hello", single word responses like "yes", "no", or very short messages. Focus on the actual question/issue being discussed. Examples: "Login Issues Help", "Payment Processing Error", "Account Setup Assistance", "Feature Request Discussion". Use "General Inquiry" if no clear topic emerges.
        "keyFrustration": string | null,          // The single most significant pain point or issue the customer expressed. If none, use `null`.
        "coreObjective": string | null,           // The primary goal the customer was trying to achieve. If unclear, use `null`.
        "effortScore": integer (1‑5),             // An integer from 1 to 5 representing the customer's perceived effort. See below for scoring rubric.
        "resolutionStatus": "Resolved" | "Unresolved" | "No Engagement", // See rules below
        "sentimentLabel": "Positive" | "Neutral" | "Negative", // See rules below
        "sentimentSummary": string,               // A brief (max 20 words) summary of the customer's emotional state (e.g., "Frustrated by repeated login failures but satisfied with the final solution.").
        "churnRisk": "High" | "Medium" | "Low",   // Likelihood of the customer leaving the service. See below for scoring rubric.
        "featureRequest": string | null,          // A summary of any new feature or product improvement the customer suggested. If none, use `null`.
        "escalationRecommended": boolean          // A boolean indicating if a manager should review this case. `true`: If `resolutionStatus` is "Unresolved" OR `churnRisk` is "High" OR the customer explicitly asks to speak to a manager. `false`: In all other cases.
        }}

        ====================================================
        Scoring / classification rules
        ----------------------------------------------------
        ResolutionStatus:
        {resolution_logic}
        
        SentimentLabel:
        Lean positive. Classify as "Positive" or "Neutral" unless the customer's language is explicitly and strongly negative.

        EffortScore (assess total friction & repetition):
        1  Effortless  – single interaction, no repeats
        2  Low         – ≤1 clarification or ≤30‑sec wait hints
        3  Moderate    – 2‑3 clarifications, some wait or confusion
        4  High        – 4‑5 clarifications OR customer restates issue ≥2×
        5  Very High   – loops, long holds, or customer says effort is “too much”, “ridiculous”, etc.

        ChurnRisk:
        High    – Negative sentiment AND (issue unresolved OR cancel/leave language)
        Medium  – Neutral/negative sentiment with moderate‑high effort but no explicit leave signals
        Low     – Positive sentiment OR issue resolved with low effort

        EscalationRecommended:
        true  if (resolutionStatus = "Unresolved") OR (churnRisk = "High") OR customer requests supervisor/escalation
        false otherwise

        ====================================================
        Formatting constraints
        ----------------------------------------------------
        • Return **only** the JSON object (no markdown, headings, or code fences).  
        • Do not add, remove, or reorder keys.  
        • Use null (not "None") where information is absent.  
        • Escape all internal quotation marks.  
        • Keep values concise; avoid hallucinating details not present in the transcript.
        • For conversationTitle: Look at the first 3-5 user messages, skip greetings/short responses, extract the main topic/intent, and create a 3-5 word descriptive title.

        ====================================================
        Transcript
        ----------------------------------------------------
        {transcript}
        """
        
        try:
            print("Sending request to Gemini API...")
            response = self.client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt
            )
            print(f"Received response from Gemini: {response.text[:100]}...")
            
            # Clean up the response to extract only the JSON part
            json_response_text = response.text.strip()
            if json_response_text.startswith("```json"):
                json_response_text = json_response_text[7:]
            if json_response_text.endswith("```"):
                json_response_text = json_response_text[:-3]
            
            print(f"Parsed JSON text: {json_response_text[:100]}...")
            return json.loads(json_response_text)
        except (json.JSONDecodeError, AttributeError) as e:
            print(f"Error decoding JSON from Gemini response: {e}")
            print(f"Raw response: {response.text}")
            return {
                "error": "Failed to parse Gemini response",
                "raw_response": response.text
            }
        except Exception as e:
            print(f"Unexpected error in analyze_transcript: {str(e)}")
            return {
                "status": "error",
                "message": str(e)
            }

    def extract_product_context(self, text_content: str, model: str = "gemini-2.5-flash") -> dict:
        prompt = f"""
            You are helping onboard a user into an AI system that needs to understand their company or product.

            Here is the content scraped from their site:

            ---
            {text_content}
            ---

            From this, extract the following structured information:

            - Company name
            - Product name (if different from company)
            - Product summary (1–2 sentence description)
            - 3–5 key features as bullet points
            - Tone/personality (e.g. friendly, technical, minimal)
            - Help center or documentation link (if present)

            Respond in valid JSON format, like this:

            {{
            "company": "...",
            "product": "...",
            "summary": "...",
            "keyFeatures": ["...", "..."],
            "toneGuide": "...",
            "helpCenterUrl": "..."
            }}
            """
        try:
            print(f"Sending request to Gemini API model {model} for product context extraction...")
            
            # Using the newer client API
            response = self.client.models.generate_content(
                model=model,
                contents=prompt,
            )
            
            print(f"Received response from Gemini: {response.text[:150]}...")
            
            json_text = response.text.strip()
            if json_text.startswith("```json"):
                json_text = json_text[7:]
            if json_text.endswith("```"):
                json_text = json_text[:-3]

            return json.loads(json_text)
            
        except json.JSONDecodeError as e:
            print(f"Error decoding JSON from Gemini response: {e}")
            print(f"Raw response text: {response.text}")
            return {"error": "Failed to parse Gemini response as JSON", "raw": response.text}
        except Exception as e:
            print(f"An unexpected error occurred: {e}")
            return {"error": f"An unexpected error occurred: {str(e)}"}

    def process_walkthrough_video(self, video_url: str, video_storage_path: str) -> dict:
        """
        Process a walkthrough video using Gemini Pro 2.5 to extract context and insights.
        
        Args:
            video_url: Storage download URL for the video
            video_storage_path: Storage path for the video file
        
        Returns:
            dict: Extracted context and insights from the video
        """
        try:
            print(f"Processing walkthrough video from URL: {video_url}")
            
            # Download video from Storage
            with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as temp_file:
                response = requests.get(video_url)
                response.raise_for_status()
                temp_file.write(response.content)
                temp_video_path = temp_file.name
            
            print(f"Downloaded video to temporary file: {temp_video_path}")
            
            # Upload video to Gemini using the modern SDK
            myfile = self.client.files.upload(file=temp_video_path)
            print(f"Uploaded video to Gemini: {myfile}")
            
            # Wait for file to become active (Gemini needs time to process uploads)
            print("Waiting for file to become active...")
            max_wait_time = 300  # 5 minutes max wait
            wait_time = 0
            
            while wait_time < max_wait_time:
                try:
                    # Check file status
                    file_info = self.client.files.get(name=myfile.name)
                    print(f"File state: {file_info.state}")
                    
                    if file_info.state == "ACTIVE":
                        print("File is now active and ready for processing")
                        break
                    elif file_info.state == "FAILED":
                        raise Exception(f"File processing failed: {file_info.state}")
                    
                    # Wait before checking again
                    time.sleep(10)
                    wait_time += 10
                    
                except Exception as e:
                    print(f"Error checking file status: {e}")
                    time.sleep(10)
                    wait_time += 10
            
            if wait_time >= max_wait_time:
                raise Exception("File did not become active within the timeout period")
            
            # Generate context analysis prompt
            prompt = """
            You are an expert product documentation analyst. You are being provided with a recording of a live training session between a customer success manager and a new user learning a software platform. Your task is to extract and transform every piece of relevant product knowledge from the video into detailed, structured documentation that can be used to train an AI product assistant.

            ## Core Objective
            Create comprehensive documentation that enables an AI assistant to expertly guide users through the platform, even if they've never seen it before.

            ## Required Output Sections:

            ### 1. Comprehensive UX Mapping
            Document every distinct page, screen, or interface shown in the video:

            **For each page/screen, capture:**
            - Page name or title (visible or inferred)
            - Primary purpose and core functions
            - Complete UI inventory:
              - Navigation elements (top nav, sidebar, breadcrumbs)
              - Interactive components (buttons, dropdowns, toggles, sliders)
              - Data displays (tables, charts, dashboards, lists)
              - Input fields and forms
              - Modals, popups, and overlays
            - Layout structure and visual hierarchy
            - State variations (empty states, loading states, error states)
            - Interactive behaviors (hover effects, tooltips, expandable sections)
            - Access permissions or user role restrictions mentioned
            - Transitions and navigation paths to/from other screens

            ### 2. Step-by-Step User Workflows
            Identify and document all demonstrated user journeys:

            **For each workflow:**
            - Workflow name and primary goal
            - User personas or roles involved
            - Prerequisites and starting conditions
            - Detailed step-by-step process:
              - Specific screen locations
              - Exact UI interactions (click X button, select Y from dropdown)
              - Data inputs required
              - Validation rules and constraints
            - Success indicators and completion states
            - Alternative paths or branching scenarios
            - Common variations or shortcuts mentioned

            ### 3. Feature Deep-Dive Documentation
            **Core Features & Capabilities:**
            - Feature names and descriptions
            - Business value and use cases
            - Configuration options and customization
            - Integration points with other features
            - Limitations or constraints

            **Data and Content Management:**
            - Types of data the platform handles
            - Import/export capabilities
            - Data formatting requirements
            - Storage and organization principles

            ### 4. Terminology & Concepts Glossary
            Create a comprehensive glossary including:
            - Platform-specific terminology
            - Industry jargon or technical terms
            - Feature names and acronyms
            - UI element names (if custom or unique)
            - Business concepts and metrics
            - For each term: definition, context of use, and UI location where it appears

            ### 5. Troubleshooting & User Support
            **Common Questions & Confusion Points:**
            - Questions the user asked during the session
            - Areas where the CSM provided clarification
            - Common mistakes or misunderstandings addressed
            - Tips, tricks, and best practices shared

            **Error States & Edge Cases:**
            - Error messages shown or discussed
            - What causes common errors
            - How to resolve or prevent issues
            - System limitations that users should know

            ### 6. AI Assistant Training Prompts
            **For each major feature or workflow, provide:**
            - 3-5 sample user questions with varying complexity
            - Detailed response templates that reference specific UI elements
            - Context-aware follow-up suggestions
            - Escalation triggers (when to suggest human help)

            **Example format:**
            ```
            User Question: "How do I...?"
            AI Response: "To [achieve goal], follow these steps: 1. Navigate to [specific page] by clicking [specific element]..."
            Follow-up: "Would you like me to explain [related feature] or help you with [next logical step]?"
            ```

            ## Formatting & Quality Guidelines:

            **Structure:**
            - Use clear, hierarchical headings
            - Bullet points for lists and steps
            - Numbered sequences for workflows
            - Consistent terminology throughout

            **Clarity Standards:**
            - Include specific screen references for every instruction
            - Use exact UI element names when visible
            - Mark uncertain information with [[needs verification]]
            - Prioritize information that directly impacts user success
            - Focus on actionable, practical guidance

            **Completeness Checks:**
            - Ensure every demonstrated feature is documented
            - Capture both happy path and edge cases
            - Include context for when/why users would perform actions
            - Note any dependencies between features or workflows

            **AI-Ready Formatting:**
            - Write responses in the voice the AI should use
            - Include specific UI references for precise guidance
            - Anticipate follow-up questions users might have
            - Structure information for easy retrieval and context-switching

            This documentation should be comprehensive enough that an AI trained on it could provide expert-level guidance to users at any skill level, helping them accomplish their goals efficiently and confidently.
            """
            
            # Generate content with video using the modern SDK
            response = self.client.models.generate_content(
                model="gemini-2.5-pro",
                contents=[myfile, prompt]
            )
            
            print(f"Received analysis from Gemini: {response.text[:200]}...")
            
            # Clean up temporary file
            os.unlink(temp_video_path)
            
            # Clean up uploaded file from Gemini (optional - files auto-expire)
            try:
                self.client.files.delete(name=myfile.name)
                print("Deleted file from Gemini")
            except Exception as e:
                print(f"Note: Could not delete file from Gemini: {e}")
            
            print("Cleaned up temporary files")
            
            return {
                "status": "success",
                "context": response.text,
                "analysis_timestamp": None
            }
            
        except requests.RequestException as e:
            print(f"Error downloading video: {e}")
            return {
                "status": "error",
                "message": f"Failed to download video: {str(e)}"
            }
        except Exception as e:
            print(f"Error processing walkthrough video: {e}")
            return {
                "status": "error",
                "message": f"Video processing failed: {str(e)}"
            }

    def research_company_from_url(self, domain: str, timeout_seconds: float = 9.0) -> dict | None:
        """
        Research a company using Gemini's URL Context Tool.

        This tool allows Gemini to directly fetch and analyze webpage content
        without needing separate scraping infrastructure.

        Args:
            domain: The company domain to research (e.g., "acme.com")
            timeout_seconds: Maximum time to wait for research (default 9.0s)

        Returns:
            dict with company context if successful, None if failed/timeout
        """
        from google.genai.types import GenerateContentConfig

        url = f"https://{domain}"

        tools = [{"url_context": {}}]

        prompt = f"""
Analyze the company website at {url} and extract DETAILED information about this company.

CRITICAL RULES:
- Be FACTUAL and SPECIFIC - we need rich context for personalization
- If you cannot find clear information for a field, you MUST use "Not specified"
- It's better to return "Not specified" than to guess and be wrong
- Do NOT use marketing fluff - extract concrete facts only

EDGE CASES:
- Parked domain or under construction → all fields "Not specified"
- Non-English website → still extract if possible, note language in tone_hints
- Personal portfolio → use person's name as company_name

EXTRACT (be detailed):

1. company_name - The official company name (not tagline)

2. what_they_do - DETAILED description (2-3 sentences):
   - Their core product/service
   - The specific problems they solve
   - Key features or capabilities
   - NOT mission statements or marketing fluff

3. who_they_sell_to - Be SPECIFIC:
   - Company size (startup, SMB, mid-market, enterprise)
   - Industry focus if any
   - Who the buyer typically is (e.g., "Sold to operations directors or project managers")
   - "Mid-size construction firms (50-500 employees)" NOT "companies"

4. primary_users - WHO actually uses their product day-to-day:
   - Specific roles (e.g., "Project managers", "Field workers", "Legal ops teams")
   - How they use it (e.g., "Project managers schedule jobs. Field supervisors log progress via mobile app.")
   - If unclear, use "Not specified"

5. industry - Use compound format:
   - "B2B SaaS / HR Tech" not just "SaaS"
   - Include B2B vs B2C distinction

6. product_type - One of:
   - "SaaS application"
   - "API/platform"
   - "marketplace"
   - "agency/services"
   - "e-commerce"
   - "content/media"
   - "hardware"
   - "Not specified"

7. tone_hints - Communication style observed (professional, casual, technical, friendly)

8. key_visuals - Describe any product screenshots, UI demos, diagrams, or figures visible on the website:
   - What does the product interface look like?
   - Key visual elements (dashboards, charts, workflows, etc.)
   - If no visuals found, use "Not specified"

EXAMPLES:

Good (detailed):
{{
  "company_name": "BuildFlow",
  "what_they_do": "Project management software that helps construction teams track projects, manage subcontractors, and coordinate field work. Key features include job scheduling, budget tracking, and document management.",
  "who_they_sell_to": "Mid-size general contractors (50-500 employees) and construction management firms. Typically sold to operations directors or project managers.",
  "primary_users": "Project managers use it to schedule and track jobs. Field supervisors use the mobile app to log progress and issues. Office staff use it for invoicing and document management.",
  "industry": "B2B SaaS / Construction Tech",
  "product_type": "SaaS application",
  "tone_hints": "professional, practical, construction-industry focused",
  "key_visuals": "Dashboard showing active projects on a Gantt chart, mobile app screenshots of field reporting, and a workflow diagram for project approval process."
}}

Bad (too vague):
{{
  "company_name": "BuildFlow Inc.",
  "what_they_do": "Construction management platform",
  "who_they_sell_to": "Construction companies",
  "primary_users": "Not specified",
  "industry": "Technology",
  "product_type": "SaaS",
  "tone_hints": "modern",
  "key_visuals": "Not specified"
}}

Respond in valid JSON only (no markdown code blocks).
        """

        # Define schema for structured output
        response_schema = {
            "type": "object",
            "properties": {
                "company_name": {"type": "string", "description": "Official company name"},
                "what_they_do": {"type": "string", "description": "Detailed description of core business including problems solved and key capabilities"},
                "who_they_sell_to": {"type": "string", "description": "Target customers including company size, industry focus, and buyer persona"},
                "primary_users": {"type": "string", "description": "Specific roles and how they use the product day-to-day"},
                "industry": {"type": "string", "description": "Industry classification"},
                "product_type": {"type": "string", "description": "Business model type"},
                "tone_hints": {"type": "string", "description": "Communication style observed"},
                "key_visuals": {"type": "string", "description": "Description of product screenshots, UI visuals, diagrams found on website"},
            },
            "required": ["company_name", "what_they_do", "who_they_sell_to", "industry"],
        }

        try:
            print(f"Researching company from URL: {url}")

            # Use gemini-3.1-pro-preview which supports structured output with tools
            response = self.client.models.generate_content(
                model="gemini-3.1-pro-preview",
                contents=prompt,
                config=GenerateContentConfig(
                    tools=tools,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                )
            )

            print(f"Received response from Gemini for company research: {response.text[:200]}...")

            # With structured output, response is guaranteed valid JSON
            result = json.loads(response.text)
            result["domain"] = domain
            result["research_successful"] = True

            # Extract token usage from Gemini response
            usage = None
            if hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage = {
                    "input_tokens": getattr(response.usage_metadata, 'prompt_token_count', None),
                    "output_tokens": getattr(response.usage_metadata, 'candidates_token_count', None),
                    "total_tokens": getattr(response.usage_metadata, 'total_token_count', None),
                }

            # Trace to Langfuse with company_research tag for filtering
            trace_generation(
                name="company-research",
                model="gemini-3.1-pro-preview",
                input={"domain": domain, "prompt": prompt[:500]},
                output=result,
                usage=usage,
                metadata={"domain": domain, "company_name": result.get("company_name")},
                trace_type="company_research",
            )

            print(f"Successfully extracted company context for {domain}: {result.get('company_name')}")
            return result

        except Exception as e:
            print(f"Company research failed for {domain}: {e}")
            # Trace failure with company_research tag
            trace_generation(
                name="company-research",
                model="gemini-3.1-pro-preview",
                input={"domain": domain},
                output={"error": str(e)},
                metadata={"domain": domain},
                level="ERROR",
                trace_type="company_research",
            )
            return None

    def crawl_company_pages(self, domain: str) -> dict[str, str]:
        """
        Discover and crawl high-signal company pages.

        The previous implementation guessed a few hardcoded paths and asked
        Gemini's URL tool to read them. That was brittle. This version:
        1. Discovers likely pages from sitemap.xml and homepage links
        2. Fetches page HTML directly and extracts visible text
        3. Falls back to Gemini URL context only when direct extraction is weak

        Args:
            domain: The company domain (e.g., "haulvana.com")

        Returns:
            Dict mapping page labels to extracted text content.
            Empty strings for pages that couldn't be crawled.
        """
        normalized_domain = self._normalize_domain(domain)
        base_url = f"https://{normalized_domain}"
        exa_pages = self._crawl_company_pages_with_exa(base_url)
        if self._has_sufficient_crawl_coverage(exa_pages):
            successful = sum(1 for value in exa_pages.values() if value)
            print(f"Pre-crawl complete: {successful} Exa page(s) extracted for {normalized_domain}")
            return exa_pages

        pages_to_crawl = self._discover_company_pages(base_url)
        crawled_pages: dict[str, str] = dict(exa_pages)

        for label, url in pages_to_crawl.items():
            if crawled_pages.get(label):
                continue
            try:
                page_text = self._fetch_visible_page_text(url)
                if len(page_text) < self.MIN_PAGE_TEXT_CHARS:
                    page_text = self._extract_page_text_with_gemini(url)

                if len(page_text) >= self.MIN_PAGE_TEXT_CHARS:
                    crawled_pages[label] = page_text
                    print(f"  [{label}] Extracted {len(page_text)} chars from {url}")
                else:
                    crawled_pages[label] = ""
                    print(f"  [{label}] Too little content from {url}, skipping")
            except Exception as e:
                print(f"  [{label}] Failed to crawl {url}: {e}")
                crawled_pages[label] = ""

        successful = sum(1 for value in crawled_pages.values() if value)
        print(f"Pre-crawl complete: {successful}/{len(pages_to_crawl)} pages extracted for {normalized_domain}")
        return crawled_pages

    def _crawl_company_pages_with_exa(self, base_url: str) -> dict[str, str]:
        """Use Exa subpage crawling as the primary discovery and retrieval path."""
        if self.exa is None:
            return {}

        try:
            result = self.exa.get_contents(
                urls=[base_url],
                text=True,
                livecrawl="preferred",
                livecrawl_timeout=12000,
                subpages=self.EXA_SUBPAGES,
                subpage_target=self.EXA_SUBPAGE_TARGET,
            )
        except Exception as e:
            print(f"  [exa] Subpage crawl failed for {base_url}: {e}")
            return {}

        if not result.results:
            return {}

        root = result.results[0]
        candidates: list[dict[str, str]] = []
        root_url = getattr(root, "url", None) or base_url
        root_text = self._normalize_exa_text(getattr(root, "text", "") or "")
        normalized_root_url = self._normalize_discovered_url(root_url, base_url=base_url)
        if normalized_root_url and root_text:
            candidates.append({"url": normalized_root_url, "text": root_text, "label": "homepage"})

        for subpage in getattr(root, "subpages", None) or []:
            url = self._exa_value(subpage, "url")
            normalized_url = self._normalize_discovered_url(url, base_url=base_url) if url else None
            if not normalized_url:
                continue
            text = self._normalize_exa_text(self._exa_value(subpage, "text") or "")
            if not text:
                continue
            candidates.append(
                {
                    "url": normalized_url,
                    "text": text,
                    "title": self._exa_value(subpage, "title") or "",
                }
            )

        if not candidates:
            return {}

        selected: dict[str, str] = {}
        homepage_candidate = next((item for item in candidates if item.get("label") == "homepage"), None)
        if homepage_candidate and len(homepage_candidate["text"]) >= self.MIN_PAGE_TEXT_CHARS:
            selected["homepage"] = homepage_candidate["text"]

        candidate_urls = [item["url"] for item in candidates]
        for label, keywords in self.CRAWL_BUCKETS.items():
            best_url = self._select_best_candidate(candidate_urls, keywords)
            if not best_url:
                continue
            best_item = next((item for item in candidates if item["url"] == best_url), None)
            if best_item and len(best_item["text"]) >= self.MIN_PAGE_TEXT_CHARS:
                selected[label] = best_item["text"]

        if selected:
            successful = sum(1 for value in selected.values() if value)
            print(f"  [exa] Extracted {successful} page(s) via Exa subpage crawling from {base_url}")
        return selected

    @staticmethod
    def _exa_value(item, key: str):
        if isinstance(item, dict):
            return item.get(key)
        return getattr(item, key, None)

    @staticmethod
    def _normalize_exa_text(text: str) -> str:
        normalized = (text or "").strip()
        return re.sub(r"\n{3,}", "\n\n", normalized)

    @staticmethod
    def _has_sufficient_crawl_coverage(crawled_pages: dict[str, str]) -> bool:
        if not crawled_pages:
            return False
        successful = sum(1 for value in crawled_pages.values() if value)
        return successful >= 2 or bool(crawled_pages.get("pricing"))

    @classmethod
    def _normalize_domain(cls, domain: str) -> str:
        raw = (domain or "").strip()
        if raw.startswith("http://") or raw.startswith("https://"):
            parsed = urlparse(raw)
            return parsed.netloc or parsed.path
        return raw

    @classmethod
    def _extract_internal_links(cls, html: str, base_url: str) -> list[str]:
        links: list[str] = []
        seen: set[str] = set()
        for match in re.finditer(r'href=["\\\']([^"\\\']+)["\\\']', html or "", re.IGNORECASE):
            href = (match.group(1) or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            absolute = urljoin(base_url, href)
            parsed = urlparse(absolute)
            if parsed.scheme not in {"http", "https"}:
                continue
            if parsed.netloc != urlparse(base_url).netloc:
                continue
            normalized = parsed._replace(fragment="", query="").geturl().rstrip("/")
            if normalized not in seen:
                seen.add(normalized)
                links.append(normalized)
        return links

    @classmethod
    def _html_to_visible_text(cls, html: str) -> str:
        parser = _VisibleTextParser()
        parser.feed(html or "")
        parser.close()
        text = parser.get_text()
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _fetch_html(self, url: str) -> str:
        response = httpx.get(
            url,
            timeout=self.CRAWL_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 HobbesCrawler/1.0"},
        )
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        if "html" not in content_type and "xml" not in content_type:
            return ""
        return response.text

    def _fetch_visible_page_text(self, url: str) -> str:
        html = self._fetch_html(url)
        return self._html_to_visible_text(html)

    def _discover_company_pages(self, base_url: str) -> dict[str, str]:
        candidates: list[str] = [base_url.rstrip("/")]

        try:
            homepage_html = self._fetch_html(base_url)
            candidates.extend(self._extract_internal_links(homepage_html, base_url))
        except Exception as e:
            print(f"  [homepage] Failed to fetch homepage link graph from {base_url}: {e}")

        # Sitemap is a supplement, not the primary discovery mechanism.
        candidates.extend(self._discover_sitemap_urls(base_url))

        deduped: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            normalized = self._normalize_discovered_url(candidate, base_url=base_url)
            if normalized and normalized not in seen:
                seen.add(normalized)
                deduped.append(normalized)

        selected: dict[str, str] = {"homepage": base_url.rstrip("/")}
        for label, keywords in self.CRAWL_BUCKETS.items():
            match = self._select_best_candidate(deduped, keywords)
            if match and match != selected["homepage"]:
                selected[label] = match

        # Conservative fallback only when discovery found nothing topical.
        if len(selected) == 1:
            fallback_paths = {
                "pricing": "/pricing",
                "product": "/product",
                "security": "/security",
                "about": "/about",
            }
            for label, path in fallback_paths.items():
                selected[label] = f"{base_url.rstrip('/')}{path}"

        # Keep the crawl bounded.
        trimmed: dict[str, str] = {}
        for label in ["homepage", "pricing", "product", "integrations", "security", "customers", "about"]:
            if label in selected:
                trimmed[label] = selected[label]
            if len(trimmed) >= self.MAX_CRAWL_PAGES:
                break
        return trimmed

    @classmethod
    def _normalize_discovered_url(cls, url: str, *, base_url: str) -> str | None:
        parsed = urlparse((url or "").strip())
        if parsed.scheme not in {"http", "https"}:
            return None
        if parsed.netloc != urlparse(base_url).netloc:
            return None
        normalized = parsed._replace(fragment="", query="").geturl().rstrip("/")
        path = urlparse(normalized).path.lower()
        if cls._looks_like_asset_path(path):
            return None
        return normalized

    @staticmethod
    def _looks_like_asset_path(path: str) -> bool:
        asset_suffixes = (
            ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
            ".woff", ".woff2", ".ttf", ".eot", ".pdf", ".json", ".xml",
            ".mp4", ".webm", ".mov", ".avi", ".zip", ".css", ".js",
        )
        return path.endswith(asset_suffixes)

    def _discover_sitemap_urls(self, base_url: str) -> list[str]:
        sitemap_url = f"{base_url.rstrip('/')}/sitemap.xml"
        return self._read_sitemap_urls(sitemap_url, base_url=base_url, remaining=self.MAX_SITEMAP_FILES)

    def _read_sitemap_urls(self, sitemap_url: str, *, base_url: str, remaining: int) -> list[str]:
        if remaining <= 0:
            return []
        try:
            response = httpx.get(
                sitemap_url,
                timeout=self.CRAWL_TIMEOUT_SECONDS,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 HobbesCrawler/1.0"},
            )
            response.raise_for_status()
            root = ET.fromstring(response.text)
            namespace = "http://www.sitemaps.org/schemas/sitemap/0.9"
            ns = {"sm": namespace}
            tag = root.tag.rsplit("}", 1)[-1]

            if tag == "urlset":
                urls: list[str] = []
                for url_elem in root.findall(".//sm:url", ns):
                    loc_elem = url_elem.find("sm:loc", ns)
                    if loc_elem is not None and loc_elem.text:
                        urls.append(loc_elem.text.strip())
                return urls

            if tag == "sitemapindex":
                urls: list[str] = []
                for sitemap_elem in root.findall(".//sm:sitemap", ns):
                    loc_elem = sitemap_elem.find("sm:loc", ns)
                    if loc_elem is None or not loc_elem.text:
                        continue
                    urls.extend(
                        self._read_sitemap_urls(
                            loc_elem.text.strip(),
                            base_url=base_url,
                            remaining=remaining - 1,
                        )
                    )
                return urls

            return []
        except Exception:
            return []

    @classmethod
    def _score_candidate(cls, url: str, keywords: list[str]) -> int:
        parsed = urlparse(url)
        path = parsed.path.lower().strip("/")
        if not path:
            return 0
        score = 0
        for keyword in keywords:
            if keyword in path:
                score += 10
            slug = path.split("/")[-1]
            if slug == keyword:
                score += 5
        score -= path.count("/")
        return score

    @classmethod
    def _select_best_candidate(cls, urls: list[str], keywords: list[str]) -> str | None:
        best_url = None
        best_score = 0
        for url in urls:
            score = cls._score_candidate(url, keywords)
            if score > best_score:
                best_score = score
                best_url = url
        return best_url

    def _extract_page_text_with_gemini(self, url: str) -> str:
        from google.genai.types import GenerateContentConfig

        prompt = f"""Visit {url} and extract the page's visible text content.

RULES:
- Focus on visible text only
- Preserve meaningful headings, bullets, pricing tables, and compliance details
- Do not summarize
- If the page is unavailable, return exactly: Page not found

Return only the extracted page text."""

        response = self.client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=GenerateContentConfig(
                tools=[{"url_context": {}}],
            ),
        )
        page_text = (response.text or "").strip()
        if any(skip in page_text.lower() for skip in ["page not found", "404", "not found"]):
            return ""
        return page_text
