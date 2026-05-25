"""
Supabase-backed memory tool compatible with Anthropic Beta memory tools.

Maps tool paths like "/memories/pages/foo.md" to Supabase Storage keys under
"<base_prefix>/pages/foo.md" in the configured bucket.
"""

from __future__ import annotations

import os
from typing import Optional, List
import logging
import json
from urllib import request as urlrequest
from urllib.parse import quote as urlquote
from urllib.error import URLError, HTTPError
from typing_extensions import override

from anthropic.lib.tools import BetaAbstractMemoryTool
from anthropic.types.beta import (
    BetaMemoryTool20250818ViewCommand,
    BetaMemoryTool20250818CreateCommand,
    BetaMemoryTool20250818DeleteCommand,
    BetaMemoryTool20250818InsertCommand,
    BetaMemoryTool20250818RenameCommand,
    BetaMemoryTool20250818StrReplaceCommand,
)

from supabase import create_client, Client

logger = logging.getLogger(__name__)


class SupabaseMemoryTool(BetaAbstractMemoryTool):
    """Supabase Storage implementation of the Claude Beta Memory Tool."""

    def __init__(
        self,
        supabase: Optional[Client] = None,
        bucket: Optional[str] = None,
        base_prefix: Optional[str] = None,
    ) -> None:
        self._cache_control = None  # Required for to_dict()

        # Initialize Supabase client if not provided
        if supabase is None:
            supabase_url = os.getenv("SUPABASE_URL")
            supabase_key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_ANON_KEY")
            if not supabase_url or not supabase_key:
                raise ValueError("SUPABASE_URL and key (SERVICE or ANON) are required for SupabaseMemoryTool")
            supabase = create_client(supabase_url, supabase_key)
        self.supabase: Client = supabase
        # Keep raw creds for REST fallback
        self._supabase_url = os.getenv("SUPABASE_URL")
        self._supabase_key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_ANON_KEY")

        # Allow a dedicated bucket for platform memories if set
        self.bucket = (
            bucket
            or os.getenv("PLATFORM_MEMORIES_BUCKET")
            or os.getenv("SUPABASE_STORAGE_BUCKET", "hobbes-storage")
        )
        # Default prefix keeps files grouped; allow caller to pass e.g. "platform_memories/{org_id}"
        self.base_prefix = (base_prefix or os.getenv("PLATFORM_MEMORIES_PREFIX") or "platform_memories").strip("/")

    # ------------------------ path mapping helpers ------------------------
    def _normalize_tool_path(self, path: str) -> str:
        # Drop leading /memories and leading slash
        if path.startswith("/memories/"):
            path = path[len("/memories/"):]
        elif path.startswith("/memories"):
            path = path[len("/memories"):]
        if path.startswith("/"):
            path = path[1:]
        return path

    def _to_storage_key(self, tool_path: str) -> str:
        normalized = self._normalize_tool_path(tool_path)
        if self.base_prefix:
            return f"{self.base_prefix}/{normalized}" if normalized else self.base_prefix
        return normalized

    def _to_tool_display_path(self, storage_key: str) -> str:
        # Convert back to /memories/ relative for responses
        if self.base_prefix and storage_key.startswith(self.base_prefix + "/"):
            rel = storage_key[len(self.base_prefix) + 1 :]
        elif storage_key == self.base_prefix:
            rel = ""
        else:
            rel = storage_key
        return f"/memories/{rel}" if rel else "/memories/"

    # ------------------------------ helpers ------------------------------
    def _list(self, prefix: str) -> List[dict]:
        # List immediate children under prefix; returns dicts with name and metadata.
        # Try both with and without trailing slash to handle SDK quirks.
        path = prefix.strip("/")
        candidates = [path]
        if path and not path.endswith("/"):
            candidates.append(path + "/")
        seen = {}
        results: List[dict] = []
        logger.debug(f"SupabaseMemoryTool.list: bucket={self.bucket}, base_prefix={self.base_prefix}, candidates={candidates}")
        for p in candidates:
            try:
                items = self.supabase.storage.from_(self.bucket).list(p)
                logger.debug(f"SupabaseMemoryTool.list: candidate='{p}' -> count={len(items or [])}")
                for it in items or []:
                    name = it.get("name")
                    if name and name not in seen:
                        seen[name] = True
                        results.append(it)
            except Exception:
                # Ignore and continue to next candidate
                logger.exception(f"SupabaseMemoryTool.list error for candidate '{p}'")
                continue

        # Fallback via REST if empty
        if not results and self._supabase_url and self._supabase_key:
            for p in candidates:
                try:
                    rest_items = self._list_via_rest(p)
                    logger.debug(f"SupabaseMemoryTool.list(REST): candidate='{p}' -> count={len(rest_items or [])}")
                    for it in rest_items or []:
                        name = it.get("name")
                        if name and name not in seen:
                            seen[name] = True
                            results.append(it)
                except Exception:
                    logger.exception(f"SupabaseMemoryTool.list REST fallback failed for '{p}'")
                    continue
        return results

    def _list_via_rest(self, prefix: str) -> List[dict]:
        # URL-encode bucket to be safe with dots and special chars
        bucket_enc = urlquote(self.bucket, safe="")
        url = f"{self._supabase_url}/storage/v1/object/list/{bucket_enc}"
        body = {
            "prefix": prefix,
            "limit": 1000,
            "offset": 0,
            "sortBy": {"column": "name", "order": "asc"},
        }
        headers = {
            "apikey": self._supabase_key,
            "Authorization": f"Bearer {self._supabase_key}",
            "Content-Type": "application/json",
        }
        req = urlrequest.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlrequest.urlopen(req, timeout=10) as resp:
                data = resp.read()
                arr = json.loads(data.decode("utf-8"))
                if isinstance(arr, list):
                    return arr
                return []
        except (HTTPError, URLError, TimeoutError) as e:
            logger.debug(f"SupabaseMemoryTool REST list error for prefix '{prefix}': {e}")
            return []

    def _download_text(self, key: str) -> Optional[str]:
        # Try SDK download first
        try:
            res = self.supabase.storage.from_(self.bucket).download(key)
            if res:
                try:
                    return res.decode("utf-8") if isinstance(res, (bytes, bytearray)) else str(res)
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"SupabaseMemoryTool SDK download failed for key '{key}': {e}")

        # REST fallback - try both public and authenticated endpoints
        if self._supabase_url and self._supabase_key:
            # URL-encode path segments
            bucket_enc = urlquote(self.bucket, safe="")
            key_enc = urlquote(key, safe="/")  # preserve path separators

            # Try public endpoint first (no auth required)
            public_url = f"{self._supabase_url}/storage/v1/object/public/{bucket_enc}/{key_enc}"
            try:
                req = urlrequest.Request(public_url, method="GET")
                with urlrequest.urlopen(req, timeout=10) as resp:
                    data = resp.read()
                    try:
                        return data.decode("utf-8")
                    except Exception:
                        return None
            except (HTTPError, URLError, TimeoutError) as e:
                logger.debug(f"SupabaseMemoryTool public download failed for key '{key}': {e}")

            # Fall back to authenticated endpoint
            auth_url = f"{self._supabase_url}/storage/v1/object/authenticated/{bucket_enc}/{key_enc}"
            headers = {
                "apikey": self._supabase_key,
                "Authorization": f"Bearer {self._supabase_key}",
            }
            req = urlrequest.Request(auth_url, headers=headers, method="GET")
            try:
                with urlrequest.urlopen(req, timeout=10) as resp:
                    data = resp.read()
                    try:
                        return data.decode("utf-8")
                    except Exception:
                        return None
            except (HTTPError, URLError, TimeoutError) as e:
                logger.debug(f"SupabaseMemoryTool authenticated download error for key '{key}' via {auth_url}: {e}")
        return None

    def _upload_text(self, key: str, text: str) -> None:
        data = text.encode("utf-8")
        self.supabase.storage.from_(self.bucket).upload(
            path=key,
            file=data,
            file_options={
                "content-type": "text/markdown" if key.endswith(".md") else "text/plain",
                "cache-control": "3600",
                "upsert": "true",
            },
        )

    def _remove(self, keys: List[str]) -> None:
        # Remove a list of storage keys
        if not keys:
            return
        self.supabase.storage.from_(self.bucket).remove(keys)

    def _move(self, from_key: str, to_key: str) -> None:
        self.supabase.storage.from_(self.bucket).move(from_key, to_key)

    def _list_all_keys_recursive(self, prefix: str) -> List[str]:
        # Recursively list all file keys under a prefix
        results: List[str] = []
        stack = [prefix.strip("/")]
        while stack:
            current = stack.pop()
            items = self._list(current)
            for item in items:
                name = item.get("name")
                if not name:
                    continue
                is_file = bool(item.get("metadata"))  # metadata present for files
                key = f"{current}/{name}" if current else name
                if is_file:
                    results.append(key)
                else:
                    stack.append(key)
        return results

    # --------------------------- tool operations --------------------------
    @override
    def view(self, command: BetaMemoryTool20250818ViewCommand) -> str:
        key = self._to_storage_key(command["path"])  # may be file or folder
        # Try list as folder
        try:
            logger.debug(f"SupabaseMemoryTool.view: bucket={self.bucket}, key={key}")
            items = self._list(key)
            # If listing returns empty but file exists, download file
            # Heuristic: try download; if content, treat as file
            content = self._download_text(key)
            if content is not None and (not items):
                # File content; handle view_range and line numbering
                lines = content.splitlines()
                view_range = command.get("view_range")
                if view_range:
                    start_line = view_range[0] - 1
                    end_line = view_range[1] if len(view_range) > 1 else len(lines)
                    slice_lines = lines[start_line:end_line]
                    numbered = []
                    for i, line in enumerate(slice_lines, start=start_line + 1):
                        numbered.append(f"{i:4d} | {line}")
                    return "\n".join(numbered)
                return "\n".join(lines)

            # Directory listing
            if items is None:
                return f"Path not found: {self._to_tool_display_path(key)} (bucket={self.bucket})"
            if not items:
                # Empty could mean: actually empty OR listing auth failed
                # Provide helpful guidance on what files likely exist
                display_path = self._to_tool_display_path(key)

                # Suggest common platform memory structure
                suggestions = [
                    f"{display_path.rstrip('/')}/navigation/sitemap.md",
                    f"{display_path.rstrip('/')}/pages/dashboard.md",
                    f"{display_path.rstrip('/')}/_platform_overview.md",
                    f"{display_path.rstrip('/')}/tasks/",
                    f"{display_path.rstrip('/')}/patterns/",
                ]

                suggestions_text = "\n".join(f"  - {s}" for s in suggestions)

                return (
                    f"Directory listing unavailable (authentication required).\n\n"
                    f"However, files may exist at {display_path} that you can access directly.\n\n"
                    f"Common platform memory files to try:\n{suggestions_text}\n\n"
                    f"**Action**: Use the view command with specific file paths above to check what exists."
                )

            lines = []
            for item in sorted(items, key=lambda x: x.get("name", "")):
                name = item.get("name")
                is_file = bool(item.get("metadata"))
                rel = f"{self._to_tool_display_path(key).rstrip('/')}/{name}" if key else f"/memories/{name}"
                if is_file:
                    size = item["metadata"].get("size") if item.get("metadata") else None
                    size_str = f" ({size} bytes)" if size is not None else ""
                    lines.append(f"📄 {rel.lstrip('/')} {size_str}".rstrip())
                else:
                    lines.append(f"📁 {rel.lstrip('/').rstrip('/')}/")
            return "\n".join(lines)
        except Exception as e:
            return f"Error viewing path: {e}"

    @override
    def create(self, command: BetaMemoryTool20250818CreateCommand) -> str:
        key = self._to_storage_key(command["path"])
        try:
            self._upload_text(key, command["file_text"])
            return f"Created: {self._to_tool_display_path(key)}"
        except Exception as e:
            return f"Error creating file: {e}"

    @override
    def str_replace(self, command: BetaMemoryTool20250818StrReplaceCommand) -> str:
        key = self._to_storage_key(command["path"])
        content = self._download_text(key)
        if content is None:
            return f"File not found: {self._to_tool_display_path(key)}"
        old_str = command["old_str"]
        new_str = command["new_str"]
        if old_str not in content:
            return f"String not found in file: {old_str}"
        if content.count(old_str) > 1:
            return f"String appears {content.count(old_str)} times - must be unique for replacement"
        new_content = content.replace(old_str, new_str)
        try:
            self._upload_text(key, new_content)
            return f"Replaced in: {self._to_tool_display_path(key)}"
        except Exception as e:
            return f"Error replacing string: {e}"

    @override
    def insert(self, command: BetaMemoryTool20250818InsertCommand) -> str:
        key = self._to_storage_key(command["path"])
        content = self._download_text(key)
        if content is None:
            return f"File not found: {self._to_tool_display_path(key)}"
        try:
            lines = content.splitlines(keepends=True)
            insert_line = command["insert_line"]
            insert_text = command["insert_text"]
            if not insert_text.endswith("\n"):
                insert_text += "\n"
            if insert_line < 1 or insert_line > len(lines) + 1:
                return f"Invalid line number: {insert_line} (file has {len(lines)} lines)"
            lines.insert(insert_line - 1, insert_text)
            self._upload_text(key, "".join(lines))
            return f"Inserted at line {insert_line} in: {self._to_tool_display_path(key)}"
        except Exception as e:
            return f"Error inserting text: {e}"

    @override
    def delete(self, command: BetaMemoryTool20250818DeleteCommand) -> str:
        key = self._to_storage_key(command["path"])
        try:
            # Try file delete first
            content = self._download_text(key)
            if content is not None:
                self._remove([key])
                return f"Deleted file: {self._to_tool_display_path(key)}"
            # Directory delete: list all keys recursively
            keys = self._list_all_keys_recursive(key)
            if not keys:
                return f"Path not found: {self._to_tool_display_path(key)}"
            self._remove(keys)
            return f"Deleted directory: {self._to_tool_display_path(key)}"
        except Exception as e:
            return f"Error deleting: {e}"

    @override
    def rename(self, command: BetaMemoryTool20250818RenameCommand) -> str:
        old_key = self._to_storage_key(command["old_path"])
        new_key = self._to_storage_key(command["new_path"])
        try:
            # File move vs directory move
            content = self._download_text(old_key)
            if content is not None:
                self._move(old_key, new_key)
                return f"Renamed: {self._to_tool_display_path(old_key)} → {self._to_tool_display_path(new_key)}"
            # Directory move: list all keys under old_key and move each
            keys = self._list_all_keys_recursive(old_key)
            if not keys:
                return f"Source not found: {self._to_tool_display_path(old_key)}"
            # Move each object preserving relative paths
            prefix_len = len(old_key.rstrip("/") + "/")
            for k in keys:
                rel = k[prefix_len:]
                dest = f"{new_key.rstrip('/')}/{rel}" if rel else new_key
                self._move(k, dest)
            return f"Renamed: {self._to_tool_display_path(old_key)} → {self._to_tool_display_path(new_key)}"
        except Exception as e:
            return f"Error renaming: {e}"
