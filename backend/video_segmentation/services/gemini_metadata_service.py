"""
Gemini Metadata Generation Service.

Uses Gemini 3.1 Pro Preview to automatically generate rich metadata for video segments.
Analyzes video content at specific timestamps to create labels, descriptions,
tags, AI context, and content types.
"""

import asyncio
import logging
import os
from typing import Dict, Any, List, Optional
import json

import google.genai as genai
from google.genai import types
import httpx
import tempfile
from services.langfuse_service import trace_generation

logger = logging.getLogger(__name__)


class GeminiMetadataService:
    """Service for generating segment metadata using Gemini 3.1 Pro Preview video analysis."""

    MODEL_NAME = "gemini-3.1-pro-preview"

    def __init__(self, api_key: str = None):
        """
        Initialize the Gemini metadata service.

        Args:
            api_key: Gemini API key. If not provided, reads from GEMINI_API_KEY env var.
        """
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables")
        self.client = genai.Client(
            api_key=self.api_key,
            http_options={'api_version': 'v1alpha'}
        )

    async def _download_and_upload_video(self, video_url: str) -> tuple[Any, str]:
        """
        Download ``video_url`` to a local temp file, upload to Gemini, and
        wait for the file to become ACTIVE.

        On any failure partway through the flow, the temp file and the
        uploaded Gemini file (if already created) are cleaned up before the
        exception propagates — the caller's ``finally`` block cannot see
        them because tuple-unpacking never happens on raise.

        Returns:
            (uploaded_file, temp_video_path) tuple. On success the caller
            owns both resources and is responsible for unlinking
            ``temp_video_path`` and deleting the uploaded file from Gemini
            via ``_delete_uploaded_file``.
        """
        logger.info("[GEMINI_METADATA] Downloading video from URL: %s", video_url)
        temp_video_path: Optional[str] = None
        uploaded_file: Any = None
        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                async with client.stream("GET", video_url) as response:
                    response.raise_for_status()
                    with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as temp_file:
                        async for chunk in response.aiter_bytes():
                            temp_file.write(chunk)
                        temp_video_path = temp_file.name

            logger.info("[GEMINI_METADATA] Downloaded video to: %s", temp_video_path)

            logger.info("[GEMINI_METADATA] Uploading video to Gemini...")
            uploaded_file = await asyncio.to_thread(
                self.client.files.upload,
                file=temp_video_path,
            )
            logger.info("[GEMINI_METADATA] Uploaded file: %s", uploaded_file.name)

            logger.info("[GEMINI_METADATA] Waiting for file to become active...")
            max_wait_time = 300  # 5 minutes max
            wait_time = 0
            while wait_time < max_wait_time:
                file_info = await asyncio.to_thread(
                    self.client.files.get,
                    name=uploaded_file.name,
                )
                logger.info("[GEMINI_METADATA] File state: %s", file_info.state)
                if file_info.state == "ACTIVE":
                    logger.info("[GEMINI_METADATA] File is now active")
                    return uploaded_file, temp_video_path
                if file_info.state == "FAILED":
                    raise Exception(f"File processing failed: {file_info.state}")
                await asyncio.sleep(10)
                wait_time += 10

            raise Exception("File did not become active within timeout period")
        except BaseException:
            # Resources were created but will never reach the caller — the
            # tuple-unpack on raise leaves their variables unbound, so the
            # caller's ``finally`` cannot clean them up.  Do it here.
            if uploaded_file is not None:
                await self._delete_uploaded_file(uploaded_file)
            self._cleanup_temp_file(temp_video_path)
            raise

    async def _delete_uploaded_file(self, uploaded_file: Any) -> None:
        """Best-effort delete of an uploaded Gemini file."""
        try:
            await asyncio.to_thread(
                self.client.files.delete,
                name=uploaded_file.name,
            )
            logger.info("[GEMINI_METADATA] Deleted file from Gemini")
        except Exception as e:
            logger.warning("[GEMINI_METADATA] Could not delete file from Gemini: %s", e)

    @staticmethod
    def _cleanup_temp_file(temp_video_path: Optional[str]) -> None:
        if not temp_video_path:
            return
        try:
            os.unlink(temp_video_path)
            logger.info("[GEMINI_METADATA] Cleaned up temporary file")
        except Exception as e:
            logger.warning("[GEMINI_METADATA] Failed to clean up temp file: %s", e)

    async def generate_batch_metadata(
        self,
        video_url: str,
        segments: List[Dict[str, Any]],
        *,
        metadata_instructions: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Generate metadata for a single batch of segments.

        Unlike :meth:`generate_segment_metadata`, this method does NOT compute
        overview tour positions — those must be computed once across all
        segments via :meth:`compute_overview_positions` after every batch has
        been persisted.

        Used by the Step Functions Map-state fan-out so that each Lambda
        invocation handles a small batch and finishes well under the 15-minute
        Lambda cap even on very long videos with hundreds of segments.
        """
        logger.info(
            "[GEMINI_METADATA] Generating metadata for batch of %d segments",
            len(segments),
        )

        temp_video_path = None
        uploaded_file = None
        try:
            uploaded_file, temp_video_path = await self._download_and_upload_video(video_url)

            metadata_list = await self._analyze_segments(
                uploaded_file,
                segments,
                include_overview=False,
                metadata_instructions=metadata_instructions,
            )
            logger.info(
                "[GEMINI_METADATA] Batch produced metadata for %d segments",
                len(metadata_list),
            )
            return metadata_list
        except httpx.HTTPError as e:
            logger.error("[GEMINI_METADATA] Error downloading video: %s", e)
            trace_generation(
                name="video-metadata-generation-batch",
                model=self.MODEL_NAME,
                input={"video_url": video_url[:100], "num_segments": len(segments)},
                output={"error": f"Failed to download video: {str(e)}"},
                level="ERROR",
            )
            raise Exception(f"Failed to download video: {str(e)}")
        except Exception as e:
            logger.error("[GEMINI_METADATA] Error generating batch metadata: %s", e, exc_info=True)
            trace_generation(
                name="video-metadata-generation-batch",
                model=self.MODEL_NAME,
                input={"video_url": video_url[:100] if video_url else "unknown", "num_segments": len(segments)},
                output={"error": str(e)},
                level="ERROR",
            )
            raise
        finally:
            if uploaded_file is not None:
                await self._delete_uploaded_file(uploaded_file)
            self._cleanup_temp_file(temp_video_path)

    async def compute_overview_positions(
        self,
        segments_with_metadata: List[Dict[str, Any]],
    ) -> Dict[str, int]:
        """
        Compute overview-tour positions for a set of segments whose metadata
        has already been generated and persisted.

        Args:
            segments_with_metadata: List of dicts with keys:
                segment_id, label, description, content_type, start_time, end_time

        Returns:
            Dict mapping segment_id -> 1-indexed overview_position for the
            subset of segments that belong in the overview tour.
        """
        # Reuse the existing prompt-building logic by adapting the shape.
        metadata_list = [
            {
                "segment_id": s.get("segment_id"),
                "label": s.get("label", ""),
                "description": s.get("description", ""),
                "content_type": s.get("content_type", ""),
            }
            for s in segments_with_metadata
        ]
        segments = [
            {
                "segment_id": s.get("segment_id"),
                "start_time": s.get("start_time", 0),
                "end_time": s.get("end_time", 0),
            }
            for s in segments_with_metadata
        ]
        return await self._generate_overview_positions(metadata_list, segments)

    async def generate_segment_metadata(
        self,
        video_url: str,
        segments: List[Dict[str, Any]],
        *,
        metadata_instructions: Optional[str] = None,
        max_segments_per_batch: int = 40,
        max_prompt_chars: int = 120000,
    ) -> List[Dict[str, Any]]:
        """
        Generate metadata for multiple video segments including overview tour positions.

        Args:
            video_url: URL to the video file (can be HTTP URL or CloudGlue file URI)
            segments: List of segment dicts with start_time, end_time, and segment_id
                Example: [{"segment_id": "uuid", "start_time": 0.0, "end_time": 30.5}, ...]
            metadata_instructions: Optional user-provided instructions for how metadata
                should be generated or emphasized.

        Returns:
            List of metadata dicts for each segment, including:
            - label, description, tags, ai_context, content_type (as before)
            - overview_position: Integer (1, 2, 3...) if part of tour, null otherwise

        Raises:
            Exception: If video processing or API call fails
        """
        logger.info(
            "[GEMINI_METADATA] Starting metadata generation for %d segments",
            len(segments)
        )

        temp_video_path = None
        uploaded_file = None
        try:
            uploaded_file, temp_video_path = await self._download_and_upload_video(video_url)

            # Generate per-segment metadata in batches (no overview positions yet)
            segment_batches = self._split_segments_for_prompt(
                segments,
                max_segments=max_segments_per_batch,
                max_prompt_chars=max_prompt_chars,
            )
            logger.info(
                "[GEMINI_METADATA] Processing %d segments in %d batch(es)",
                len(segments),
                len(segment_batches),
            )

            # Run batches concurrently (bounded by a semaphore) to stay within the
            # Lambda 15-minute budget on long videos. Each call holds the same
            # uploaded_file reference, so Gemini deduplicates the video payload.
            max_concurrent_batches = int(os.getenv("GEMINI_METADATA_MAX_CONCURRENT_BATCHES", "5"))
            batch_semaphore = asyncio.Semaphore(max(1, max_concurrent_batches))

            async def _run_batch(index: int, batch_segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
                async with batch_semaphore:
                    logger.info(
                        "[GEMINI_METADATA] Running metadata batch %d/%d (%d segments)",
                        index + 1,
                        len(segment_batches),
                        len(batch_segments),
                    )
                    return await self._analyze_segments(
                        uploaded_file,
                        batch_segments,
                        include_overview=False,
                        metadata_instructions=metadata_instructions,
                    )

            batch_results = await asyncio.gather(
                *[_run_batch(i, batch) for i, batch in enumerate(segment_batches)]
            )

            metadata_list: List[Dict[str, Any]] = []
            for batch_metadata in batch_results:
                metadata_list.extend(batch_metadata)

            # Generate overview positions in a second pass using compact summaries
            overview_positions = await self._generate_overview_positions(metadata_list, segments)
            for meta in metadata_list:
                seg_id = meta.get("segment_id")
                meta["overview_position"] = overview_positions.get(seg_id)

            # Clean up uploaded file from Gemini (async)
            await self._delete_uploaded_file(uploaded_file)
            uploaded_file = None

            # Log overview tour segments
            overview_segments = [m for m in metadata_list if m.get("overview_position") is not None]
            if overview_segments:
                overview_segments.sort(key=lambda x: x.get("overview_position", 999))
                logger.info(
                    "[GEMINI_METADATA] Overview tour: %d segments in positions %s",
                    len(overview_segments),
                    [m.get("overview_position") for m in overview_segments]
                )

            logger.info(
                "[GEMINI_METADATA] Successfully generated metadata for %d segments",
                len(metadata_list)
            )

            return metadata_list

        except httpx.HTTPError as e:
            logger.error("[GEMINI_METADATA] Error downloading video: %s", e)
            trace_generation(
                name="video-metadata-generation",
                model=self.MODEL_NAME,
                input={"video_url": video_url[:100], "num_segments": len(segments)},
                output={"error": f"Failed to download video: {str(e)}"},
                level="ERROR",
            )
            raise Exception(f"Failed to download video: {str(e)}")
        except Exception as e:
            logger.error("[GEMINI_METADATA] Error generating metadata: %s", e, exc_info=True)
            trace_generation(
                name="video-metadata-generation",
                model=self.MODEL_NAME,
                input={"video_url": video_url[:100] if video_url else "unknown", "num_segments": len(segments)},
                output={"error": str(e)},
                level="ERROR",
            )
            raise
        finally:
            if uploaded_file is not None:
                await self._delete_uploaded_file(uploaded_file)
            self._cleanup_temp_file(temp_video_path)

    async def _analyze_segments(
        self,
        uploaded_file: Any,
        segments: List[Dict[str, Any]],
        *,
        include_overview: bool,
        metadata_instructions: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Analyze video segments using Gemini 3.1 Pro Preview and extract metadata including overview positions.

        Args:
            uploaded_file: Gemini uploaded file object
            segments: List of segment dicts with segment_id, start_time, and end_time

        Returns:
            List of metadata dicts with overview_position included
        """
        segments_text = self._build_segments_text(segments)
        prompt = self._build_metadata_prompt(
            segments_text,
            include_overview=include_overview,
            metadata_instructions=metadata_instructions,
        )

        logger.info("[GEMINI_METADATA] Sending analysis request to Gemini 3.1 Pro Preview...")
        logger.info("[GEMINI_METADATA] === PROMPT START ===")
        logger.info(prompt)
        logger.info("[GEMINI_METADATA] === PROMPT END ===")

        try:
            # Try HIGH resolution first; fall back to MEDIUM if the video
            # exceeds Gemini's token limit at high resolution.
            resolutions = [
                ("HIGH", types.MediaResolution.MEDIA_RESOLUTION_HIGH),
                ("MEDIUM", types.MediaResolution.MEDIA_RESOLUTION_MEDIUM),
            ]
            response = None
            for res_label, res_value in resolutions:
                try:
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model=self.MODEL_NAME,
                        contents=[uploaded_file, prompt],
                        config=types.GenerateContentConfig(
                            media_resolution=res_value,
                            response_mime_type="application/json"
                        )
                    )
                    break
                except Exception as res_err:
                    if "token count exceeds" in str(res_err) and res_label == "HIGH":
                        logger.warning(
                            "[GEMINI_METADATA] Video too large for %s resolution, retrying with MEDIUM...",
                            res_label,
                        )
                        continue
                    raise

            if response is None:
                raise Exception("Failed to get response from Gemini at any resolution")

            logger.info("[GEMINI_METADATA] Received response from Gemini")

            # Parse JSON response (guaranteed to be valid JSON with response_mime_type)
            logger.info("[GEMINI_METADATA] Parsing JSON response...")
            logger.info("[GEMINI_METADATA] === RAW RESPONSE START ===")
            logger.info(response.text)
            logger.info("[GEMINI_METADATA] === RAW RESPONSE END ===")
            parsed_response = json.loads(response.text)

            # Handle both dict and array formats
            if isinstance(parsed_response, dict):
                # Old format: {"metadata": [...]} - extract the array
                logger.info("[GEMINI_METADATA] Response is dict, extracting metadata array")
                if "metadata" in parsed_response:
                    metadata_list = parsed_response["metadata"]
                else:
                    logger.error("[GEMINI_METADATA] Dict response missing 'metadata' key. Keys: %s", list(parsed_response.keys()))
                    raise ValueError("Response dict must contain 'metadata' field")
            elif isinstance(parsed_response, list):
                # New format: [{...}, {...}] - use directly
                logger.info("[GEMINI_METADATA] Response is array")
                metadata_list = parsed_response
            else:
                logger.error("[GEMINI_METADATA] Unexpected response type: %s", type(parsed_response))
                raise ValueError("Response must be a JSON array or dict with 'metadata' field")

            # Validate we got the right number of segments
            if len(metadata_list) != len(segments):
                logger.warning(
                    "[GEMINI_METADATA] Expected %d metadata entries, got %d",
                    len(segments),
                    len(metadata_list)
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
            overview_segments = [m for m in metadata_list if m.get("overview_position") is not None]
            trace_generation(
                name="video-metadata-generation",
                model=self.MODEL_NAME,
                input={
                    "num_segments": len(segments),
                    "segment_ids": [s.get("segment_id") for s in segments[:5]],
                },
                output={
                    "num_metadata": len(metadata_list),
                    "num_overview_segments": len(overview_segments),
                },
                usage=usage,
                metadata={
                    "labels": [m.get("label") for m in metadata_list[:5]],
                    "content_types": list(set(m.get("content_type") for m in metadata_list)),
                },
            )

            # Log segment_ids in order returned by Gemini for debugging
            logger.info("[GEMINI_METADATA] Segment IDs in returned metadata (in order):")
            for i, meta in enumerate(metadata_list):
                logger.info(
                    "[GEMINI_METADATA]   [%d] segment_id=%s, label=%s",
                    i,
                    meta.get("segment_id", "MISSING"),
                    meta.get("label", "MISSING")
                )

            return metadata_list

        except json.JSONDecodeError as e:
            logger.error("[GEMINI_METADATA] Failed to parse JSON response: %s", e)
            logger.error("[GEMINI_METADATA] Raw response: %s", response.text)
            trace_generation(
                name="video-metadata-generation",
                model=self.MODEL_NAME,
                input={"num_segments": len(segments)},
                output={"error": f"JSON parse error: {str(e)}"},
                level="ERROR",
            )
            raise Exception(f"Failed to parse Gemini response as JSON: {str(e)}")
        except Exception as e:
            logger.error("[GEMINI_METADATA] Error during analysis: %s", e)
            trace_generation(
                name="video-metadata-generation",
                model=self.MODEL_NAME,
                input={"num_segments": len(segments)},
                output={"error": str(e)},
                level="ERROR",
            )
            raise

    def _build_segments_text(self, segments: List[Dict[str, Any]]) -> str:
        # Helper function to convert seconds to MM:SS format
        def seconds_to_mmss(seconds: float) -> str:
            """Convert seconds to MM:SS format (e.g., 217.5 -> 3:37)"""
            minutes = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{minutes}:{secs:02d}"

        # Build segment descriptions with sequential context for the prompt
        segment_descriptions = []
        for i, seg in enumerate(segments):
            start_mmss = seconds_to_mmss(seg['start_time'])
            end_mmss = seconds_to_mmss(seg['end_time'])
            duration = seg['end_time'] - seg['start_time']
            segment_id = seg.get('segment_id', f'segment-{i}')

            # Add context about previous and next segments
            context_parts = [
                f"Segment {i} (ID: {segment_id}): {start_mmss} - {end_mmss} (duration: {duration:.0f} seconds)"
            ]

            if i > 0:
                prev_end_mmss = seconds_to_mmss(segments[i-1]['end_time'])
                context_parts.append(f"  [Follows segment ending at {prev_end_mmss}]")

            if i < len(segments) - 1:
                next_start_mmss = seconds_to_mmss(segments[i+1]['start_time'])
                context_parts.append(f"  [Precedes segment starting at {next_start_mmss}]")

            # Include Cartesia transcript if available
            transcript = seg.get('speech_transcript', '')
            if transcript:
                context_parts.append(f"  Narration: \"{transcript}\"")

            segment_descriptions.append("\n".join(context_parts))

        return "\n\n".join(segment_descriptions)

    def _build_metadata_prompt(
        self,
        segments_text: str,
        *,
        include_overview: bool,
        metadata_instructions: Optional[str] = None,
    ) -> str:
        overview_section = ""
        output_section = ""
        instruction_section = ""

        if include_overview:
            overview_section = """

## OVERVIEW TOUR GUIDANCE

When setting overview_position values:
- **Include most segments** that demonstrate distinct features or functionality
- **Position 1**: Should be the intro/welcome segment
- **Logical flow**: Each position should build on the previous
- **Only exclude**: Redundant segments, pure transitions, or segments with no clear feature demonstration
- **Tell a story**: Intro → Core features → Advanced features
"""
            output_section = """
You must return a JSON object with TWO main sections:

1. **metadata**: An array with one object per segment
2. **suggested_overview_sequence**: An array of segment IDs for the recommended product tour
3. **sequence_rationale**: A brief explanation of the suggested order
"""
        else:
            output_section = """
You must return ONLY a JSON array of metadata objects (one per segment).
Do NOT include any overview tour fields or extra top-level keys.
"""

        if metadata_instructions and metadata_instructions.strip():
            instruction_section = f"""

## USER-PROVIDED METADATA INSTRUCTIONS

Follow these instructions while generating metadata, unless they conflict with the actual video content:
{metadata_instructions.strip()}
"""

        overview_instruction = (
            "7. **Set overview_position for most segments**: Include all segments that demonstrate distinct features in the tour"
            if include_overview
            else "7. **Set overview_position to null for all segments**"
        )
        example_overview = "4" if include_overview else "null"
        example_overview_2 = "3" if include_overview else "null"

        prompt = f"""You are an expert video content analyzer specializing in product demo analysis. You are analyzing a product demonstration video.

## YOUR TASK

Analyze the following video segments and generate HIGHLY DETAILED metadata for each.

**IMPORTANT**: Some segments include a "Narration" field — this is a precise, machine-generated transcript of exactly what the speaker says during that time range. This narration is your PRIMARY grounding signal. Base your label, description, and ai_context on what the narration says the speaker is discussing. Use the video for visual details (UI elements, screen layout) but do NOT let the video override the narration about what topic/feature is being covered.

{instruction_section}

{segments_text}

## ANALYSIS REQUIREMENTS

For EACH segment, you must:

1. **Read the Narration first** to understand what topic/feature the speaker is discussing
2. **Identify ALL visible UI elements**: buttons, dropdowns, modals, forms, tabs, sidebars, cards, etc.
3. **List ALL features/fields shown**: Every section, every editable field, every configuration option
4. **Note user actions**: Specific clicks, scrolls, toggles, selections demonstrated
5. **Specify editability**: Which fields/settings can be modified by users

## OUTPUT FORMAT
{output_section}

### Metadata Array Format

The metadata array should have one object per segment, containing these fields:

### 0. **segment_id** (string, REQUIRED)
- **CRITICAL**: Include the exact segment_id from the input (e.g., "00ef8339-bd9a-4911-9876-782736438d11")
- This ensures metadata is matched to the correct segment
- Copy the segment_id exactly as provided in the segment description above

### 1. **label** (string, 3-8 words)
- Emphasize the FEATURE NAME being demonstrated
- Be specific about the exact functionality
- Good: "User Dashboard Overview", "Report Builder Settings", "API Key Management"
- Bad: "Viewing Details", "Settings Page", "Dashboard"

### 2. **description** (string, 1-2 sentences)
- Start with "Shows" or "Demonstrates"
- Be concise but mention the key action/view
- Example: "Shows clicking into an uploaded presentation deck and what features are available"

### 3. **tags** (array of 3-6 strings)
- Include: feature names, UI components, action types, data types
- Use lowercase, hyphenated format
- Examples: ["presentation", "slides", "editing", "configuration"], ["engagements", "summary", "analytics"]

### 4. **ai_context** (string, 3-5 sentences) - THIS IS THE MOST IMPORTANT FIELD
- **Ground on the Narration**: If a narration transcript is provided, use it as the basis for what topic/feature is being discussed
- **Sentence 1**: What is being shown (the feature/view being accessed — derive this from the narration)
- **Sentence 2-3**: COMPREHENSIVE list of ALL specific sections/fields/features mentioned in the narration AND visible on screen (e.g., "Covers the summary for a given slide page, key points that should be made for that given slide, what is on that slide (visual), usage (when that slide should actually be used), and tags that can be defined")
- **Sentence 4**: What user actions are possible (e.g., "Mentions that these are all editable and can be updated to fit a users needs")
- **Sentence 5**: When to show this segment (optional but helpful)

- Be EXHAUSTIVE in listing features shown
- Use phrases like: "Covers...", "Shows off...", "Includes...", "Mentions that..."
- Always note if things are editable, configurable, or actionable

### 5. **content_type** (string, one of these exact values)
- "overview" - High-level introduction showing a page/view without deep interaction
- "feature-highlight" - Demonstrating a specific feature or UI element in detail
- "tutorial" - Step-by-step walkthrough of how to do something
- "configuration" - Settings, setup, or customization options

### 6. **overview_position** (integer or null)
- If this segment should be part of the product overview tour, set this to its position (1, 2, 3, etc.)
- If not part of overview tour, set to null

### 7. **visual_description** (string, 2-4 sentences)
- Describe what is VISUALLY shown on screen during this segment
- Focus on UI elements, layouts, data displayed, and visual changes
- Be specific: "Shows a dashboard with 3 cards displaying engagement metrics, a sidebar with navigation, and a table of recent conversations"
- Include any animations, transitions, or visual feedback shown

### 8. **speech_transcript** (string)
- If a "Narration" transcript is provided in the segment description above, USE IT VERBATIM as the speech_transcript — it comes from a dedicated speech-to-text system and is more accurate than audio analysis
- Only generate your own transcription if no Narration is provided for that segment
- If no speech at all, use empty string ""
- Be accurate - this is used for search, so capture key terms and phrases

### 9. **scene_text** (string)
- Extract any TEXT visible on screen: button labels, menu items, headings, form labels, error messages, etc.
- Separate items with commas or semicolons
- Example: "Dashboard; Engagements; 127 total; View Details; Export CSV; Filter by date"
- If no readable text, use empty string ""

## EXAMPLES OF EXCELLENT METADATA (use this style!)

Example 1:
{{
  "segment_id": "67779dc2-7e49-4251-b043-26d92b881276",
  "label": "Report Builder Configuration",
  "description": "Shows clicking into the report builder and the available configuration options for each report section",
  "tags": ["reports", "builder", "editing", "configuration", "analytics"],
  "ai_context": "Shows clicking into the report builder and what configuration options are available for each section. Covers the title, data source selection, visualization type, filters, grouping, and date range settings. Mentions that all fields are editable and can be customized to fit the user's needs.",
  "content_type": "feature-highlight",
  "overview_position": {example_overview},
  "visual_description": "Shows the report builder interface with a preview panel on the left and editable configuration fields on the right. The configuration panel displays sections for Title, Data Source, Visualization, Filters, and Date Range. Each field has an edit icon indicating it can be modified.",
  "speech_transcript": "Now let's look at the report builder. When you click into a report, you can configure each section. Here we have the title, data source, visualization type, filters, and date range. All of these are fully editable.",
  "scene_text": "Reports; Monthly Summary; Section 3 of 8; Title; Data Source; Visualization; Filters; Date Range; Edit; Save Changes"
}}

Example 2:
{{
  "segment_id": "753a3df0-fae6-4aae-bc41-6d5d17202968",
  "label": "Project Settings and Permissions",
  "description": "Shows the different settings and permission options available for a project",
  "tags": ["settings", "permissions", "configuration", "setup"],
  "ai_context": "This shows the different settings and permissions for a project. It covers the basic info (name, description), team member roles and access levels, notification preferences, integration settings, API access controls, and audit log configuration.",
  "content_type": "feature-highlight",
  "overview_position": {example_overview_2},
  "visual_description": "Displays the project settings page with a vertical navigation menu on the left showing all settings sections. The main panel shows the currently selected section with form fields and toggle switches. A save button is visible at the bottom.",
  "speech_transcript": "The project settings page is where you configure everything about your project. You've got basic info, team roles, notification preferences, integrations, API access, and audit logs.",
  "scene_text": "Project Settings; Basic Info; Team Roles; Notifications; Integrations; API Access; Audit Logs; Save"
}}

Example 3:
{{
  "segment_id": "290eb264-cc06-4480-9300-b5a6735b6401",
  "label": "Search and Filter Results",
  "description": "Shows how users can search and filter through results",
  "tags": ["search", "filtering", "results", "data"],
  "ai_context": "Shows off filtering and search capabilities over results. This includes filtering on status, category, and keyword search to find entries that match specific criteria.",
  "content_type": "feature-highlight",
  "overview_position": null,
  "visual_description": "Shows a list view with a search bar at the top and filter dropdowns for Status and Category. The table below displays records with columns for date, name, status, and details. Filter chips appear when filters are active.",
  "speech_transcript": "You can search and filter your results to find exactly what you're looking for. Use the search bar for keyword search, or filter by status and category to narrow down the results.",
  "scene_text": "Results; Search...; Filter by Status; Filter by Category; All; Active; Completed; Pending; Date; Name; Status; Details; 127 results"
}}

## CRITICAL INSTRUCTIONS

1. **ALWAYS include segment_id**: Copy the exact segment_id from the input for each metadata object
2. **Generate metadata for EVERY segment**: You must return one metadata object per segment provided
3. **Be EXHAUSTIVE in ai_context**: List EVERY feature, section, field, or option visible in the segment
4. **Always mention editability**: If fields can be modified, say so explicitly
5. **Use proper feature names**: Use the exact feature names shown on screen and mentioned in the narration, not generic terms
6. **Include workflow details**: "Clicking X opens Y which shows Z" patterns
{overview_instruction}
8. **USE PROVIDED TRANSCRIPTS**: When a segment includes a "Narration" field, copy it verbatim as speech_transcript — it is machine-transcribed and more accurate than audio analysis. Ground your label, description, and ai_context on this narration
9. **CAPTURE ALL SCREEN TEXT**: scene_text should include button labels, headings, menu items - also used for search
10. **Return ONLY valid JSON**: No markdown, no code blocks, no extra text

Output format - array of metadata objects:
[
  {{ "segment_id": "...", "label": "...", "description": "...", "tags": [...], "ai_context": "...", "content_type": "...", "overview_position": 1, "visual_description": "...", "speech_transcript": "...", "scene_text": "..." }},
  {{ "segment_id": "...", "label": "...", "description": "...", "tags": [...], "ai_context": "...", "content_type": "...", "overview_position": null, "visual_description": "...", "speech_transcript": "...", "scene_text": "..." }}
]
{overview_section}
"""
        return prompt

    def _split_segments_for_prompt(
        self,
        segments: List[Dict[str, Any]],
        *,
        max_segments: int,
        max_prompt_chars: int,
    ) -> List[List[Dict[str, Any]]]:
        """
        Split segments into batches based on max segments and approximate prompt size.
        """
        batches: List[List[Dict[str, Any]]] = []
        current: List[Dict[str, Any]] = []
        current_chars = 0
        prompt_overhead = 8000

        for seg in segments:
            transcript = seg.get("speech_transcript", "")
            est = 200 + len(transcript)
            if current and (len(current) >= max_segments or current_chars + est + prompt_overhead > max_prompt_chars):
                batches.append(current)
                current = []
                current_chars = 0

            current.append(seg)
            current_chars += est

        if current:
            batches.append(current)

        return batches

    async def _generate_overview_positions(
        self,
        metadata_list: List[Dict[str, Any]],
        segments: List[Dict[str, Any]],
    ) -> Dict[str, int]:
        """
        Generate overview positions using a compact prompt over metadata summaries.
        Returns dict mapping segment_id -> overview_position (1-indexed).
        """
        by_id = {m.get("segment_id"): m for m in metadata_list}
        summary_lines = []
        for i, seg in enumerate(segments):
            seg_id = seg.get("segment_id")
            meta = by_id.get(seg_id, {})
            label = meta.get("label", "")
            description = meta.get("description", "")
            content_type = meta.get("content_type", "")
            duration = seg.get("end_time", 0) - seg.get("start_time", 0)
            summary_lines.append(
                f"{i}. {seg_id} | {label} | {content_type} | {duration:.0f}s | {description}"
            )

        summary_text = "\n".join(summary_lines)

        prompt = f"""You are designing a concise product overview tour.
Given the list of segments with IDs, labels, content types, durations, and brief descriptions,
select an ordered subset that tells a coherent story: intro → core features → advanced features.
Be inclusive but skip redundant or transitional segments.

Return ONLY valid JSON as an array of objects with:
- segment_id (string)
- overview_position (integer, 1-indexed)

Segments:
{summary_text}
"""

        logger.info("[GEMINI_METADATA] Sending overview ordering request to Gemini...")
        try:
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=self.MODEL_NAME,
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json"
                )
            )
            parsed = json.loads(response.text)
            if not isinstance(parsed, list):
                raise ValueError("Overview response must be a JSON array")

            positions: Dict[str, int] = {}
            for item in parsed:
                seg_id = item.get("segment_id")
                pos = item.get("overview_position")
                if seg_id and isinstance(pos, int):
                    positions[seg_id] = pos

            logger.info(
                "[GEMINI_METADATA] Overview ordering returned %d positions",
                len(positions),
            )
            return positions
        except Exception as e:
            logger.error("[GEMINI_METADATA] Overview ordering failed: %s", e, exc_info=True)
            return {}
