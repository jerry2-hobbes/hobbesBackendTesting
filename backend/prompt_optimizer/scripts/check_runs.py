#!/usr/bin/env python
"""Check recent optimization runs in database."""
import os
import sys

# Add the backend directory to the path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from dotenv import load_dotenv
load_dotenv()

from supabase import create_client, Client

url = os.environ.get('SUPABASE_URL')
key = os.environ.get('SUPABASE_SERVICE_KEY')

if not url or not key:
    print("Error: SUPABASE_URL or SUPABASE_SERVICE_KEY not set")
    sys.exit(1)

supabase: Client = create_client(url, key)

result = supabase.table('prompt_optimization_runs').select('*').order('created_at', desc=True).limit(5).execute()

print("\n=== Recent Optimization Runs ===\n")
for row in result.data:
    run_id = row.get('id', 'N/A')
    status = row.get('status', 'N/A')
    prompt_name = row.get('prompt_name', 'N/A')
    if prompt_name and len(prompt_name) > 50:
        prompt_name = prompt_name[:47] + "..."
    created_at = row.get('created_at', 'N/A')[:19]
    version = row.get('new_prompt_version', 'N/A')
    new_prompt = row.get('new_prompt_text', None)
    has_prompt = 'YES' if new_prompt else 'NO'
    
    # Additional details - use actual db column names
    changes_proposed = row.get('changes_proposed', [])
    changes_applied = row.get('changes_applied', [])
    traces_fetched = row.get('trace_count', 0)  # actual column name
    traces_low_score = row.get('low_score_count', 0)  # actual column name
    feedback_summary = row.get('feedback_summary', None)
    
    print(f"Run: {run_id[:8]}... (full: {run_id})")
    print(f"     Status: {status:12} | Version: {version} | Has New Prompt: {has_prompt}")
    print(f"     Traces: {traces_fetched} fetched, {traces_low_score} with low scores")
    num_proposed = len(changes_proposed) if isinstance(changes_proposed, list) else 0
    num_applied = len(changes_applied) if isinstance(changes_applied, list) else 0
    print(f"     Changes: {num_proposed} proposed, {num_applied} applied")
    print(f"     Prompt: {prompt_name} | Created: {created_at}")
    if feedback_summary:
        print(f"     Feedback: {feedback_summary[:80]}...")
    print()
