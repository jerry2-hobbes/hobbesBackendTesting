from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from datetime import datetime

@dataclass
class ExtractedElement:
    """Represents a UI element extracted from the walkthrough"""
    selector: str
    xpath: str
    element_type: str  # 'button', 'input', 'link', 'form', 'nav'
    text: Optional[str] = None
    purpose: str = ""  # AI-generated description
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'selector': self.selector,
            'xpath': self.xpath,
            'elementType': self.element_type,
            'text': self.text,
            'purpose': self.purpose
        }

@dataclass
class UserFlow:
    """Represents a user action flow step"""
    step_number: int
    action: str
    element: ExtractedElement
    description: str  # AI-generated
    page_url: str
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'stepNumber': self.step_number,
            'action': self.action,
            'element': self.element.to_dict(),
            'description': self.description,
            'pageUrl': self.page_url
        }

@dataclass
class VideoFrame:
    """Represents a video frame with timestamp and data"""
    timestamp: float
    frame_data: bytes
    frame_number: int
    
@dataclass
class UIElement:
    """Represents a UI element detected in a frame"""
    bounds: Dict[str, float]  # x, y, width, height
    text: str
    element_type: str
    confidence: float
    frame_timestamp: float

@dataclass
class DOMEvent:
    """Represents a DOM event from RRWEB data"""
    timestamp: float
    event_type: str
    data: Dict[str, Any]
    
@dataclass
class Interaction:
    """Represents a user interaction extracted from DOM events"""
    timestamp: float
    action_type: str  # 'click', 'input', 'scroll', 'navigation'
    target_selector: str
    target_xpath: str
    value: Optional[str] = None
    page_url: str = ""
    
@dataclass
class TimelineEntry:
    """Represents a synchronized timeline entry"""
    timestamp: float
    event_type: str  # 'dom_event', 'video_frame', 'interaction'
    data: Dict[str, Any]
    
@dataclass
class ProcessingResults:
    """Complete processing results"""
    extracted_elements: List[ExtractedElement]
    user_flows: List[UserFlow]
    context_summary: str
    processed_at: datetime
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'extractedElements': [elem.to_dict() for elem in self.extracted_elements],
            'userFlows': [flow.to_dict() for flow in self.user_flows],
            'contextSummary': self.context_summary,
            'processedAt': self.processed_at.isoformat()
        }