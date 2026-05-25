"""
Prompt Optimization Framework.

A three-agent pipeline for automatically improving sales agent prompts
based on low-scoring evaluation traces from Langfuse.

Pipeline:
1. Trace Fetcher - Fetches traces with low scores from Langfuse
2. Feedback Agent - Analyzes failure patterns and identifies responsible sections
3. Correction Agent - Produces structured add/remove/modify directives
4. Rewriter Agent - Applies surgical changes to the prompt
5. Uploader - Stages the new prompt in Langfuse for review
"""

__version__ = "0.1.0"
