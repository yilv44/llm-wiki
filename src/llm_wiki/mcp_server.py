"""Minimal 3-tool read-only MCP server (low constant schema token overhead)."""

from __future__ import annotations

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from llm_wiki.store import WikiStore
from llm_wiki.vault import list_raw_files, list_wiki_pages, read_file_slice

_READ_ONLY_HINTS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def create_mcp_server(vault_path: Path) -> MCPServer:
    """Create a 3-tool read-only MCP server bound to a specific local vault."""
    vault = vault_path.resolve()
    store = WikiStore(vault)
    store.rebuild()

    server = MCPServer(
        name="llm-wiki",
        instructions=(
            "Read-only personal LLM Wiki. Always call `wiki_overview` or `wiki_search` first "
            "before reading full pages with `wiki_read_slice`. Keep reads focused (2-5 pages)."
        ),
    )

    @server.tool(
        name="wiki_overview",
        description="Get wiki/index.md catalog, page counts, and recent log entries.",
        annotations=_READ_ONLY_HINTS,
    )
    def wiki_overview() -> str:
        pages = list_wiki_pages(vault)
        raws = list_raw_files(vault)
        index_path = vault / "wiki" / "index.md"
        log_path = vault / "wiki" / "log.md"
        index_text = index_path.read_text(encoding="utf-8")[:10000] if index_path.is_file() else "(empty)"
        recent_log = ""
        if log_path.is_file():
            log_lines = log_path.read_text(encoding="utf-8").splitlines()
            recent_log = "\n".join(log_lines[-20:])
        return (
            f"Vault: {vault}\n"
            f"Compiled pages: {len(pages)} | Raw files: {len(raws)}\n\n"
            f"--- wiki/index.md ---\n{index_text}\n\n"
            f"--- recent wiki/log.md ---\n{recent_log}"
        )

    @server.tool(
        name="wiki_search",
        description="Search wiki pages via local SQLite FTS5; returns slugs, paths, summaries, and backlinks.",
        annotations=_READ_ONLY_HINTS,
    )
    def wiki_search(query: str, limit: int = 8, page_type: str | None = None) -> str:
        hits = store.search(query, limit=min(max(limit, 1), 20), page_type=page_type)
        payload = [h.model_dump(mode="json") for h in hits]
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @server.tool(
        name="wiki_read_slice",
        description="Read a bounded line slice from a file inside wiki/ or raw/ (e.g. wiki/papers/foo.md).",
        annotations=_READ_ONLY_HINTS,
    )
    def wiki_read_slice(rel_path: str, start_line: int = 1, max_lines: int = 120) -> str:
        clamped_max = min(max(max_lines, 1), 300)
        numbered, start, end, total = read_file_slice(vault, rel_path, start_line, clamped_max)
        return f"File: {rel_path} (lines {start}-{end} of {total})\n\n{numbered}"

    return server


def run_mcp_stdio(vault_path: Path) -> None:
    server = create_mcp_server(vault_path)
    server.run(transport="stdio")
