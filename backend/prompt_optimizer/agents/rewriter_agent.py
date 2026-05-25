"""
Rewriter Agent.

Applies surgical changes to the prompt based on correction directives.
"""

import logging
import re
from collections import defaultdict
from typing import Optional
from difflib import unified_diff

from prompt_optimizer.schemas.models import (
    CorrectionOutput,
    PromptChange,
    ChangeAction,
    RewriterOutput,
    PromptDiff,
)

logger = logging.getLogger(__name__)


class RewriterAgent:
    """
    Applies surgical changes to prompts.
    
    Features:
    - Apply add/remove/modify operations
    - Generate human-readable diffs
    - Validate final prompt integrity
    - Preserve formatting and structure
    """
    
    def __init__(self):
        """Initialize the rewriter agent."""
        pass
    
    def _find_text_location(
        self,
        lines: list[str],
        text: str,
        hint_start: int,
        hint_end: Optional[int],
    ) -> Optional[tuple[int, int]]:
        """
        Find the exact location of text in the prompt.
        
        Args:
            lines: Prompt lines
            text: Text to find
            hint_start: Hinted start line (1-indexed)
            hint_end: Hinted end line (1-indexed)
            
        Returns:
            Tuple of (start_idx, end_idx) (0-indexed), or None if not found
        """
        # Normalize text for comparison
        text_normalized = text.strip()
        text_lines = text_normalized.split("\n")
        
        # First, try the hinted location
        start_idx = max(0, hint_start - 1)
        
        # Search around the hint
        search_range = 20  # Lines to search around hint
        
        for offset in range(search_range):
            for direction in [0, 1, -1]:
                try_start = start_idx + (offset * direction)
                
                if try_start < 0 or try_start >= len(lines):
                    continue
                
                # Check if text matches starting at try_start
                if self._text_matches_at(lines, try_start, text_lines):
                    return try_start, try_start + len(text_lines)
        
        # Fallback to searching entire document
        for i in range(len(lines)):
            if self._text_matches_at(lines, i, text_lines):
                return i, i + len(text_lines)
        
        # Text not found
        return None

    @staticmethod
    def _normalize_header(header: str | None) -> str:
        return re.sub(r"\s+", " ", re.sub(r"^#+\s*", "", header or "")).strip().lower()

    def _find_header_location(
        self,
        lines: list[str],
        header: str | None,
    ) -> Optional[tuple[int, int]]:
        """Return the start/end indexes for the block anchored by a markdown header."""
        normalized_header = self._normalize_header(header)
        if not normalized_header:
            return None

        header_idx: Optional[int] = None
        header_level = 0
        for idx, line in enumerate(lines):
            match = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", line)
            if not match:
                continue
            if self._normalize_header(match.group(2)) == normalized_header:
                header_idx = idx
                header_level = len(match.group(1))
                break

        if header_idx is None:
            return None

        end_idx = len(lines)
        for idx in range(header_idx + 1, len(lines)):
            match = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", lines[idx])
            if match and len(match.group(1)) <= header_level:
                end_idx = idx
                break

        return header_idx, end_idx

    def _resolve_anchor_range(
        self,
        lines: list[str],
        change: PromptChange,
    ) -> tuple[int, int]:
        """Resolve a change to a concrete 0-indexed span."""
        hint_start = change.line_start or 1
        hint_end = change.line_end

        if change.anchor_text:
            result = self._find_text_location(lines, change.anchor_text, hint_start, hint_end)
            if result is not None:
                return result

        if change.original_text:
            result = self._find_text_location(lines, change.original_text, hint_start, hint_end)
            if result is not None:
                return result

        header_location = self._find_header_location(
            lines,
            change.anchor_header or change.section_header,
        )
        if header_location:
            return header_location

        start_idx = max(0, hint_start - 1)
        end_idx = hint_end if hint_end else hint_start
        return start_idx, end_idx

    def _resolve_insert_index(
        self,
        lines: list[str],
        change: PromptChange,
    ) -> int:
        """Resolve a concrete insert index for ADD operations."""
        position = (change.insertion_position or "").lower()
        hint_start = change.line_start or 1
        hint_end = change.line_end

        if change.anchor_text:
            result = self._find_text_location(lines, change.anchor_text, hint_start, hint_end)
            if result is not None:
                start_idx, end_idx = result
                if position == "before":
                    return start_idx
                return end_idx

        header_location = self._find_header_location(lines, change.anchor_header or change.section_header)
        if header_location:
            start_idx, end_idx = header_location
            if position == "before":
                return start_idx
            return end_idx

        return max(0, hint_start - 1)
    
    def _text_matches_at(
        self,
        lines: list[str],
        start_idx: int,
        text_lines: list[str],
    ) -> bool:
        """Check if text_lines match starting at start_idx."""
        if start_idx + len(text_lines) > len(lines):
            return False
        
        for i, text_line in enumerate(text_lines):
            prompt_line = lines[start_idx + i].strip()
            if prompt_line != text_line.strip():
                return False
        
        return True
    
    @staticmethod
    def _count_headers(lines: list[str]) -> dict[tuple[int, str], int]:
        """Count occurrences of each (level, normalized_header) in lines."""
        header_re = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
        counts: dict[tuple[int, str], int] = defaultdict(int)
        for line in lines:
            m = header_re.match(line)
            if m:
                level = len(m.group(1))
                normalized = RewriterAgent._normalize_header(m.group(2))
                counts[(level, normalized)] += 1
        return counts

    def _deduplicate_sections(
        self,
        lines: list[str],
        original_lines: list[str],
    ) -> list[str]:
        """
        Remove duplicate markdown sections that were introduced by the rewriter.

        Compares header counts between the original and modified prompt.
        Only removes excess copies that the rewriter introduced — legitimate
        duplicates already present in the original prompt are preserved.
        """
        header_re = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
        original_counts = self._count_headers(original_lines)

        # Collect (start_idx, end_idx, level, normalized_header) for each section
        section_spans: list[tuple[int, int, int, str]] = []
        for idx, line in enumerate(lines):
            m = header_re.match(line)
            if m:
                level = len(m.group(1))
                normalized = self._normalize_header(m.group(2))
                section_spans.append((idx, 0, level, normalized))

        if not section_spans:
            return lines

        # Compute end index for each section (up to next same-or-higher level header)
        for i in range(len(section_spans)):
            start_idx, _, level, _ = section_spans[i]
            end_idx = len(lines)
            for j in range(i + 1, len(section_spans)):
                if section_spans[j][2] <= level:
                    end_idx = section_spans[j][0]
                    break
            section_spans[i] = (start_idx, end_idx, level, section_spans[i][3])

        # Group by (level, normalized_header)
        groups: dict[tuple[int, str], list[int]] = defaultdict(list)
        for i, (_, _, level, normalized) in enumerate(section_spans):
            groups[(level, normalized)].append(i)

        # Only remove copies that exceed the original count for that header
        remove_ranges: list[tuple[int, int]] = []
        for key, indices in groups.items():
            allowed = original_counts.get(key, 0)
            if len(indices) <= allowed:
                continue
            # Keep the last `allowed` (or at least 1) occurrences
            keep_count = max(allowed, 1)
            for span_idx in indices[:-keep_count]:
                start_idx, end_idx, level, normalized = section_spans[span_idx]
                logger.info(
                    "Dedup: removing duplicate section '%s' at lines %d-%d (keeping later copy)",
                    normalized,
                    start_idx + 1,
                    end_idx,
                )
                remove_ranges.append((start_idx, end_idx))

        if not remove_ranges:
            return lines

        # Merge overlapping/nested ranges, then remove in reverse order
        remove_ranges.sort()
        merged: list[tuple[int, int]] = []
        for start_idx, end_idx in remove_ranges:
            if merged and start_idx < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end_idx))
            else:
                merged.append((start_idx, end_idx))
        for start_idx, end_idx in reversed(merged):
            lines = lines[:start_idx] + lines[end_idx:]

        return lines

    def apply_changes(
        self,
        original_prompt: str,
        corrections: CorrectionOutput,
    ) -> RewriterOutput:
        """
        Apply correction changes to the prompt.
        
        Args:
            original_prompt: The original prompt text
            corrections: Correction output with changes to apply
            
        Returns:
            RewriterOutput with updated prompt and diff
        """
        lines = original_prompt.split("\n")
        changes_applied = []
        changes_skipped = []
        validation_errors = []
        
        # Sort changes by line number (descending) to avoid index shifting
        sorted_changes = sorted(
            corrections.changes,
            key=lambda c: self._resolve_sort_key(lines, c),
            reverse=True
        )
        
        for change in sorted_changes:
            try:
                if change.action == ChangeAction.ADD:
                    lines = self._apply_add(lines, change)
                    changes_applied.append(change.change_id)
                    
                elif change.action == ChangeAction.REMOVE:
                    lines = self._apply_remove(lines, change)
                    changes_applied.append(change.change_id)
                    
                elif change.action == ChangeAction.MODIFY:
                    lines = self._apply_modify(lines, change, original_prompt)
                    changes_applied.append(change.change_id)
                    
            except Exception as e:
                logger.warning(f"Failed to apply change {change.change_id}: {e}")
                changes_skipped.append(change.change_id)
                validation_errors.append(f"Change {change.change_id}: {str(e)}")
        
        # Deduplicate sections that were accidentally duplicated by the rewriter
        lines = self._deduplicate_sections(lines, original_prompt.split("\n"))

        updated_prompt = "\n".join(lines)
        
        # Generate diff
        diff_summary, diff_entries = self._generate_diff(original_prompt, updated_prompt)
        
        # Validate final prompt
        validation_passed, new_errors = self._validate_prompt(updated_prompt)
        validation_errors.extend(new_errors)
        
        return RewriterOutput(
            original_prompt=original_prompt,
            updated_prompt=updated_prompt,
            changes_applied=changes_applied,
            changes_skipped=changes_skipped,
            diff_summary=diff_summary,
            diff_entries=diff_entries,
            validation_passed=validation_passed,
            validation_errors=validation_errors,
        )
    
    def _apply_add(self, lines: list[str], change: PromptChange) -> list[str]:
        """Apply an ADD change."""
        if not change.new_text:
            raise ValueError("ADD change requires new_text")

        insert_idx = self._resolve_insert_index(lines, change)
        new_lines = change.new_text.split("\n")
        
        # Insert at the specified location
        lines = lines[:insert_idx] + new_lines + lines[insert_idx:]
        
        logger.debug("ADD: Inserted %s lines at index %s", len(new_lines), insert_idx)
        return lines
    
    def _apply_remove(self, lines: list[str], change: PromptChange) -> list[str]:
        """Apply a REMOVE change."""
        start_idx, end_idx = self._resolve_anchor_range(lines, change)
        
        # Remove the lines
        lines = lines[:start_idx] + lines[end_idx:]
        
        logger.debug(f"REMOVE: Deleted lines {start_idx + 1}-{end_idx}")
        return lines
    
    def _apply_modify(
        self,
        lines: list[str],
        change: PromptChange,
        original_prompt: str,
    ) -> list[str]:
        """Apply a MODIFY change."""
        if not change.new_text:
            raise ValueError("MODIFY change requires new_text")
        
        start_idx, end_idx = self._resolve_anchor_range(lines, change)
        
        new_lines = change.new_text.split("\n")
        
        # Replace the lines
        lines = lines[:start_idx] + new_lines + lines[end_idx:]
        
        logger.debug(f"MODIFY: Replaced lines {start_idx + 1}-{end_idx} with {len(new_lines)} lines")
        return lines

    def _resolve_sort_key(self, lines: list[str], change: PromptChange) -> int:
        if change.action == ChangeAction.ADD:
            return self._resolve_insert_index(lines, change)
        start_idx, _ = self._resolve_anchor_range(lines, change)
        return start_idx
    
    def _generate_diff(
        self,
        original: str,
        updated: str,
    ) -> tuple[str, list[PromptDiff]]:
        """Generate a human-readable diff."""
        original_lines = original.split("\n")
        updated_lines = updated.split("\n")
        
        # Generate unified diff
        diff_lines = list(unified_diff(
            original_lines,
            updated_lines,
            fromfile="original",
            tofile="updated",
            lineterm=""
        ))
        
        diff_summary = "\n".join(diff_lines)
        
        # Parse into structured entries
        diff_entries = []
        line_num = 0
        
        for line in diff_lines:
            if line.startswith("@@"):
                # Parse line numbers from hunk header
                match = re.search(r"@@ -(\d+)", line)
                if match:
                    line_num = int(match.group(1))
                continue
            
            if line.startswith("+++") or line.startswith("---"):
                continue
            
            if line.startswith("+"):
                diff_entries.append(PromptDiff(
                    line_number=line_num,
                    change_type="added",
                    new_line=line[1:],
                ))
            elif line.startswith("-"):
                diff_entries.append(PromptDiff(
                    line_number=line_num,
                    change_type="removed",
                    original_line=line[1:],
                ))
                line_num += 1
            else:
                line_num += 1
        
        return diff_summary, diff_entries
    
    def _validate_prompt(self, prompt: str) -> tuple[bool, list[str]]:
        """
        Validate the final prompt for common issues.
        
        Args:
            prompt: The updated prompt text
            
        Returns:
            Tuple of (is_valid, error_list)
        """
        errors = []
        
        # Check for unclosed template variables
        open_braces = prompt.count("{{")
        close_braces = prompt.count("}}")
        if open_braces != close_braces:
            errors.append(f"Unbalanced template braces: {open_braces} '{{{{' vs {close_braces} '}}}}'")
        
        # Check for broken markdown headers
        lines = prompt.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("#") and not line.startswith("# ") and len(line) > 1:
                if line[1] != "#":  # Not a multi-level header
                    errors.append(f"Line {i + 1}: Possibly malformed markdown header")
        
        # Check minimum length
        if len(prompt) < 100:
            errors.append("Prompt is suspiciously short (< 100 chars)")
        
        # Check for empty sections
        empty_section_pattern = re.compile(r"^##\s+\w+.*\n\s*\n##", re.MULTILINE)
        if empty_section_pattern.search(prompt):
            errors.append("Found potentially empty section(s)")
        
        return len(errors) == 0, errors
