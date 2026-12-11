# AGENTS.md — Repository Engineering Guide

This repository contains **`llm-wiki`**, a lightweight local-first personal LLM Wiki CLI & minimal MCP server (Python 3.12+, managed via `uv`).

## Hard Invariants (Never Violate)
1. **Plaintext is canonical state**: Markdown + YAML frontmatter + Git is the source of truth. `.wiki/index.sqlite`, `state.json`, `.wiki/traces/`, `.wiki/radar/`, and `.wiki/site/` are disposable derived artifacts. Do **not** introduce external graph databases or mandatory background daemons.
2. **Write-permission isolation**: `raw/` inside a user vault is strictly read-only during compilation and query. All writes to `wiki/` must go through `vault.write_wiki_page()` (guarded by `assert_under_dir`).
3. **Zotero safety**: Never open or modify a live `zotero.sqlite` directly. Always copy `zotero.sqlite` (+ `-wal`/`-shm`) into a temporary directory before querying read-only (`importers/zotero.py`).
4. **Trace safety & privacy**: Never log API keys, `.env` contents, or HTTP `Authorization` headers in `.wiki/traces/`. All trace I/O must catch exceptions internally so observability failures never break compilation or queries.
5. **Cross-platform paths & encoding**: Use `pathlib.Path`, explicit `encoding="utf-8"`, and normalized `\n` hashing for text files so Windows (Obsidian/Zotero) and Linux/macOS behave identically.

## Module Map (`src/llm_wiki/`)
- `cli.py` — Typer CLI (`init`, `status`, `zotero`, `ingest`, `import-chat`, `clip`, `project`, `query`, `pack`, `lint`, `trace`, `site`, `radar`, `inbox`, `wechat`, `mcp`)
- `config.py` / `models.py` — `wiki.toml` + `.env` config and Pydantic schemas
- `vault.py` — Vault layout (including nested `wiki/projects/<project>/`), frontmatter I/O, Obsidian wikilink extraction (including `[[slug\|alias]]`), deterministic `index.md` & `log.md`
- `store.py` — Disposable SQLite FTS5 bilingual bigram search (5-col BM25 + status awareness) + parsed wikilink edge table + SHA-256 `StateLedger`
- `retrieval.py` — Karpathy Index-First LLM router + local FTS5/link-RRF complement + optional `tobi/qmd` adapter + `##` section-aware slicing
- `importers/` — `zotero.py`, `chats.py` (ChatGPT/Claude `conversations.json` + clipboard), `codex_claude.py` (read-only remote SSH slimmer for Codex/Claude JSONL rollouts), `pdf.py` (`pymupdf`), `web.py` (`httpx` + `trafilatura`)
- `llm/` — `openai_compat.py` (default DeepSeek preset, captures `prompt_cache_hit_tokens` & `reasoning_content`), optional `gemini.py` (`google-genai` Interactions API)
- `compiler.py` / `project_compiler.py` — Two-stage incremental single-source compiler & Option-3 phased rolling project evolution compiler (with `active`/`superseded` decision tracking)
- `query.py` / `pack.py` — Budget-bounded synthesis + clipboard packer for web AI chats
- `lint.py` — Zero-LLM deterministic checks + optional `--llm` read-only audit
- `tracing.py` / `trace_report.py` — Daily JSONL + gzipped blob store and single-file Editorial HTML trace dashboard
- `radar.py` / `inbox.py` / `vision.py` / `wechat.py` — Daily multi-source tech/AI/paper radar, primary-source resolution, local `inbox/drops/` & Google Docs inbox sync, `deepseek-flash` screenshot vision OCR, and official WeChat ClawBot (iLink) integration
- `site_builder.py` / `studio_server.py` — Editorial Research Studio frontend (Wiki, Radar & Inbox, Chronicle, Interactive Atlas, Trace Observatory) and loopback-only local interactive HTTP server
- `mcp_server.py` — Minimal 3-tool read-only MCP server (`wiki_overview`, `wiki_search`, `wiki_read_slice`)

## Dev & Verification Commands
```powershell
uv sync
uv run pytest -v
uv run wiki --help
```

Before finishing any code change:
- Run `uv run pytest -v` and ensure 0 failures and 0 new warnings.
- Update tests in `tests/` whenever modifying schema, lint rules, importers, or trace capture.
