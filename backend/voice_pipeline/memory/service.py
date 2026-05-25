"""
Memory service for accessing platform memories from Supabase storage.
Provides organization-scoped access to browser agent's saved memories.
"""

import logging
from typing import Dict, List, Optional, Sequence, Mapping
from dataclasses import dataclass

from .supabase_tool import SupabaseMemoryTool

logger = logging.getLogger(__name__)


@dataclass
class MemoryFile:
    """Represents a memory file with its content and metadata."""
    path: str
    content: str
    file_type: str  # 'overview', 'navigation', 'page', 'pattern', 'task'


class MemoryService:
    """Service for accessing platform memories from Supabase storage."""
    
    def __init__(self, organization_id: str):
        """
        Initialize memory service for a specific organization.
        
        Args:
            organization_id: Organization ID to scope memories to
        """
        self.organization_id = organization_id
        # Create org-scoped memory tool with prefix: platform_memories/{org_id}
        memory_prefix = f"platform_memories/{organization_id}"
        self._memory_tool = SupabaseMemoryTool(base_prefix=memory_prefix)
        
    async def get_platform_overview(self) -> Optional[MemoryFile]:
        """Get the platform overview memory file."""
        try:
            content = self._memory_tool.view({"path": "/memories/_platform_overview.md"})
            if content and not content.startswith("Path not found"):
                return MemoryFile(
                    path="_platform_overview.md",
                    content=content,
                    file_type="overview"
                )
        except Exception as e:
            logger.warning(f"Failed to read platform overview for org {self.organization_id}: {e}")
        return None
    
    async def get_navigation_sitemap(self) -> Optional[MemoryFile]:
        """Get the navigation sitemap memory file."""
        logger.info(f"Fetching navigation sitemap for org: {self.organization_id}")
        try:
            content = self._memory_tool.view({"path": "/memories/navigation/sitemap.md"})
            if content and not content.startswith("Path not found"):
                logger.info(f"Navigation sitemap found: {len(content)} chars")
                return MemoryFile(
                    path="navigation/sitemap.md",
                    content=content,
                    file_type="navigation"
                )
            else:
                logger.info("Navigation sitemap not found")
        except Exception as e:
            logger.error(f"Failed to read navigation sitemap for org {self.organization_id}: {e}")
        return None
    
    async def get_page_memory(self, page_name: str) -> Optional[MemoryFile]:
        """
        Get memory for a specific page.
        
        Args:
            page_name: Name of the page (e.g., 'dashboard', 'contacts')
        """
        logger.info(f"📄 Fetching page memory for '{page_name}' in org: {self.organization_id}")
        try:
            content = self._memory_tool.view({"path": f"/memories/pages/{page_name}.md"})
            if content and not content.startswith("Path not found"):
                logger.info(f"📄 Page memory found for '{page_name}': {len(content)} chars")
                return MemoryFile(
                    path=f"pages/{page_name}.md",
                    content=content,
                    file_type="page"
                )
            else:
                logger.info(f"📄 Page memory not found for '{page_name}'")
        except Exception as e:
            logger.error(f"Failed to read page memory for {page_name} in org {self.organization_id}: {e}")
        return None
    
    async def list_available_pages(self) -> List[str]:
        """List all available page memories."""
        try:
            # List the pages directory
            pages_listing = self._memory_tool.view({"path": "/memories/pages/"})
            if pages_listing and not pages_listing.startswith("Path not found"):
                # Parse the directory listing to extract page names
                pages = []
                for line in pages_listing.split('\n'):
                    if line.strip() and '📄' in line and '.md' in line:
                        # Extract filename from line like "📄 pages/dashboard.md"
                        parts = line.split()
                        if len(parts) >= 2:
                            filename = parts[1]
                            if filename.endswith('.md'):
                                page_name = filename[:-3]  # Remove .md extension
                                pages.append(page_name)
                return pages
        except Exception as e:
            logger.warning(f"Failed to list pages for org {self.organization_id}: {e}")
        return []
    
    async def get_patterns(self) -> List[MemoryFile]:
        """Get all pattern memory files."""
        patterns = []
        try:
            # List the patterns directory
            patterns_listing = self._memory_tool.view({"path": "/memories/patterns/"})
            if patterns_listing and not patterns_listing.startswith("Path not found"):
                for line in patterns_listing.split('\n'):
                    if line.strip() and '📄' in line and '.md' in line:
                        parts = line.split()
                        if len(parts) >= 2:
                            filename = parts[1]
                            if filename.endswith('.md'):
                                # Read the pattern file
                                pattern_content = self._memory_tool.view({"path": f"/memories/patterns/{filename}"})
                                if pattern_content and not pattern_content.startswith("Path not found"):
                                    patterns.append(MemoryFile(
                                        path=f"patterns/{filename}",
                                        content=pattern_content,
                                        file_type="pattern"
                                    ))
        except Exception as e:
            logger.warning(f"Failed to read patterns for org {self.organization_id}: {e}")
        return patterns
    
    async def get_tasks(self) -> List[MemoryFile]:
        """Get all task memory files."""
        tasks = []
        try:
            # List the tasks directory
            tasks_listing = self._memory_tool.view({"path": "/memories/tasks/"})
            if tasks_listing and not tasks_listing.startswith("Path not found"):
                for line in tasks_listing.split('\n'):
                    if line.strip() and '📄' in line and '.md' in line:
                        parts = line.split()
                        if len(parts) >= 2:
                            filename = parts[1]
                            if filename.endswith('.md'):
                                # Read the task file
                                task_content = self._memory_tool.view({"path": f"/memories/tasks/{filename}"})
                                if task_content and not task_content.startswith("Path not found"):
                                    tasks.append(MemoryFile(
                                        path=f"tasks/{filename}",
                                        content=task_content,
                                        file_type="task"
                                    ))
        except Exception as e:
            logger.warning(f"Failed to read tasks for org {self.organization_id}: {e}")
        return tasks

    async def get_directory_files(
        self,
        directory: str,
        *,
        max_files: Optional[int] = None,
        max_chars_per_file: Optional[int] = None,
    ) -> List[MemoryFile]:
        """
        Fetch markdown files from a directory under the org-scoped memories.

        Args:
            directory: Relative directory name under /memories (e.g., "pages", "guides/admin")
            max_files: Optional cap on number of files to return
            max_chars_per_file: Optional character limit per file (truncates with ellipsis)
        """
        normalized_dir = directory.strip("/")
        listing_path = f"/memories/{normalized_dir}/"
        try:
            listing = self._memory_tool.view({"path": listing_path})
        except Exception as exc:
            logger.warning(
                "Failed to list memory directory '%s' for org %s: %s",
                normalized_dir,
                self.organization_id,
                exc,
            )
            return []

        if not listing or listing.startswith("Path not found"):
            return []

        filenames = self._extract_markdown_filenames(listing)
        if not filenames:
            return []

        files: List[MemoryFile] = []
        for name in filenames:
            if max_files is not None and len(files) >= max_files:
                break
            rel_path = name
            if not rel_path.startswith(normalized_dir):
                rel_path = f"{normalized_dir}/{rel_path}"
            file_content = self._memory_tool.view({"path": f"/memories/{rel_path}"})
            if not file_content or file_content.startswith("Path not found"):
                continue
            if max_chars_per_file and len(file_content) > max_chars_per_file:
                file_content = file_content[: max_chars_per_file] + "\n…"
            files.append(
                MemoryFile(
                    path=rel_path,
                    content=file_content,
                    file_type=normalized_dir,
                )
            )
        return files
    
    async def get_memory_context_for_step(self, step_title: str, step_description: str) -> str:
        """
        Get relevant memory context for a specific onboarding step.
        
        Args:
            step_title: Title of the current step
            step_description: Description of the current step
            
        Returns:
            Formatted memory context string for LLM consumption
        """
        context_parts = []
        
        # Always include platform overview if available
        overview = await self.get_platform_overview()
        if overview:
            context_parts.append(f"## Platform Overview\n{overview.content}")
        
        # Include navigation structure
        sitemap = await self.get_navigation_sitemap()
        if sitemap:
            context_parts.append(f"## Navigation Structure\n{sitemap.content}")
        
        # Try to find relevant pages based on step content
        step_lower = (step_title + " " + step_description).lower()
        relevant_pages = []
        
        # Common page keywords to look for
        page_keywords = {
            'dashboard': ['dashboard', 'home', 'main', 'overview'],
            'contacts': ['contact', 'customer', 'client', 'people'],
            'settings': ['setting', 'config', 'preference', 'account'],
            'profile': ['profile', 'user', 'account', 'personal'],
            'reports': ['report', 'analytics', 'data', 'metrics'],
            'calendar': ['calendar', 'schedule', 'event', 'meeting'],
            'files': ['file', 'document', 'upload', 'storage'],
            'projects': ['project', 'task', 'work', 'assignment']
        }
        
        for page_name, keywords in page_keywords.items():
            if any(keyword in step_lower for keyword in keywords):
                page_memory = await self.get_page_memory(page_name)
                if page_memory:
                    relevant_pages.append(page_memory)
        
        # Add relevant pages to context
        if relevant_pages:
            context_parts.append("## Relevant Pages")
            for page in relevant_pages:
                context_parts.append(f"### {page.path}\n{page.content}")
        
        # Include patterns that might be relevant
        patterns = await self.get_patterns()
        if patterns:
            context_parts.append("## Common Patterns")
            for pattern in patterns:
                context_parts.append(f"### {pattern.path}\n{pattern.content}")
        
        return "\n\n".join(context_parts) if context_parts else ""
    
    async def has_memories(self) -> bool:
        """Check if this organization has any platform memories."""
        logger.info(f"Checking for memories for org: {self.organization_id}")
        logger.info(f"Memory prefix: {self._memory_tool.base_prefix}")
        try:
            # Try to read the platform overview as a quick check
            overview = await self.get_platform_overview()
            has_memories = overview is not None
            logger.info(f"Memory check result: {has_memories} (overview length: {len(overview.content) if overview else 0})")
            return has_memories
        except Exception as e:
            logger.error(f"Error checking for memories for org {self.organization_id}: {e}")
            return False


    @staticmethod
    def _extract_markdown_filenames(listing: str) -> List[str]:
        """Parse the textual directory listing emitted by SupabaseMemoryTool."""
        filenames: List[str] = []
        seen = set()
        for line in listing.splitlines():
            text = line.strip()
            if not text or ".md" not in text:
                continue
            parts = [part for part in text.split() if part.endswith(".md")]
            if not parts:
                continue
            candidate = parts[-1]
            if candidate in seen:
                continue
            seen.add(candidate)
            filenames.append(candidate)
        return filenames


DEFAULT_GENERIC_MEMORY_SECTIONS: Dict[str, str] = {}


async def build_generic_memory_context(
    organization_id: str,
    *,
    include_sections: Optional[Mapping[str, str] | Sequence[str]] = None,
    max_files_per_section: Optional[int] = None,
    max_chars_per_file: Optional[int] = None,
    include_overview: bool = True,
) -> str:
    """
    Build a platform memory context by aggregating content from multiple directories.

    Args:
        organization_id: Organization whose memory namespace should be read.
        include_sections: Mapping of section heading -> directory (relative to /memories).
            If a list/sequence is provided, headings are derived from the directory names.
        max_files_per_section: Optional limit on how many files to include per directory.
        max_chars_per_file: Optional limit on characters per file; None keeps full file content.
        include_overview: Whether to prepend the platform overview file if present.
    """
    sections = _normalize_section_map(include_sections)
    memory_service = MemoryService(organization_id)

    context_parts: List[str] = []
    logger.info(
        "Building generic memory context for org=%s (sections=%s, include_overview=%s)",
        organization_id,
        list(sections.items()),
        include_overview,
    )

    if include_overview:
        overview = await memory_service.get_platform_overview()
        if overview:
            context_parts.append(f"## Platform Overview\n{overview.content}")
            logger.info("Added platform overview to memory context (chars=%s)", len(overview.content))
        else:
            logger.info("No platform overview found for org=%s", organization_id)

    for heading, directory in sections.items():
        logger.info("Loading memory section '%s' from directory '%s'", heading, directory)
        files = await memory_service.get_directory_files(
            directory,
            max_files=max_files_per_section,
            max_chars_per_file=max_chars_per_file,
        )
        if not files:
            logger.info("No files found for directory '%s' (org=%s)", directory, organization_id)
            continue
        logger.info("Adding %d file(s) for directory '%s' (org=%s)", len(files), directory, organization_id)
        section_lines = [f"## {heading}"]
        for file in files:
            section_lines.append(f"### {file.path}\n{file.content}")
        context_parts.append("\n".join(section_lines))

    logger.info(
        "Completed generic memory context for org=%s (sections_included=%d)",
        organization_id,
        len(context_parts),
    )
    return "\n\n".join(context_parts)


def _normalize_section_map(
    include_sections: Optional[Mapping[str, str] | Sequence[str]],
) -> Dict[str, str]:
    """Normalize user-provided sections into a heading->directory mapping."""
    if include_sections is None:
        return dict(DEFAULT_GENERIC_MEMORY_SECTIONS)

    if isinstance(include_sections, Mapping):
        normalized: Dict[str, str] = {}
        for heading, directory in include_sections.items():
            dir_value = str(directory).strip("/")
            if not dir_value:
                continue
            normalized[str(heading)] = dir_value
        return normalized

    normalized = {}
    for directory in include_sections:
        dir_value = str(directory).strip("/")
        if not dir_value:
            continue
        heading = dir_value.split("/")[-1].replace("_", " ").title()
        normalized[heading] = dir_value
    return normalized
