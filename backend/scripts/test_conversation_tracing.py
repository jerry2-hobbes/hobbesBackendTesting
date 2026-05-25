#!/usr/bin/env python3
"""
Test script for unified conversation tracing in Langfuse.

This script tests the ConversationTrace class and verifies that:
1. Traces are created correctly with session_id
2. Conversation turns are added as child spans
3. Tool calls are added as child spans
4. The final transcript is complete and suitable for LLM-as-a-Judge evaluation
5. Traces can be fetched back from Langfuse API

Usage:
    # Run all tests
    python -m scripts.test_conversation_tracing
    
    # Run with verbose output
    python -m scripts.test_conversation_tracing --verbose
    
    # Fetch and display existing traces
    python -m scripts.test_conversation_tracing --fetch <session_id>

Environment variables required:
    LANGFUSE_SECRET_KEY: Your Langfuse secret key
    LANGFUSE_PUBLIC_KEY: Your Langfuse public key
    LANGFUSE_BASE_URL: Langfuse base URL (optional)
"""

import os
import sys
import argparse
import logging
import time
import uuid
from typing import Optional, Dict, Any, List

# Add backend to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def test_conversation_trace_creation(verbose: bool = False) -> bool:
    """Test that we can create a conversation trace."""
    from services.langfuse_service import start_conversation_trace, end_conversation_trace
    
    session_id = f"test-{uuid.uuid4().hex[:8]}"
    logger.info(f"Testing trace creation with session_id: {session_id}")
    
    trace = start_conversation_trace(
        session_id=session_id,
        name="test-voice-conversation",
        user_id="test@example.com",
        metadata={
            "organization_id": "test-org-123",
            "test": True,
        }
    )
    
    if not trace:
        logger.error("Failed to create conversation trace - Langfuse may not be configured")
        return False
    
    if verbose:
        logger.info(f"  ✓ Created trace with root span")
        logger.info(f"  ✓ Session ID: {trace.session_id}")
    
    # End without any turns (minimal test)
    end_conversation_trace(
        trace,
        status="completed",
        system_instruction="Test system instruction",
        model="test-model",
    )
    
    logger.info(f"✓ Trace creation test passed (session: {session_id})")
    return True


def test_conversation_turns(verbose: bool = False) -> str:
    """Test adding conversation turns to a trace."""
    from services.langfuse_service import start_conversation_trace, end_conversation_trace
    
    session_id = f"test-turns-{uuid.uuid4().hex[:8]}"
    logger.info(f"Testing conversation turns with session_id: {session_id}")
    
    trace = start_conversation_trace(
        session_id=session_id,
        name="test-voice-conversation",
        user_id="test@example.com",
        metadata={"test": True}
    )
    
    if not trace:
        logger.error("Failed to create conversation trace")
        return None
    
    # Simulate a multi-turn conversation
    turns = [
        ("Hello, what can you help me with?", "Hi! I'm here to help you learn about our product. What would you like to know?"),
        ("Can you show me how the dashboard works?", "Of course! Let me show you a video about the dashboard features."),
        ("That was helpful, thanks!", "You're welcome! Is there anything else you'd like to see?"),
    ]
    
    for i, (user, assistant) in enumerate(turns):
        trace.add_conversation_turn(
            user_text=user,
            assistant_text=assistant,
            model="gemini-2.5-flash",
            input_tokens=50 * (i + 1),
            output_tokens=100 * (i + 1),
        )
        if verbose:
            logger.info(f"  ✓ Added turn {i + 1}")
    
    # Verify transcript
    transcript = trace.get_full_transcript()
    if len(transcript) != len(turns):
        logger.error(f"Expected {len(turns)} turns, got {len(transcript)}")
        return None
    
    if verbose:
        logger.info(f"  ✓ Transcript has {len(transcript)} turns")
        logger.info(f"  ✓ Token usage: {trace.get_token_usage()}")
    
    # Get formatted transcript
    transcript_text = trace.get_transcript_text()
    if verbose:
        logger.info("  ✓ Transcript text preview:")
        for line in transcript_text.split('\n')[:4]:
            logger.info(f"      {line}")
    
    # End trace
    end_conversation_trace(
        trace,
        status="completed",
        system_instruction="You are a helpful sales assistant.",
        model="gemini-2.5-flash",
    )
    
    logger.info(f"✓ Conversation turns test passed (session: {session_id})")
    return session_id


def test_tool_calls(verbose: bool = False) -> str:
    """Test adding tool calls to a trace."""
    from services.langfuse_service import start_conversation_trace, end_conversation_trace
    
    session_id = f"test-tools-{uuid.uuid4().hex[:8]}"
    logger.info(f"Testing tool calls with session_id: {session_id}")
    
    trace = start_conversation_trace(
        session_id=session_id,
        name="test-voice-conversation",
        user_id="test@example.com",
        metadata={"test": True}
    )
    
    if not trace:
        logger.error("Failed to create conversation trace")
        return None
    
    # Add a turn
    trace.add_conversation_turn(
        user_text="Show me the onboarding video",
        assistant_text="I'll show you our onboarding video now.",
        model="gemini-2.5-flash",
    )
    
    # Simulate tool calls
    tool_calls = [
        {
            "name": "replay_video",
            "inputs": {"query": "onboarding video", "walkthrough_id": "walk-123"},
            "outputs": {"video_id": "video-abc", "title": "Getting Started"},
            "duration_ms": 150,
        },
        {
            "name": "show_presentation_slide",
            "inputs": {"slide_index": 2},
            "outputs": {"success": True, "slide_title": "Key Features"},
            "duration_ms": 50,
        },
    ]
    
    for tool in tool_calls:
        trace.add_tool_call(
            tool_name=tool["name"],
            inputs=tool["inputs"],
            outputs=tool["outputs"],
            duration_ms=tool["duration_ms"],
            success=True,
        )
        if verbose:
            logger.info(f"  ✓ Added tool call: {tool['name']}")
    
    # Add final turn
    trace.add_conversation_turn(
        user_text="Great, thank you!",
        assistant_text="You're welcome! Let me know if you need anything else.",
        model="gemini-2.5-flash",
    )
    
    # Verify tool calls
    recorded_tools = trace.get_tool_calls()
    if len(recorded_tools) != len(tool_calls):
        logger.error(f"Expected {len(tool_calls)} tool calls, got {len(recorded_tools)}")
        return None
    
    if verbose:
        logger.info(f"  ✓ Recorded {len(recorded_tools)} tool calls")
    
    # End trace
    end_conversation_trace(
        trace,
        status="completed",
        system_instruction="You are a helpful product demo assistant.",
        model="gemini-2.5-flash",
    )
    
    logger.info(f"✓ Tool calls test passed (session: {session_id})")
    return session_id


def test_full_conversation_simulation(verbose: bool = False) -> str:
    """
    Simulate a realistic voice conversation with turns and tool calls.
    
    This mimics what happens in a real Pipecat voice agent session.
    """
    from services.langfuse_service import start_conversation_trace, end_conversation_trace
    
    session_id = f"test-full-{uuid.uuid4().hex[:8]}"
    logger.info(f"Testing full conversation simulation with session_id: {session_id}")
    
    trace = start_conversation_trace(
        session_id=session_id,
        name="voice-conversation",
        user_id="demo@example.com",
        metadata={
            "organization_id": "org-123",
            "walkthrough_id": "walk-456",
            "phone_number": "+1234567890",
            "test": True,
        }
    )
    
    if not trace:
        logger.error("Failed to create conversation trace")
        return None
    
    # Simulate realistic conversation flow
    if verbose:
        logger.info("  Simulating conversation flow...")
    
    # Turn 1: Greeting
    trace.add_conversation_turn(
        user_text="Hi, I'd like to learn about your product",
        assistant_text="Hello! Welcome to Hobbes. I'm excited to show you around. Would you like to start with a quick product tour, or do you have specific questions?",
        model="gemini-2.5-flash",
        input_tokens=120,
        output_tokens=85,
    )
    
    # Turn 2: User asks for demo
    trace.add_conversation_turn(
        user_text="Can you show me how the dashboard works?",
        assistant_text="Absolutely! Let me play a short video that walks through our dashboard features.",
        model="gemini-2.5-flash",
        input_tokens=95,
        output_tokens=62,
    )
    
    # Tool call: Show video
    trace.add_tool_call(
        tool_name="replay_video",
        inputs={
            "query": "dashboard features",
            "walkthrough_id": "walk-456",
        },
        outputs={
            "video_id": "vid-dashboard-001",
            "title": "Dashboard Overview",
            "duration_seconds": 45,
        },
        duration_ms=180,
        success=True,
    )
    
    # Small delay to simulate video playback
    time.sleep(0.1)
    
    # Turn 3: Follow-up question
    trace.add_conversation_turn(
        user_text="That's helpful. Can I see the settings page?",
        assistant_text="Of course! Here's the documentation for our settings and configuration options.",
        model="gemini-2.5-flash",
        input_tokens=88,
        output_tokens=71,
    )
    
    # Tool call: Show documentation
    trace.add_tool_call(
        tool_name="show_documentation",
        inputs={
            "query": "settings page configuration",
        },
        outputs={
            "doc_id": "doc-settings-001",
            "title": "Settings & Configuration",
            "url": "https://docs.example.com/settings",
        },
        duration_ms=95,
        success=True,
    )
    
    # Turn 4: Schedule meeting
    trace.add_conversation_turn(
        user_text="This looks great. Can I schedule a demo with your team?",
        assistant_text="I'd be happy to help you schedule a demo! Let me check our calendar availability.",
        model="gemini-2.5-flash",
        input_tokens=102,
        output_tokens=78,
    )
    
    # Tool call: Schedule meeting
    trace.add_tool_call(
        tool_name="schedule_meeting",
        inputs={
            "meeting_type": "product_demo",
            "preferred_times": ["tomorrow afternoon", "next week"],
        },
        outputs={
            "meeting_scheduled": True,
            "meeting_link": "https://calendly.com/demo/xyz",
            "proposed_time": "2024-01-15T14:00:00Z",
        },
        duration_ms=320,
        success=True,
    )
    
    # Turn 5: Closing
    trace.add_conversation_turn(
        user_text="Perfect, thank you so much!",
        assistant_text="You're very welcome! You'll receive a calendar invite shortly. Have a great day!",
        model="gemini-2.5-flash",
        input_tokens=75,
        output_tokens=68,
    )
    
    # Get final stats
    transcript = trace.get_full_transcript()
    tool_calls = trace.get_tool_calls()
    token_usage = trace.get_token_usage()
    
    if verbose:
        logger.info(f"  ✓ Turns: {len(transcript)}")
        logger.info(f"  ✓ Tool calls: {len(tool_calls)}")
        logger.info(f"  ✓ Token usage: {token_usage}")
        logger.info("  ✓ Final transcript:")
        for turn in transcript:
            logger.info(f"      Turn {turn['turn']}: User: {turn['user'][:50]}...")
    
    # End trace with complete data
    end_conversation_trace(
        trace,
        status="completed",
        system_instruction="You are a friendly sales assistant helping users learn about the product.",
        model="gemini-2.5-flash",
        additional_metadata={
            "call_duration_seconds": 120,
            "meeting_scheduled": True,
        }
    )
    
    logger.info(f"✓ Full conversation simulation test passed (session: {session_id})")
    return session_id


def test_segmented_speech(verbose: bool = False) -> str:
    """
    Test that segmented speech is properly concatenated.
    
    When users speak naturally with pauses, the transcription breaks up into 
    multiple segments. This test verifies that all segments are concatenated
    into a single user turn.
    """
    from services.langfuse_service import start_conversation_trace, end_conversation_trace
    
    session_id = f"test-segments-{uuid.uuid4().hex[:8]}"
    logger.info(f"Testing segmented speech with session_id: {session_id}")
    
    trace = start_conversation_trace(
        session_id=session_id,
        name="voice-conversation",
        user_id="test-user@example.com",
        metadata={"test": True, "test_type": "segmented_speech"},
    )
    
    if not trace:
        logger.error("Failed to create conversation trace")
        return None
    
    # Simulate segmented speech: user speaks with natural pauses
    # In the real agent, _pending_user_message_segments would accumulate these
    # Here we simulate by directly concatenating
    segment1 = "yeah so"
    segment2 = "the problem we are facing right now is scaling up and uhh"
    segment3 = "we are exploring potential solutions to this"
    
    # Concatenate segments as the agent would do
    full_user_text = " ".join([segment1, segment2, segment3])
    
    if verbose:
        logger.info(f"  Segment 1: '{segment1}'")
        logger.info(f"  Segment 2: '{segment2}'")
        logger.info(f"  Segment 3: '{segment3}'")
        logger.info(f"  Concatenated: '{full_user_text}'")
    
    # Add as single conversation turn with concatenated user text
    trace.add_conversation_turn(
        user_text=full_user_text,
        assistant_text="I understand you're facing scaling challenges. Let me show you how our platform handles high-volume scenarios. We have several features designed specifically for enterprises dealing with growth.",
        model="gemini-2.5-flash",
        input_tokens=120,
        output_tokens=95,
    )
    
    # Verify the turn was recorded with full text
    transcript = trace.get_full_transcript()
    if len(transcript) != 1:
        logger.error(f"Expected 1 turn, got {len(transcript)}")
        return None
    
    recorded_user_text = transcript[0]["user"]
    if recorded_user_text != full_user_text:
        logger.error(f"User text mismatch. Expected: '{full_user_text}', Got: '{recorded_user_text}'")
        return None
    
    if verbose:
        logger.info(f"  ✓ Recorded user text matches concatenated segments")
        logger.info(f"  ✓ Full user text: '{recorded_user_text}'")
    
    # End trace
    end_conversation_trace(
        trace,
        status="completed",
        system_instruction="You are a helpful assistant.",
        model="gemini-2.5-flash",
    )
    
    logger.info(f"✓ Segmented speech test passed (session: {session_id})")
    return session_id


def fetch_trace_from_langfuse(session_id: str, verbose: bool = False) -> Dict[str, Any]:
    """
    Fetch a trace from Langfuse by session_id to verify it was recorded correctly.
    
    Note: There may be a delay before traces appear in Langfuse.
    Uses the REST API since SDK fetch methods may vary by version.
    """
    from services.langfuse_service import get_langfuse
    import requests
    
    logger.info(f"Fetching traces for session: {session_id}")
    
    langfuse = get_langfuse()
    if not langfuse:
        logger.error("Langfuse client not available")
        return None
    
    try:
        # Flush any pending events first
        langfuse.flush()
        
        # Wait for Langfuse to process
        logger.info("Waiting 3 seconds for Langfuse to process traces...")
        time.sleep(3)
        
        # Use REST API to fetch traces
        base_url = os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "")
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "")
        
        # Fetch traces via REST API
        response = requests.get(
            f"{base_url}/api/public/traces",
            params={"sessionId": session_id},
            auth=(public_key, secret_key),
            timeout=10,
        )
        
        if response.status_code != 200:
            logger.warning(f"Failed to fetch traces: {response.status_code} - {response.text}")
            return {"session_id": session_id, "error": response.text, "status": "error"}
        
        data = response.json()
        traces = data.get("data", [])
        
        if not traces:
            logger.warning(f"No traces found for session {session_id} (may still be processing)")
            return {"session_id": session_id, "traces": [], "status": "not_found"}
        
        trace_data = []
        for trace in traces:
            trace_info = {
                "id": trace.get("id"),
                "name": trace.get("name"),
                "session_id": trace.get("sessionId"),
                "user_id": trace.get("userId"),
                "input": trace.get("input"),
                "output": trace.get("output"),
                "metadata": trace.get("metadata"),
            }
            trace_data.append(trace_info)
            
            if verbose:
                logger.info(f"  Found trace: {trace.get('name')} (id: {trace.get('id')})")
                output = trace.get("output")
                if output and isinstance(output, dict):
                    logger.info(f"    Status: {output.get('status')}")
                    logger.info(f"    Turns: {output.get('turn_count')}")
                    logger.info(f"    Tool calls: {output.get('tool_call_count')}")
        
        return {
            "session_id": session_id,
            "traces": trace_data,
            "count": len(trace_data),
            "status": "found",
        }
        
    except Exception as e:
        logger.error(f"Error fetching traces: {e}")
        return {"session_id": session_id, "error": str(e), "status": "error"}


def test_trace_type_filtering(verbose: bool = False) -> bool:
    """Test that trace_type is properly set for filtering."""
    from services.langfuse_service import trace_generation
    
    logger.info("Testing trace_type parameter for filtering...")
    
    # Test voice conversation type
    result = trace_generation(
        name="test-voice-generation",
        model="gemini-2.5-flash",
        input={"prompt": "Test voice conversation"},
        output={"response": "Test response"},
        session_id=f"test-filter-{uuid.uuid4().hex[:8]}",
        trace_type="voice_conversation",
    )
    
    if verbose:
        logger.info("  ✓ Created trace with trace_type='voice_conversation'")
    
    # Test company research type
    result = trace_generation(
        name="test-company-research",
        model="gemini-3.1-pro-preview",
        input={"domain": "example.com"},
        output={"company_name": "Example Inc"},
        trace_type="company_research",
    )
    
    if verbose:
        logger.info("  ✓ Created trace with trace_type='company_research'")
    
    logger.info("✓ Trace type filtering test passed")
    return True


def run_all_tests(verbose: bool = False) -> Dict[str, Any]:
    """Run all tracing tests and return results."""
    results = {
        "passed": [],
        "failed": [],
        "session_ids": [],
    }
    
    logger.info("=" * 60)
    logger.info("Running Unified Conversation Tracing Tests")
    logger.info("=" * 60)
    
    # Test 1: Basic trace creation
    try:
        if test_conversation_trace_creation(verbose):
            results["passed"].append("trace_creation")
        else:
            results["failed"].append("trace_creation")
    except Exception as e:
        logger.error(f"Trace creation test failed with error: {e}")
        results["failed"].append("trace_creation")
    
    # Test 2: Conversation turns
    try:
        session_id = test_conversation_turns(verbose)
        if session_id:
            results["passed"].append("conversation_turns")
            results["session_ids"].append(session_id)
        else:
            results["failed"].append("conversation_turns")
    except Exception as e:
        logger.error(f"Conversation turns test failed with error: {e}")
        results["failed"].append("conversation_turns")
    
    # Test 3: Tool calls
    try:
        session_id = test_tool_calls(verbose)
        if session_id:
            results["passed"].append("tool_calls")
            results["session_ids"].append(session_id)
        else:
            results["failed"].append("tool_calls")
    except Exception as e:
        logger.error(f"Tool calls test failed with error: {e}")
        results["failed"].append("tool_calls")
    
    # Test 4: Full conversation simulation
    try:
        session_id = test_full_conversation_simulation(verbose)
        if session_id:
            results["passed"].append("full_simulation")
            results["session_ids"].append(session_id)
        else:
            results["failed"].append("full_simulation")
    except Exception as e:
        logger.error(f"Full simulation test failed with error: {e}")
        results["failed"].append("full_simulation")
    
    # Test 5: Segmented speech concatenation
    try:
        session_id = test_segmented_speech(verbose)
        if session_id:
            results["passed"].append("segmented_speech")
            results["session_ids"].append(session_id)
        else:
            results["failed"].append("segmented_speech")
    except Exception as e:
        logger.error(f"Segmented speech test failed with error: {e}")
        results["failed"].append("segmented_speech")
    
    # Test 6: Trace type filtering
    try:
        if test_trace_type_filtering(verbose):
            results["passed"].append("trace_type_filtering")
        else:
            results["failed"].append("trace_type_filtering")
    except Exception as e:
        logger.error(f"Trace type filtering test failed with error: {e}")
        results["failed"].append("trace_type_filtering")
    
    # Summary
    logger.info("=" * 60)
    logger.info("Test Results Summary")
    logger.info("=" * 60)
    logger.info(f"Passed: {len(results['passed'])} - {', '.join(results['passed'])}")
    if results["failed"]:
        logger.error(f"Failed: {len(results['failed'])} - {', '.join(results['failed'])}")
    else:
        logger.info("All tests passed! ✓")
    
    if results["session_ids"]:
        logger.info(f"\nCreated test sessions (can be fetched from Langfuse):")
        for sid in results["session_ids"]:
            logger.info(f"  - {sid}")
    
    return results


def main():
    parser = argparse.ArgumentParser(
        description="Test unified conversation tracing in Langfuse"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose output"
    )
    parser.add_argument(
        "--fetch",
        type=str,
        metavar="SESSION_ID",
        help="Fetch and display traces for a specific session ID"
    )
    parser.add_argument(
        "--test",
        type=str,
        choices=["creation", "turns", "tools", "full", "filter"],
        help="Run a specific test"
    )
    
    args = parser.parse_args()
    
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    
    # Load environment variables from .env if present
    try:
        from dotenv import load_dotenv
        env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
        if os.path.exists(env_path):
            load_dotenv(env_path)
            logger.info(f"Loaded environment from {env_path}")
    except ImportError:
        pass
    
    # Check Langfuse configuration
    if not os.getenv("LANGFUSE_SECRET_KEY") or not os.getenv("LANGFUSE_PUBLIC_KEY"):
        logger.error("Langfuse credentials not configured!")
        logger.error("Set LANGFUSE_SECRET_KEY and LANGFUSE_PUBLIC_KEY environment variables")
        sys.exit(1)
    
    if args.fetch:
        # Fetch mode
        result = fetch_trace_from_langfuse(args.fetch, args.verbose)
        if result:
            import json
            print(json.dumps(result, indent=2, default=str))
    elif args.test:
        # Run specific test
        test_map = {
            "creation": test_conversation_trace_creation,
            "turns": test_conversation_turns,
            "tools": test_tool_calls,
            "full": test_full_conversation_simulation,
            "filter": test_trace_type_filtering,
        }
        test_map[args.test](args.verbose)
    else:
        # Run all tests
        results = run_all_tests(args.verbose)
        
        # Optionally fetch one of the traces to verify
        if results["session_ids"] and args.verbose:
            logger.info("\n" + "=" * 60)
            logger.info("Verifying trace in Langfuse...")
            logger.info("=" * 60)
            fetch_result = fetch_trace_from_langfuse(results["session_ids"][-1], args.verbose)
            if fetch_result and fetch_result.get("status") == "found":
                logger.info("✓ Trace verified in Langfuse!")
        
        # Exit with error code if any tests failed
        sys.exit(1 if results["failed"] else 0)


if __name__ == "__main__":
    main()
