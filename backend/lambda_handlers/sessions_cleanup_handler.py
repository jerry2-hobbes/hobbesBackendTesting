"""
AWS Lambda handler for weekly cleanup of inactive user sessions.

This Lambda function runs weekly and performs the following cleanup operations:
- Marks expired sessions as inactive
- Revokes sessions that have been inactive for 30+ days  
- Deletes old sessions completely (90+ days)
- Cleans up old login attempts (90+ days)
- Cleans up old lockout records (180+ days)
- Reports cleanup statistics

Environment Variables:
- SUPABASE_URL: Supabase project URL
- SUPABASE_ANON_KEY: Supabase anonymous key
- SUPABASE_SERVICE_ROLE_KEY_PARAM: SSM parameter name for service role key

Scheduled to run: Weekly (recommended: Sundays at 2 AM UTC)
"""

import json
import asyncio
from datetime import datetime, timezone
from typing import Dict, Any
from supabase_utils import supabase_client

def lambda_handler(event: Dict[str, Any], context) -> Dict[str, Any]:  # pylint: disable=unused-argument
    """
    AWS Lambda entry point for sessions cleanup.
    
    Args:
        event: Lambda event (from EventBridge scheduled event)
        context: Lambda runtime context
        
    Returns:
        Dictionary with cleanup results and statistics
    """
    
    print("Starting weekly sessions cleanup...")
    print(f"Event: {json.dumps(event, default=str)}")
    
    # Run the async cleanup function
    result = asyncio.run(perform_cleanup())
    
    print("Weekly sessions cleanup completed")
    return result

async def perform_cleanup() -> Dict[str, Any]:
    """
    Perform the actual cleanup operations.
    
    Returns:
        Dictionary with cleanup results and statistics
    """
    
    cleanup_results = {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'cleanup_operations': {},
        'statistics': {},
        'success': True,
        'errors': []
    }
    
    try:
        # Get initial statistics
        print("Getting initial session statistics...")
        initial_stats = await supabase_client.get_session_statistics()
        cleanup_results['statistics']['before_cleanup'] = initial_stats
        
        # 1. Mark expired sessions as inactive
        print("Cleaning up expired sessions...")
        try:
            expired_count = await supabase_client.cleanup_expired_sessions()
            cleanup_results['cleanup_operations']['expired_sessions_marked_inactive'] = expired_count
        except Exception as e:
            error_msg = f"Error cleaning expired sessions: {str(e)}"
            print(error_msg)
            cleanup_results['errors'].append(error_msg)
        
        # 2. Revoke sessions inactive for 30+ days
        print("Cleaning up inactive sessions (30+ days)...")
        try:
            inactive_count = await supabase_client.cleanup_inactive_sessions(inactive_days=30)
            cleanup_results['cleanup_operations']['inactive_sessions_revoked'] = inactive_count
        except Exception as e:
            error_msg = f"Error cleaning inactive sessions: {str(e)}"
            print(error_msg)
            cleanup_results['errors'].append(error_msg)
        
        # 3. Delete old sessions completely (90+ days)
        print("Deleting old sessions (90+ days)...")
        try:
            old_sessions_count = await supabase_client.delete_old_sessions(days_old=90)
            cleanup_results['cleanup_operations']['old_sessions_deleted'] = old_sessions_count
        except Exception as e:
            error_msg = f"Error deleting old sessions: {str(e)}"
            print(error_msg)
            cleanup_results['errors'].append(error_msg)
        
        # 4. Clean up old login attempts (90+ days)
        print("Cleaning up old login attempts (90+ days)...")
        try:
            login_attempts_count = await supabase_client.cleanup_old_login_attempts(days_old=90)
            cleanup_results['cleanup_operations']['old_login_attempts_deleted'] = login_attempts_count
        except Exception as e:
            error_msg = f"Error cleaning old login attempts: {str(e)}"
            print(error_msg)
            cleanup_results['errors'].append(error_msg)
        
        # 5. Clean up old lockout records (180+ days)
        print("Cleaning up old lockout records (180+ days)...")
        try:
            lockouts_count = await supabase_client.cleanup_old_lockouts(days_old=180)
            cleanup_results['cleanup_operations']['old_lockouts_deleted'] = lockouts_count
        except Exception as e:
            error_msg = f"Error cleaning old lockouts: {str(e)}"
            print(error_msg)
            cleanup_results['errors'].append(error_msg)
        
        # Get final statistics
        print("Getting final session statistics...")
        final_stats = await supabase_client.get_session_statistics()
        cleanup_results['statistics']['after_cleanup'] = final_stats
        
        # Calculate summary
        total_cleaned = sum([
            cleanup_results['cleanup_operations'].get('expired_sessions_marked_inactive', 0),
            cleanup_results['cleanup_operations'].get('inactive_sessions_revoked', 0),
            cleanup_results['cleanup_operations'].get('old_sessions_deleted', 0),
        ])
        
        cleanup_results['summary'] = {
            'total_sessions_processed': total_cleaned,
            'sessions_before': initial_stats.get('total_sessions', 0),
            'sessions_after': final_stats.get('total_sessions', 0),
            'active_sessions_before': initial_stats.get('active_sessions', 0),
            'active_sessions_after': final_stats.get('active_sessions', 0),
        }
        
        print(f"Cleanup summary: {cleanup_results['summary']}")
        
        # Set success based on whether there were any critical errors
        cleanup_results['success'] = len(cleanup_results['errors']) == 0
        
    except Exception as e:
        error_msg = f"Critical error during cleanup: {str(e)}"
        print(error_msg)
        cleanup_results['success'] = False
        cleanup_results['errors'].append(error_msg)
    
    finally:
        # Always close the Supabase client session (if needed)
        try:
            # Note: supabase_client uses aiohttp sessions that auto-close
            pass
        except Exception as e:
            print(f"Error closing Supabase client: {str(e)}")
    
    return cleanup_results

def validate_environment():
    """
    Validate that all required environment variables are set.
    Called during Lambda cold start.
    """
    import os
    
    required_vars = ['SUPABASE_URL', 'SUPABASE_ANON_KEY']
    missing_vars = []
    
    for var in required_vars:
        if not os.getenv(var):
            missing_vars.append(var)
    
    # Check for service role key parameter
    if not os.getenv('SUPABASE_SERVICE_ROLE_KEY_PARAM'):
        print("Warning: SUPABASE_SERVICE_ROLE_KEY_PARAM not set, using default SSM parameter")
    
    if missing_vars:
        raise ValueError(f"Missing required environment variables: {missing_vars}")
    
    print("Environment validation passed")

# Validate environment on import (during cold start)
try:
    validate_environment()
except Exception as e:
    print(f"Environment validation failed: {str(e)}")
    # Don't raise here to allow Lambda to start, but it will fail on execution

# For local testing
if __name__ == "__main__":
    import os
    
    # Set test environment variables if running locally
    if not os.getenv('SUPABASE_URL'):
        print("Warning: SUPABASE_URL not set. Set environment variables for local testing.")
    
    # Create a test event
    test_event = {
        'source': 'aws.events',
        'detail-type': 'Scheduled Event',
        'detail': {},
        'time': datetime.now(timezone.utc).isoformat()
    }
    
    # Create a mock context
    class MockContext:
        def __init__(self):
            self.function_name = 'sessions-cleanup-handler'
            self.function_version = '$LATEST'
            self.invoked_function_arn = 'arn:aws:lambda:us-west-2:123456789012:function:sessions-cleanup-handler'
            self.memory_limit_in_mb = '512'
            self.remaining_time_in_millis = lambda: 300000  # 5 minutes
            self.log_group_name = '/aws/lambda/sessions-cleanup-handler'
            self.log_stream_name = '2024/01/01/[$LATEST]123456789'
            self.aws_request_id = 'test-request-id'
    
    # Run the handler
    result = lambda_handler(test_event, MockContext())
    print("Test result:")
    print(json.dumps(result, indent=2, default=str))