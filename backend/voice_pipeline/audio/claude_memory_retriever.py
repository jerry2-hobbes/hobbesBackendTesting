"""
Claude-powered retrieval that consults Supabase platform memory files.

This helper asks Claude to propose relevant memory file paths for a query,
reads those files via SupabaseMemoryTool, and then asks Claude to compress
the content into a short context block suitable for prompt injection.
"""

from __future__ import annotations

import json
import logging
import os
from typing import List, Optional, Tuple

from anthropic import AsyncAnthropic
from anthropic.types.beta import BetaMessage, BetaMessageParam, BetaTextBlock, BetaToolUseBlock

from voice_pipeline.memory import SupabaseMemoryTool

logger = logging.getLogger(__name__)


class ClaudeMemoryRetriever:
    """Lightweight two-hop retriever using Claude and Supabase memories."""

    def __init__(self) -> None:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is required for Claude memory retrieval")
        self._client = AsyncAnthropic(api_key=api_key)

    async def fetch_relevant_context(
        self,
        *,
        organization_id: str,
        query: str,
        max_files: int = 3,
        max_chars_per_file: int = 4000,
        model: Optional[str] = None,
    ) -> Optional[str]:
        """
        Use Claude to pick memory file paths, fetch them, then summarize as context.
        Returns a compact string suitable for injection into a system prompt.
        """
        # Resolve model (env override supported)
        model = model or os.getenv("CLAUDE_MEMORY_RETRIEVER_MODEL", "claude-haiku-4-5")

        logger.info("ClaudeMemoryRetriever: planning paths for query (max_files=%d) using model=%s", max_files, model)
        try:
            planner_paths = await self._plan_paths(
                query=query, model=model, max_files=max_files
            )
        except Exception as exc:
            logger.warning("Claude path planning failed: %s", exc)
            return None

        if not planner_paths:
            logger.info("ClaudeMemoryRetriever: no file paths proposed for query")
            return None
        logger.info("ClaudeMemoryRetriever: proposed %d paths: %s", len(planner_paths), planner_paths)

        # Read files from Supabase using the org-scoped memory prefix
        tool = SupabaseMemoryTool(base_prefix=f"platform_memories/{organization_id}")
        fetched: List[Tuple[str, str]] = []
        for path in planner_paths[:max_files]:
            try:
                content = tool.view({"path": path})
            except Exception as exc:
                logger.debug("Failed reading memory file %s: %s", path, exc)
                continue
            if not content or content.startswith("Path not found"):
                continue
            # Truncate per-file to keep total context compact
            if len(content) > max_chars_per_file:
                content = content[: max_chars_per_file] + "\n…"
            fetched.append((path, content))

        if not fetched:
            logger.info("ClaudeMemoryRetriever: no readable content fetched from proposed paths")
            return None
        logger.info("ClaudeMemoryRetriever: fetched %d files: %s", len(fetched), [p for p, _ in fetched])

        # Ask Claude to compress into a tight context block
        try:
            context = await self._summarize_context(
                model=model, query=query, files=fetched
            )
            clen = len(context or "")
            logger.info("ClaudeMemoryRetriever: summarized context length=%d chars", clen)
            return context.strip() if context else None
        except Exception as exc:
            logger.warning("Claude context summarization failed: %s", exc)
            return None

    async def fetch_relevant_context_via_tools(
        self,
        *,
        organization_id: str,
        query: str,
        max_files: int = 3,
        model: Optional[str] = None,
    ) -> Optional[str]:
        """
        Run a short Claude subagent session with the memory tool attached, letting
        Claude browse org-scoped memories and return a concise context block.
        """
        model = model or os.getenv("CLAUDE_MEMORY_RETRIEVER_MODEL", "claude-haiku-4-5")

        # Attach org-scoped memory tool (platform_memories/{org_id})
        base_prefix = f"platform_memories/{organization_id}"
        logger.info(
            "ClaudeMemoryRetriever: starting subagent with memory tool (model=%s, org_id=%s, base_prefix=%s, max_files=%s)",
            model,
            organization_id,
            base_prefix,
            max_files,
        )
        tool = SupabaseMemoryTool(base_prefix=base_prefix)

        system = (
            "IMPORTANT: ALWAYS VIEW YOUR MEMORY DIRECTORY BEFORE DOING ANYTHING ELSE.\n"
            "You are assisting a phone support agent by recalling relevant platform knowledge.\n"
            "Protocol:\n"
            "1) Use the memory tool 'view' on '/memories' to scan structure.\n"
            "2) Identify up to N relevant files for the user's query.\n"
            "3) Open those files with the memory tool and read their contents.\n"
            "4) Return a concise context block (<= ~600 tokens) with brief headings per file.\n"
            "Do not mention tools. Output only the context block.\n"
        )
        user = (
            f"User question: {query}\n"
            f"N (max files) = {max_files}.\n"
            "Paths are under '/memories/'. Common ones: _platform_overview.md, navigation/sitemap.md, pages/*.md, patterns/*.md, tasks/*.md."
        )

        messages: list[BetaMessageParam] = [
            {"role": "user", "content": user}
        ]

        # Minimal tool-use loop
        for step in range(1, 9):
            try:
                resp: BetaMessage = await self._client.beta.messages.create(
                    model=model,
                    max_tokens=1200,
                    tools=[tool.to_dict()],
                    messages=messages,
                    system=system,
                    betas=[
                        "token-efficient-tools-2025-02-19",
                        "context-management-2025-06-27",
                    ],
                )
            except Exception as exc:
                logger.debug("Claude subagent call failed: %s", exc)
                return None

            tool_uses: list[BetaToolUseBlock] = []
            text_parts: list[str] = []
            for block in resp.content:
                if isinstance(block, BetaToolUseBlock):
                    tool_uses.append(block)
                elif isinstance(block, BetaTextBlock):
                    text_parts.append(block.text)

            logger.debug(
                "ClaudeMemoryRetriever: step %d -> tool_uses=%d, text_parts=%d",
                step,
                len(tool_uses),
                len(text_parts),
            )

            # If no tool uses, return text (final context)
            if not tool_uses:
                final_text = "\n".join(tp for tp in text_parts if tp).strip()
                try:
                    logger.info(
                        "ClaudeMemoryRetriever: subagent produced final context (chars=%s)",
                        len(final_text or ""),
                    )
                except Exception:
                    pass
                return final_text or None

            # Execute tool uses (memory tool only) and append tool_results
            tool_results = []
            for tu in tool_uses:
                if tu.name != "memory":
                    # Ignore unknown tools gracefully
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": f"Unsupported tool: {tu.name}",
                    })
                    continue

                args = tu.input or {}
                cmd = args.get("command")
                path = args.get("path") or args.get("old_path") or args.get("new_path")
                if path:
                    logger.info("ClaudeMemoryRetriever: executing memory.%s on %s", cmd, path)
                else:
                    logger.info("ClaudeMemoryRetriever: executing memory.%s", cmd)
                try:
                    if cmd == "view":
                        result = tool.view(args)
                    elif cmd == "create":
                        result = tool.create(args)
                    elif cmd == "str_replace":
                        result = tool.str_replace(args)
                    elif cmd == "insert":
                        result = tool.insert(args)
                    elif cmd == "delete":
                        result = tool.delete(args)
                    elif cmd == "rename":
                        result = tool.rename(args)
                    else:
                        result = f"Unknown memory command: {cmd}"
                except Exception as exc:
                    result = f"Error executing memory command: {exc}"

                # Avoid logging full content; log length only
                try:
                    res_len = len(result or "")
                except Exception:
                    res_len = -1
                logger.debug("ClaudeMemoryRetriever: memory.%s result length=%s", cmd, res_len)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": result,
                })

            # Add assistant turn and corresponding tool_results to continue the loop
            messages.append({"role": "assistant", "content": resp.content})
            messages.append({"role": "user", "content": tool_results})

        logger.debug("ClaudeMemoryRetriever: subagent loop exhausted without final text")
        return None

    async def _plan_paths(
        self, *, query: str, model: str, max_files: int
    ) -> List[str]:
        system = (
            "You select platform memory files relevant to a user question.\n"
            "The memory file root is '/memories/'. Common locations include:\n"
            "- /memories/_platform_overview.md\n"
            "- /memories/navigation/sitemap.md\n"
            "- /memories/pages/<page>.md\n"
            "- /memories/patterns/<pattern>.md\n"
            "- /memories/tasks/<task>.md\n\n"
            f"Output strictly as JSON: {{\"paths\": [string, ...] }} with at most {max_files} items."
        )
        user = f"Question: {query}\nReturn only JSON."
        msg = await self._client.messages.create(
            model=model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(
            b.text for b in msg.content if getattr(b, "type", "") == "text" and getattr(b, "text", "")
        )
        try:
            data = json.loads(text)
            paths = data.get("paths") or []
            return [p for p in paths if isinstance(p, str) and p.startswith("/memories/")]
        except Exception:
            logger.debug("Planner returned non-JSON or invalid JSON: %r", text)
            return []

    async def _summarize_context(
        self,
        *,
        model: str,
        query: str,
        files: List[Tuple[str, str]],
    ) -> str:
        system = (
            "You write a compact context block for a support agent.\n"
            "Summarize only information directly relevant to answering the question.\n"
            "Keep under ~600 tokens. Include brief citations (file path headings)."
        )
        parts: List[str] = [f"Question: {query}"]
        parts.append("\nSource files (path -> excerpt):")
        for path, content in files:
            parts.append(f"\n### {path}\n{content}")
        user = "\n".join(parts)
        msg = await self._client.messages.create(
            model=model,
            max_tokens=1200,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text_blocks = [
            b.text for b in msg.content if getattr(b, "type", "") == "text" and getattr(b, "text", "")
        ]
        return "\n".join(text_blocks).strip()
