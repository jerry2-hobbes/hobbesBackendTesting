"""
DOM Segment Service.

Handles slicing rrweb JSON recordings into segments and uploading to storage.
Used when videos are generated from DOM recordings to allow playback of
individual segments without loading the full recording.
"""

import copy
import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple, Union
from uuid import UUID

import httpx

logger = logging.getLogger(__name__)

# Storage path templates
DOM_SEGMENTS_PATH = "dom_segments/{organization_id}/{video_id}/{segment_id}.json"

# rrweb event types
RRWEB_EVENT_TYPE_META = 4
RRWEB_EVENT_TYPE_FULL_SNAPSHOT = 2
RRWEB_EVENT_TYPE_INCREMENTAL_SNAPSHOT = 3


class DomSegmentService:
    """
    Service for slicing rrweb JSON recordings into segments.

    When a video is generated from a DOM recording, this service can slice
    the original rrweb JSON into smaller segments that correspond to video
    segments. This allows the widget to load only the relevant portion of
    the recording instead of the entire file.
    """

    def __init__(self, supabase_client=None):
        """
        Initialize the DOM segment service.

        Args:
            supabase_client: Optional Supabase client for uploads.
                            If not provided, will be created from env vars.
        """
        self.supabase = supabase_client
        self._cached_recording: Optional[Dict[str, Any]] = None
        self._cached_recording_url: Optional[str] = None

    def _get_supabase_client(self):
        """Get or create Supabase client."""
        if self.supabase:
            return self.supabase

        from supabase import create_client

        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_KEY")

        if not url or not key:
            raise ValueError("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set")

        self.supabase = create_client(url, key)
        return self.supabase

    async def download_recording(self, url: str) -> Dict[str, Any]:
        """
        Download rrweb recording JSON from URL.

        Args:
            url: URL to the rrweb JSON file

        Returns:
            Dict containing the recording data with 'events' array
        """
        # Use cache if same URL
        if self._cached_recording_url == url and self._cached_recording:
            logger.debug("[DOM_SEG] Using cached recording for %s", url)
            return self._cached_recording

        logger.info("[DOM_SEG] Downloading recording from %s", url)

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()

        # Handle both raw events array and {events: [...]} format
        if isinstance(data, list):
            data = {"events": data}

        if "events" not in data or not data["events"]:
            raise ValueError("Recording has no events")

        logger.info("[DOM_SEG] Downloaded recording with %d events", len(data["events"]))

        # Cache for reuse (same recording, multiple segments)
        self._cached_recording = data
        self._cached_recording_url = url

        return data

    def slice_recording(
        self,
        events: List[Dict[str, Any]],
        start_time_seconds: float,
        end_time_seconds: float,
    ) -> Tuple[List[Dict[str, Any]], float]:
        """
        Slice rrweb events to extract a specific time range.

        Finds the most recent FullSnapshot (type 2) at or before start_time
        and includes events from that snapshot through end_time. A FullSnapshot
        contains the complete DOM tree so no prior events are needed.

        If a Meta event (type 4) immediately precedes the FullSnapshot, it is
        included as well since rrweb-player expects Meta before FullSnapshot.

        Args:
            events: Full list of rrweb events
            start_time_seconds: Start time in seconds from recording start
            end_time_seconds: End time in seconds from recording start

        Returns:
            Tuple of (sliced_events, start_offset_seconds):
            - sliced_events: Events from nearest snapshot to end_time (timestamps normalized to 0)
            - start_offset_seconds: Where playback should begin within the slice
        """
        if not events:
            return [], 0.0

        recording_start_time = events[0]["timestamp"]
        start_ms = recording_start_time + (start_time_seconds * 1000)
        end_ms = recording_start_time + (end_time_seconds * 1000)

        # Find the last FullSnapshot at or before start_time
        slice_start_idx = 0
        for i, event in enumerate(events):
            if event.get("type") == RRWEB_EVENT_TYPE_FULL_SNAPSHOT and event["timestamp"] <= start_ms:
                slice_start_idx = i

        # Include the Meta event (type 4) immediately before the FullSnapshot if present
        if slice_start_idx > 0 and events[slice_start_idx - 1].get("type") == RRWEB_EVENT_TYPE_META:
            slice_start_idx -= 1

        # Build sliced events from the snapshot to end_time
        sliced_events: List[Dict[str, Any]] = []
        for i in range(slice_start_idx, len(events)):
            event = events[i]
            if event["timestamp"] > end_ms:
                break
            sliced_events.append(copy.deepcopy(event))

        # Calculate start_offset: time from slice start to the segment's actual start
        slice_start_ms = events[slice_start_idx]["timestamp"] if sliced_events else recording_start_time
        start_offset_seconds = (start_ms - slice_start_ms) / 1000.0

        # Normalize timestamps to start at 0
        if sliced_events:
            earliest_time = sliced_events[0]["timestamp"]
            for event in sliced_events:
                event["timestamp"] = event["timestamp"] - earliest_time

        logger.info(
            "[DOM_SEG] Sliced %d events for range %.1f-%.1fs (from %d total). "
            "Starts from nearest FullSnapshot (idx %d, offset %.1fs).",
            len(sliced_events),
            start_time_seconds,
            end_time_seconds,
            len(events),
            slice_start_idx,
            start_offset_seconds,
        )

        return sliced_events, start_offset_seconds

    async def upload_segment_json(
        self,
        events: List[Dict[str, Any]],
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
        bucket_name: str = "hobbes-storage",
    ) -> Tuple[str, str]:
        """
        Upload sliced segment JSON to Supabase storage.

        Args:
            events: Sliced rrweb events
            organization_id: Organization ID for path
            video_id: Video ID for path
            segment_id: Segment ID for filename
            bucket_name: Supabase storage bucket

        Returns:
            Tuple of (storage_path, public_url)
        """
        supabase = self._get_supabase_client()

        # Create JSON content
        json_content = json.dumps(events, separators=(",", ":"))  # Compact JSON

        # Build storage path from template
        storage_path = DOM_SEGMENTS_PATH.format(
            organization_id=organization_id, video_id=video_id, segment_id=segment_id
        )

        logger.info("[DOM_SEG] Uploading segment JSON to %s", storage_path)

        # Upload to Supabase
        import asyncio
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: supabase.storage.from_(bucket_name).upload(
                path=storage_path,
                file=json_content.encode("utf-8"),
                file_options={"content-type": "application/json"},
            )
        )

        # Generate public URL
        supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
        public_url = f"{supabase_url}/storage/v1/object/public/{bucket_name}/{storage_path}"

        logger.info(
            "[DOM_SEG] Uploaded segment JSON (%d bytes) to %s",
            len(json_content),
            storage_path,
        )

        return storage_path, public_url

    async def create_segment_slice(
        self,
        dom_recording_url: str,
        start_time_seconds: float,
        end_time_seconds: float,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
    ) -> Dict[str, Any]:
        """
        Download recording, slice it, and upload the segment.

        This is the main entry point for creating a DOM segment slice.

        Args:
            dom_recording_url: URL to the full rrweb JSON
            start_time_seconds: Segment start time
            end_time_seconds: Segment end time
            organization_id: Organization ID
            video_id: Video ID
            segment_id: Segment ID

        Returns:
            Dict with 'storage_path', 'storage_url', and 'start_offset' keys
        """
        # Download full recording (cached if same URL)
        recording = await self.download_recording(dom_recording_url)
        events = recording.get("events", [])

        # Slice to segment time range (includes all events from 0 to end_time)
        sliced_events, start_offset = self.slice_recording(
            events=events,
            start_time_seconds=start_time_seconds,
            end_time_seconds=end_time_seconds,
        )

        if not sliced_events:
            logger.warning(
                "[DOM_SEG] No events found for segment %s (%.1f-%.1fs)",
                segment_id,
                start_time_seconds,
                end_time_seconds,
            )
            return {}

        # Upload sliced segment
        storage_path, public_url = await self.upload_segment_json(
            events=sliced_events,
            organization_id=organization_id,
            video_id=video_id,
            segment_id=segment_id,
        )

        return {
            "storage_path": storage_path,
            "storage_url": public_url,
            "start_offset": start_offset,  # Where playback should begin
        }

    def clear_cache(self):
        """Clear the cached recording."""
        self._cached_recording = None
        self._cached_recording_url = None
