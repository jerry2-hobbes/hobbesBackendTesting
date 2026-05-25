import json
from typing import List, Dict, Any, Optional
import logging
from datetime import datetime, timedelta

from .models import VideoFrame, DOMEvent, Interaction, TimelineEntry, UIElement

logger = logging.getLogger(__name__)

class TimelineSynchronizer:
    """Handles synchronization of video, DOM, and interaction data"""
    
    def __init__(self):
        self.base_timestamp = 0
        self.sync_offset = 0
    
    async def synchronize_data(
        self,
        timeline_data: Dict[str, Any],
        dom_events: List[DOMEvent],
        video_frames: List[VideoFrame],
        interactions: List[Interaction]
    ) -> List[TimelineEntry]:
        """
        Create a unified timeline from video, DOM, and interaction data
        
        Args:
            timeline_data: Timeline data from frontend
            dom_events: List of DOM events
            video_frames: List of video frames
            interactions: List of user interactions
            
        Returns:
            List of synchronized timeline entries
        """
        try:
            # Determine base timestamp and synchronization offset
            self._calculate_sync_offset(timeline_data, dom_events, video_frames)
            
            # Create timeline entries
            timeline_entries = []
            
            # Add video frame entries
            for frame in video_frames:
                timeline_entries.append(TimelineEntry(
                    timestamp=self._sync_timestamp(frame.timestamp),
                    event_type='video_frame',
                    data={
                        'frame_number': frame.frame_number,
                        'original_timestamp': frame.timestamp,
                        'type': 'video_frame'
                    }
                ))
            
            # Add DOM event entries
            for event in dom_events:
                timeline_entries.append(TimelineEntry(
                    timestamp=self._sync_timestamp(event.timestamp),
                    event_type='dom_event',
                    data={
                        'event_type': event.event_type,
                        'original_timestamp': event.timestamp,
                        'dom_data': event.data,
                        'type': 'dom_event'
                    }
                ))
            
            # Add interaction entries
            for interaction in interactions:
                timeline_entries.append(TimelineEntry(
                    timestamp=self._sync_timestamp(interaction.timestamp),
                    event_type='interaction',
                    data={
                        'action_type': interaction.action_type,
                        'target_selector': interaction.target_selector,
                        'target_xpath': interaction.target_xpath,
                        'value': interaction.value,
                        'page_url': interaction.page_url,
                        'original_timestamp': interaction.timestamp,
                        'type': 'interaction'
                    }
                ))
            
            # Sort by timestamp
            timeline_entries.sort(key=lambda x: x.timestamp)
            
            # Add key moments
            key_moments = self._identify_key_moments(timeline_entries)
            timeline_entries.extend(key_moments)
            
            # Sort again after adding key moments
            timeline_entries.sort(key=lambda x: x.timestamp)
            
            logger.info(f"Created synchronized timeline with {len(timeline_entries)} entries")
            return timeline_entries
            
        except Exception as e:
            logger.error(f"Error synchronizing timeline data: {e}")
            raise
    
    def _calculate_sync_offset(
        self,
        timeline_data: Dict[str, Any],
        dom_events: List[DOMEvent],
        video_frames: List[VideoFrame]
    ):
        """Calculate synchronization offset between different data sources"""
        try:
            # Get start timestamps from each source
            video_start = video_frames[0].timestamp if video_frames else 0
            dom_start = dom_events[0].timestamp if dom_events else 0
            
            # Use timeline data if available
            if timeline_data:
                # Handle different timeline data structures
                if isinstance(timeline_data, dict):
                    recording_start = timeline_data.get('startTime', 0)
                elif isinstance(timeline_data, list) and len(timeline_data) > 0:
                    # If timeline_data is a list, try to get startTime from first item
                    first_item = timeline_data[0]
                    if isinstance(first_item, dict):
                        recording_start = first_item.get('startTime', 0)
                    else:
                        recording_start = 0
                else:
                    recording_start = 0
                
                if recording_start:
                    self.base_timestamp = recording_start / 1000  # Convert to seconds
            
            # Calculate offset to align all sources
            self.sync_offset = min(video_start, dom_start) - self.base_timestamp
            
            logger.info(f"Calculated sync offset: {self.sync_offset}s")
            
        except Exception as e:
            logger.error(f"Error calculating sync offset: {e}")
            self.sync_offset = 0
    
    def _sync_timestamp(self, timestamp: float) -> float:
        """Apply synchronization offset to timestamp"""
        return timestamp - self.sync_offset
    
    def _identify_key_moments(self, timeline_entries: List[TimelineEntry]) -> List[TimelineEntry]:
        """Identify key moments in the timeline"""
        key_moments = []
        
        # Track page loads
        page_loads = self._find_page_loads(timeline_entries)
        key_moments.extend(page_loads)
        
        # Track form submissions
        form_submissions = self._find_form_submissions(timeline_entries)
        key_moments.extend(form_submissions)
        
        # Track navigation events
        navigation_events = self._find_navigation_events(timeline_entries)
        key_moments.extend(navigation_events)
        
        # Track major UI changes
        ui_changes = self._find_ui_changes(timeline_entries)
        key_moments.extend(ui_changes)
        
        return key_moments
    
    def _find_page_loads(self, timeline_entries: List[TimelineEntry]) -> List[TimelineEntry]:
        """Find page load events in timeline"""
        page_loads = []
        
        for entry in timeline_entries:
            if entry.event_type == 'dom_event':
                dom_data = entry.data.get('dom_data', {})
                if entry.data.get('event_type') == 'load':
                    page_loads.append(TimelineEntry(
                        timestamp=entry.timestamp,
                        event_type='key_moment',
                        data={
                            'moment_type': 'page_load',
                            'url': dom_data.get('href', ''),
                            'type': 'key_moment'
                        }
                    ))
        
        return page_loads
    
    def _find_form_submissions(self, timeline_entries: List[TimelineEntry]) -> List[TimelineEntry]:
        """Find form submission events in timeline"""
        form_submissions = []
        
        for entry in timeline_entries:
            if entry.event_type == 'interaction':
                if entry.data.get('action_type') == 'click':
                    # Check if this might be a form submission
                    selector = entry.data.get('target_selector', '')
                    if any(keyword in selector.lower() for keyword in ['submit', 'send', 'save']):
                        form_submissions.append(TimelineEntry(
                            timestamp=entry.timestamp,
                            event_type='key_moment',
                            data={
                                'moment_type': 'form_submission',
                                'selector': selector,
                                'page_url': entry.data.get('page_url', ''),
                                'type': 'key_moment'
                            }
                        ))
        
        return form_submissions
    
    def _find_navigation_events(self, timeline_entries: List[TimelineEntry]) -> List[TimelineEntry]:
        """Find navigation events in timeline"""
        navigation_events = []
        
        for entry in timeline_entries:
            if entry.event_type == 'interaction':
                if entry.data.get('action_type') == 'navigation':
                    navigation_events.append(TimelineEntry(
                        timestamp=entry.timestamp,
                        event_type='key_moment',
                        data={
                            'moment_type': 'navigation',
                            'from_url': entry.data.get('page_url', ''),
                            'to_url': entry.data.get('value', ''),
                            'type': 'key_moment'
                        }
                    ))
        
        return navigation_events
    
    def _find_ui_changes(self, timeline_entries: List[TimelineEntry]) -> List[TimelineEntry]:
        """Find major UI changes in timeline"""
        ui_changes = []
        
        for entry in timeline_entries:
            if entry.event_type == 'dom_event':
                dom_data = entry.data.get('dom_data', {})
                event_type = entry.data.get('event_type')
                
                if event_type == 'incrementalSnapshot':
                    data = dom_data.get('data', {})
                    source = data.get('source', -1)
                    
                    # Check for mutations that might indicate UI changes
                    if source == 0:  # Mutation
                        mutations = data.get('data', {})
                        if mutations.get('adds') or mutations.get('removes'):
                            ui_changes.append(TimelineEntry(
                                timestamp=entry.timestamp,
                                event_type='key_moment',
                                data={
                                    'moment_type': 'ui_change',
                                    'mutation_type': 'dom_mutation',
                                    'adds': len(mutations.get('adds', [])),
                                    'removes': len(mutations.get('removes', [])),
                                    'type': 'key_moment'
                                }
                            ))
        
        return ui_changes
    
    def map_dom_mutations_to_frames(
        self,
        timeline_entries: List[TimelineEntry],
        video_frames: List[VideoFrame]
    ) -> List[Dict[str, Any]]:
        """Map DOM mutations to corresponding video frames"""
        mapped_mutations = []
        
        for entry in timeline_entries:
            if entry.event_type == 'dom_event':
                # Find the closest video frame
                closest_frame = self._find_closest_frame(entry.timestamp, video_frames)
                
                if closest_frame:
                    mapped_mutations.append({
                        'timestamp': entry.timestamp,
                        'mutation_data': entry.data,
                        'frame_number': closest_frame.frame_number,
                        'frame_timestamp': closest_frame.timestamp,
                        'time_diff': abs(entry.timestamp - closest_frame.timestamp)
                    })
        
        return mapped_mutations
    
    def _find_closest_frame(self, timestamp: float, video_frames: List[VideoFrame]) -> Optional[VideoFrame]:
        """Find the video frame closest to a given timestamp"""
        if not video_frames:
            return None
        
        closest_frame = None
        min_diff = float('inf')
        
        for frame in video_frames:
            diff = abs(frame.timestamp - timestamp)
            if diff < min_diff:
                min_diff = diff
                closest_frame = frame
        
        return closest_frame
    
    def create_interaction_clusters(
        self,
        interactions: List[Interaction],
        cluster_threshold: float = 2.0
    ) -> List[List[Interaction]]:
        """
        Group interactions into clusters based on time proximity
        
        Args:
            interactions: List of interactions
            cluster_threshold: Maximum time gap between interactions in same cluster (seconds)
            
        Returns:
            List of interaction clusters
        """
        if not interactions:
            return []
        
        # Sort interactions by timestamp
        sorted_interactions = sorted(interactions, key=lambda x: x.timestamp)
        
        clusters = []
        current_cluster = [sorted_interactions[0]]
        
        for i in range(1, len(sorted_interactions)):
            current_interaction = sorted_interactions[i]
            last_interaction = current_cluster[-1]
            
            time_diff = current_interaction.timestamp - last_interaction.timestamp
            
            if time_diff <= cluster_threshold:
                current_cluster.append(current_interaction)
            else:
                clusters.append(current_cluster)
                current_cluster = [current_interaction]
        
        # Add the last cluster
        if current_cluster:
            clusters.append(current_cluster)
        
        return clusters
    
    def analyze_interaction_patterns(
        self,
        timeline_entries: List[TimelineEntry]
    ) -> Dict[str, Any]:
        """Analyze patterns in user interactions"""
        analysis = {
            'total_interactions': 0,
            'interaction_types': {},
            'page_time_distribution': {},
            'interaction_frequency': [],
            'common_patterns': []
        }
        
        interactions = [entry for entry in timeline_entries if entry.event_type == 'interaction']
        analysis['total_interactions'] = len(interactions)
        
        # Count interaction types
        for interaction in interactions:
            action_type = interaction.data.get('action_type', 'unknown')
            analysis['interaction_types'][action_type] = analysis['interaction_types'].get(action_type, 0) + 1
        
        # Analyze page time distribution
        page_times = {}
        current_page = None
        page_start_time = None
        
        for entry in timeline_entries:
            if entry.event_type == 'key_moment' and entry.data.get('moment_type') == 'page_load':
                if current_page and page_start_time:
                    time_on_page = entry.timestamp - page_start_time
                    page_times[current_page] = page_times.get(current_page, 0) + time_on_page
                
                current_page = entry.data.get('url', 'unknown')
                page_start_time = entry.timestamp
        
        analysis['page_time_distribution'] = page_times
        
        # Calculate interaction frequency over time
        if interactions:
            time_windows = self._calculate_interaction_frequency(interactions)
            analysis['interaction_frequency'] = time_windows
        
        # Identify common patterns
        patterns = self._identify_common_patterns(interactions)
        analysis['common_patterns'] = patterns
        
        return analysis
    
    def _calculate_interaction_frequency(
        self,
        interactions: List[TimelineEntry],
        window_size: float = 10.0
    ) -> List[Dict[str, Any]]:
        """Calculate interaction frequency in time windows"""
        if not interactions:
            return []
        
        min_time = min(interaction.timestamp for interaction in interactions)
        max_time = max(interaction.timestamp for interaction in interactions)
        
        windows = []
        current_time = min_time
        
        while current_time < max_time:
            window_end = current_time + window_size
            
            # Count interactions in this window
            window_interactions = [
                interaction for interaction in interactions
                if current_time <= interaction.timestamp < window_end
            ]
            
            windows.append({
                'start_time': current_time,
                'end_time': window_end,
                'interaction_count': len(window_interactions),
                'frequency': len(window_interactions) / window_size
            })
            
            current_time = window_end
        
        return windows
    
    def _identify_common_patterns(self, interactions: List[TimelineEntry]) -> List[Dict[str, Any]]:
        """Identify common interaction patterns"""
        patterns = []
        
        # Look for sequences of interactions
        if len(interactions) < 2:
            return patterns
        
        # Find click-input patterns
        click_input_patterns = self._find_click_input_patterns(interactions)
        patterns.extend(click_input_patterns)
        
        # Find navigation patterns
        navigation_patterns = self._find_navigation_patterns(interactions)
        patterns.extend(navigation_patterns)
        
        return patterns
    
    def _find_click_input_patterns(self, interactions: List[TimelineEntry]) -> List[Dict[str, Any]]:
        """Find patterns of clicks followed by inputs"""
        patterns = []
        
        for i in range(len(interactions) - 1):
            current = interactions[i]
            next_interaction = interactions[i + 1]
            
            if (current.data.get('action_type') == 'click' and
                next_interaction.data.get('action_type') == 'input' and
                next_interaction.timestamp - current.timestamp < 5.0):  # Within 5 seconds
                
                patterns.append({
                    'type': 'click_input',
                    'start_time': current.timestamp,
                    'end_time': next_interaction.timestamp,
                    'click_target': current.data.get('target_selector', ''),
                    'input_target': next_interaction.data.get('target_selector', ''),
                    'input_value': next_interaction.data.get('value', '')
                })
        
        return patterns
    
    def _find_navigation_patterns(self, interactions: List[TimelineEntry]) -> List[Dict[str, Any]]:
        """Find navigation patterns in interactions"""
        patterns = []
        
        navigation_interactions = [
            interaction for interaction in interactions
            if interaction.data.get('action_type') == 'navigation'
        ]
        
        for i in range(len(navigation_interactions) - 1):
            current = navigation_interactions[i]
            next_nav = navigation_interactions[i + 1]
            
            time_diff = next_nav.timestamp - current.timestamp
            
            patterns.append({
                'type': 'navigation_sequence',
                'start_time': current.timestamp,
                'end_time': next_nav.timestamp,
                'duration': time_diff,
                'from_url': current.data.get('page_url', ''),
                'to_url': next_nav.data.get('value', ''),
                'next_url': next_nav.data.get('value', '')
            })
        
        return patterns