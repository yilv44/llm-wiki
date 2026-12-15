"""Typer CLI entry point for llm-wiki."""

from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from llm_wiki import __version__
from llm_wiki.compiler import backfill_vault_domains, compile_raw_file, normalize_input_to_raw
from llm_wiki.concepts import (
    archive_or_merge_concept,
    author_concept_page,
    suggest_concept_candidates,
)
from llm_wiki.config import (
    DEFAULT_VAULT_PATH,
    DEFAULT_ZOTERO_DIR,
    load_config,
    resolve_vault_path,
)
from llm_wiki.importers.chats import (
    load_chat_export,
    save_clipboard_to_raw,
    save_conversation_to_raw,
)
from llm_wiki.importers.codex_claude import pull_remote_sessions_ssh
from llm_wiki.importers.zotero import (
    export_zotero_paper_to_raw,
    list_zotero_collections,
    list_zotero_papers,
)
from llm_wiki.inbox import (
    import_gdocs_inbox_markdown,
    promote_radar_items,
    pull_gdocs_inbox,
    scan_inbox_drops,
    stage_inbox_item,
)
from llm_wiki.git_sync import get_vault_git_status, setup_vault_git_sync, sync_vault_git
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.mcp_server import run_mcp_stdio
from llm_wiki.media import backfill_vault_figures
from llm_wiki.pack import build_context_pack
from llm_wiki.project_compiler import compile_project_from_plan, generate_project_plan
from llm_wiki.query import answer_query, run_llm_semantic_lint
from llm_wiki.radar import (
    RadarStore,
    fetch_daily_radar,
    init_radar_config,
    load_radar_config,
    parse_checked_ids_from_markdown,
)
from llm_wiki.site_builder import build_editorial_site
from llm_wiki.store import StateLedger, WikiStore
from llm_wiki.studio_server import create_studio_server
from llm_wiki.trace_report import generate_trace_dashboard
from llm_wiki.tracing import TraceStore
from llm_wiki.vault import (
    init_vault,
    list_raw_files,
    list_wiki_pages,
    rebuild_index_md,
)
from llm_wiki.vision import analyze_image_with_vision
from llm_wiki.wechat import (
    WeChatILinkClient,
    WeChatSession,
    listen_wechat_forever,
    load_wechat_session,
    render_qr_login_assets,
    save_wechat_session,
    sync_wechat_messages,
)

console = Console()
app = typer.Typer(
    name="wiki",
    help="Lightweight local-first personal LLM Wiki (Zotero + Obsidian + Multi-AI + Minimal MCP).",
    no_args_is_help=True,
)
zotero_app = typer.Typer(help="Read-only Zotero library inspection and paper import.")
app.add_typer(zotero_app, name="zotero")
trace_app = typer.Typer(help="Inspect DeepSeek / LLM call traces, KV-Cache hit rate, costs, and HTML dashboard.")
app.add_typer(trace_app, name="trace")
project_app = typer.Typer(help="Import and compile multi-month project evolution from Codex / Claude Code sessions.")
app.add_typer(project_app, name="project")
site_app = typer.Typer(help="Build or preview the Editorial Research Studio frontend (Wiki + Radar + Graph + Traces).")
app.add_typer(site_app, name="site")
radar_app = typer.Typer(help="Daily tech/AI/paper radar: fetch, triage, review, and promote into wiki/.")
app.add_typer(radar_app, name="radar")
inbox_app = typer.Typer(help="Capture ad-hoc URLs, WeChat articles, screenshot notes, local drops, and Google Docs inbox.")
app.add_typer(inbox_app, name="inbox")
wechat_app = typer.Typer(help="Connect official WeChat ClawBot (iLink) to forward articles and screenshots directly into llm-wiki.")
app.add_typer(wechat_app, name="wechat")
domains_app = typer.Typer(help="Inspect configured knowledge domains and backfill domain tags (0 LLM tokens).")
app.add_typer(domains_app, name="domains")
concept_app = typer.Typer(help="Author standalone Concept Encyclopedia entries, discover candidates, and merge/archive noisy concepts.")
app.add_typer(concept_app, name="concept")
media_app = typer.Typer(help="Extract and backfill representative architecture figures for papers and articles.")
app.add_typer(media_app, name="media")
sync_app = typer.Typer(help="Bidirectional private GitHub sync for mobile AI assistants (e.g. Meta Muse).")
app.add_typer(sync_app, name="sync")


VaultOpt = Annotated[
    Optional[Path],
    typer.Option("--vault", "-v", help="Path to your wiki vault (defaults to WIKI_VAULT_PATH or E:\\my-wiki)."),
]


def _ensure_vault_exists(vault: Optional[Path]) -> Path:
    vp = resolve_vault_path(vault)
    if not (vp / "wiki.toml").is_file():
        console.print(
            f"[red]Vault not initialized at `{vp}`.[/red] Run `wiki init \"{vp}\"` first."
        )
        raise typer.Exit(1)
    return vp


@app.command()
def version() -> None:
    """Show llm-wiki version."""
    console.print(f"llm-wiki {__version__}")


@app.command()
def init(
    vault_path: Annotated[
        Path,
        typer.Argument(help="Target directory for your personal LLM Wiki vault."),
    ] = DEFAULT_VAULT_PATH,
    provider: Annotated[
        str,
        typer.Option("--provider", "-p", help="Default LLM provider: deepseek | openai | gemini."),
    ] = "deepseek",
    zotero_dir: Annotated[
        str,
        typer.Option("--zotero-dir", help="Local Zotero data directory containing zotero.sqlite."),
    ] = DEFAULT_ZOTERO_DIR,
    name: Annotated[str, typer.Option("--name", help="Display name of the vault.")] = "My Personal LLM Wiki",
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing wiki.toml and AGENTS.md.")] = False,
) -> None:
    """Initialize a new local-first LLM Wiki vault (Obsidian-ready)."""
    if provider not in {"deepseek", "openai", "gemini"}:
        console.print("[red]Provider must be one of: deepseek, openai, gemini.[/red]")
        raise typer.Exit(1)

    cfg = init_vault(vault_path, provider=provider, zotero_dir=zotero_dir, vault_name=name, force=force)
    WikiStore(vault_path.expanduser().resolve()).rebuild()
    console.print(
        Panel.fit(
            f"[green]Vault initialized at:[/green] {vault_path.expanduser().resolve()}\n"
            f"Provider: [bold]{cfg.llm.provider}[/bold] ({cfg.llm.model})\n"
            f"Zotero dir: {cfg.zotero.data_dir}\n"
            f"Open this folder directly in [bold]Obsidian[/bold] to browse & view Graph View.",
            title="llm-wiki init",
        )
    )


@app.command()
def status(vault: VaultOpt = None) -> None:
    """Show vault statistics, LLM config, and quick health summary."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    pages = list_wiki_pages(vp)
    raws = list_raw_files(vp)
    ledger = StateLedger(vp)
    report = run_deterministic_lint(vp)

    by_type: dict[str, int] = {"paper": 0, "concept": 0, "source": 0, "synthesis": 0, "project": 0}
    for p in pages:
        by_type[p.frontmatter.type] = by_type.get(p.frontmatter.type, 0) + 1

    table = Table(title=f"Vault Status — {cfg.vault.name}", show_header=False)
    table.add_row("Vault Path", str(vp))
    table.add_row("LLM Provider", f"{cfg.llm.provider} / {cfg.llm.model} ({cfg.llm.api_key_env})")
    table.add_row("Zotero Dir", cfg.zotero.data_dir)
    table.add_row("Raw Files", f"{len(raws)} total ({len(ledger.data)} compiled)")
    table.add_row(
        "Wiki Pages",
        f"{len(pages)} total (projects={by_type['project']}, papers={by_type['paper']}, "
        f"concepts={by_type['concept']}, sources={by_type['source']}, synthesis={by_type['synthesis']})",
    )
    table.add_row("Bloat Ratio", f"{report.bloat_ratio:.2f}x ({report.wiki_chars:,} / {report.raw_chars:,} chars)")
    table.add_row("Lint Health", f"{report.error_count} errors, {report.warn_count} warnings")
    tstats = TraceStore(vp, cfg.trace).compute_stats(days=30)
    if tstats.total_calls > 0:
        table.add_row(
            "LLM Traces (30d)",
            f"{tstats.total_calls} calls | {tstats.total_tokens:,} tok | "
            f"cache hit {tstats.avg_cache_hit_rate * 100:.1f}% | ¥{tstats.total_cost_cny:.4f}",
        )
    console.print(table)


@zotero_app.command("collections")
def zotero_collections(vault: VaultOpt = None) -> None:
    """List collections in your local Zotero database (read-only)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    colls = list_zotero_collections(cfg.zotero.data_dir)
    table = Table(title=f"Zotero Collections ({cfg.zotero.data_dir})")
    table.add_column("Collection", style="cyan")
    table.add_column("Items", justify="right")
    for cname, cnt in colls:
        table.add_row(cname, str(cnt))
    console.print(table)


@zotero_app.command("list")
def zotero_list(
    collection: Annotated[Optional[str], typer.Option("--collection", "-c", help="Filter by collection name.")] = None,
    search: Annotated[Optional[str], typer.Option("--search", "-s", help="Filter by title/author/tag keyword.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max papers to display.")] = 20,
    vault: VaultOpt = None,
) -> None:
    """List papers in your local Zotero database with PDF/highlight/note counts (read-only)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    papers = list_zotero_papers(cfg.zotero.data_dir, collection=collection, search=search, limit=limit)
    if not papers:
        console.print("[yellow]No matching Zotero items found.[/yellow]")
        return

    table = Table(title=f"Zotero Papers ({len(papers)} shown)")
    table.add_column("Key", style="bold cyan", no_wrap=True)
    table.add_column("Year", justify="center", no_wrap=True)
    table.add_column("Title")
    table.add_column("PDF", justify="center")
    table.add_column("Annots", justify="right")
    table.add_column("Notes", justify="right")
    table.add_column("Collections", style="dim")

    for p in papers:
        table.add_row(
            p.key,
            str(p.year or "-"),
            p.title[:65] + ("…" if len(p.title) > 65 else ""),
            "[green]Yes[/green]" if p.pdf_path else "[dim]No[/dim]",
            str(len(p.annotations)),
            str(len(p.notes)),
            ", ".join(p.collections[:2]),
        )
    console.print(table)


@zotero_app.command("import")
def zotero_import(
    keys: Annotated[Optional[list[str]], typer.Option("--key", "-k", help="Specific Zotero item key(s) to import.")] = None,
    collection: Annotated[Optional[str], typer.Option("--collection", "-c", help="Import from a Zotero collection.")] = None,
    search: Annotated[Optional[str], typer.Option("--search", "-s", help="Filter papers by keyword.")] = None,
    recent: Annotated[int, typer.Option("--recent", "-n", help="Number of recent papers to import.")] = 3,
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Run LLM compilation immediately.")] = True,
    force: Annotated[bool, typer.Option("--force", help="Recompile even if raw SHA-256 is unchanged.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Import Zotero papers (PDF + highlights + notes) into raw/papers/ and optionally compile."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    limit = len(keys) if keys else recent
    papers = list_zotero_papers(
        cfg.zotero.data_dir,
        collection=collection,
        search=search,
        keys=keys,
        limit=limit,
    )
    if not papers:
        console.print("[yellow]No matching Zotero papers found.[/yellow]")
        raise typer.Exit(1)

    exported_files: list[Path] = []
    for paper in papers:
        raw_path = export_zotero_paper_to_raw(paper, vp)
        exported_files.append(raw_path)
        console.print(
            f"[cyan]Exported[/cyan] [{paper.key}] {paper.title} "
            f"(annots={len(paper.annotations)}, notes={len(paper.notes)}) -> `{raw_path.name}`"
        )

    if not compile_now:
        console.print("[green]Done exporting to raw/papers/. Run `wiki ingest --all-raw` when ready to compile.[/green]")
        return

    failures: list[tuple[str, str]] = []
    for raw_file in exported_files:
        try:
            _run_compile_with_progress(vp, cfg, raw_file, force=force)
        except Exception as exc:
            failures.append((raw_file.name, str(exc)))
            console.print(f"[red]Failed to compile[/red] `{raw_file.name}`: {exc}")
    if failures:
        console.print(f"[yellow]{len(failures)} file(s) failed; others succeeded. Inspect with `wiki trace list --status error`.[/yellow]")


def _run_compile_with_progress(vp: Path, cfg, raw_file: Path, *, force: bool = False) -> None:
    with console.status(f"Compiling `{raw_file.name}` with {cfg.llm.provider}/{cfg.llm.model}..."):
        res = compile_raw_file(vp, cfg, raw_file, force=force)
    if res.skipped:
        console.print(f"[dim]Skipped (unchanged SHA-256):[/dim] `{res.raw_rel_path}` -> `{res.primary_rel_path}`")
    else:
        concepts_str = f", +{len(res.concept_rel_paths)} concepts" if res.concept_rel_paths else ""
        syn_str = f", synthesis=`{res.synthesis_rel_path}`" if res.synthesis_rel_path else ""
        tok_str = f" [{res.usage.total_tokens:,} tok]" if res.usage.total_tokens else ""
        console.print(
            f"[green]Compiled[/green] `{res.raw_rel_path}` -> `{res.primary_rel_path}`{concepts_str}{syn_str}{tok_str}"
        )


@app.command()
def ingest(
    target: Annotated[
        Optional[str],
        typer.Argument(help="Local .pdf/.md/.txt file, folder, or web/GitHub URL (omit with --all-raw)."),
    ] = None,
    all_raw: Annotated[bool, typer.Option("--all-raw", help="Compile all new/changed files already in raw/.")] = False,
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Run LLM compilation immediately.")] = True,
    force: Annotated[bool, typer.Option("--force", help="Force recompile even if SHA-256 is unchanged.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Ingest a file, directory, or URL into raw/ and incrementally compile into wiki/."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)

    raw_files: list[Path] = []
    if all_raw:
        raw_files = [p for p in list_raw_files(vp) if p.suffix.lower() in {".md", ".txt"}]
    elif target:
        raw_files = normalize_input_to_raw(vp, target)
        for rf in raw_files:
            console.print(f"[cyan]Staged in raw/:[/cyan] `{rf.relative_to(vp).as_posix()}`")
    else:
        console.print("[red]Provide a target file/URL or pass `--all-raw`.[/red]")
        raise typer.Exit(1)

    if not compile_now:
        return
    if not raw_files:
        console.print("[yellow]No raw files to compile.[/yellow]")
        return

    failures: list[tuple[str, str]] = []
    for rf in raw_files:
        try:
            _run_compile_with_progress(vp, cfg, rf, force=force)
        except Exception as exc:
            failures.append((rf.name, str(exc)))
            console.print(f"[red]Failed to compile[/red] `{rf.name}`: {exc}")
    if failures:
        console.print(f"[yellow]{len(failures)} file(s) failed; others succeeded. Inspect with `wiki trace list --status error`.[/yellow]")


@app.command("import-chat")
def import_chat(
    json_path: Annotated[Path, typer.Argument(help="Path to ChatGPT or Claude official `conversations.json`.")],
    list_only: Annotated[bool, typer.Option("--list", "-l", help="List conversations without importing.")] = False,
    search: Annotated[Optional[str], typer.Option("--search", "-s", help="Filter conversations by title/content.")] = None,
    indices: Annotated[Optional[list[int]], typer.Option("--index", "-i", help="Conversation index number(s) to import.")] = None,
    recent: Annotated[int, typer.Option("--recent", "-n", help="Number of recent matching conversations.")] = 5,
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Compile imported chats immediately.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Inspect and selectively import official ChatGPT / Claude conversations.json exports."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    convs = load_chat_export(json_path.expanduser().resolve())
    if search:
        kw = search.strip().lower()
        convs = [
            c for c in convs if kw in c.title.lower() or any(kw in t.content.lower() for t in c.turns)
        ]

    if not convs:
        console.print("[yellow]No matching conversations found.[/yellow]")
        return

    if list_only or (not indices and recent <= 0):
        table = Table(title=f"Conversations in {json_path.name} ({len(convs)} matched)")
        table.add_column("#", justify="right", style="cyan")
        table.add_column("Date", no_wrap=True)
        table.add_column("Source", no_wrap=True)
        table.add_column("Title")
        table.add_column("Turns", justify="right")
        table.add_column("Chars", justify="right")
        for c in convs[:30]:
            table.add_row(str(c.index), c.updated, c.provider, c.title[:60], str(len(c.turns)), f"{c.char_count:,}")
        console.print(table)
        console.print("[dim]Tip: run with `--index 1 --index 3 --compile` to import specific chats.[/dim]")
        return

    if indices:
        idx_set = set(indices)
        selected = [c for c in convs if c.index in idx_set]
    else:
        selected = convs[:recent]

    for conv in selected:
        out = save_conversation_to_raw(vp, conv)
        console.print(f"[cyan]Imported chat[/cyan] #{conv.index} ({conv.provider}) -> `{out.relative_to(vp).as_posix()}`")
        if compile_now:
            _run_compile_with_progress(vp, cfg, out)


@app.command()
def clip(
    title: Annotated[str, typer.Option("--title", "-t", help="Title for the clipped web AI chat / note.")],
    source_label: Annotated[str, typer.Option("--source", help="Source label, e.g. gemini-web / chatgpt-web / claude-web.")] = "web-ai-chat",
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Compile clipped content immediately.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Save current Windows clipboard text (from web GPT/Gemini/Claude) into raw/chats/."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    out = save_clipboard_to_raw(vp, title=title, source_label=source_label)
    console.print(f"[cyan]Clipped to[/cyan] `{out.relative_to(vp).as_posix()}`")
    if compile_now:
        _run_compile_with_progress(vp, cfg, out)


@app.command()
def query(
    question: Annotated[str, typer.Argument(help="Question to answer using your personal wiki.")],
    max_pages: Annotated[Optional[int], typer.Option("--max-pages", "-k", help="Max wiki pages to load.")] = None,
    fast: Annotated[bool, typer.Option("--fast", help="Skip Index-First LLM routing and use pure local FTS5/qmd.")] = False,
    stream: Annotated[bool, typer.Option("--stream/--no-stream", help="Stream answer tokens live as they arrive.")] = True,
    save: Annotated[bool, typer.Option("--save", help="Save the synthesis back into wiki/synthesis/.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Query your LLM Wiki with Index-First routing + local search complement."""
    import sys as _sys

    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)

    if stream:
        header_printed = False

        def _on_retrieved(pages_used, route_mode: str, intent: str) -> None:
            nonlocal header_printed
            pages_list = ", ".join(escape(f"[[{p.slug}]]") for p in pages_used)
            console.print(f"[cyan bold]Answer [{route_mode}][/cyan bold] [dim]({len(pages_used)} pages: {pages_list})[/dim]\n")
            header_printed = True

        def _on_chunk(chunk: str) -> None:
            _sys.stdout.write(chunk)
            _sys.stdout.flush()

        res = answer_query(
            vp,
            cfg,
            question,
            max_pages=max_pages,
            save=save,
            fast=fast,
            stream=True,
            on_chunk=_on_chunk,
            on_retrieved=_on_retrieved,
        )
        if header_printed:
            _sys.stdout.write("\n\n")
            _sys.stdout.flush()
        else:
            console.print(res.answer)
    else:
        with console.status(f"Routing & synthesizing with {cfg.llm.model}..."):
            res = answer_query(vp, cfg, question, max_pages=max_pages, save=save, fast=fast, stream=False)
        pages_list = ", ".join(escape(f"[[{p.slug}]]") for p in res.pages_used)
        console.print(
            Panel(
                Markdown(res.answer),
                title=f"Answer [{res.route_mode}] ({len(res.pages_used)} pages: {pages_list})",
            )
        )

    if res.usage.total_tokens:
        cache_pct = (
            f", cache={res.usage.cache_hit_tokens / res.usage.prompt_tokens * 100:.1f}%"
            if res.usage.prompt_tokens
            else ""
        )
        console.print(f"[dim]Tokens used: {res.usage.total_tokens:,} (intent={res.intent}{cache_pct})[/dim]")
    if res.saved_rel_path:
        console.print(f"[green]Saved synthesis to:[/green] `{res.saved_rel_path}`")


@app.command()
def pack(
    topic: Annotated[str, typer.Argument(help="Topic or question to pack relevant wiki pages for.")],
    max_pages: Annotated[int, typer.Option("--max-pages", "-k", help="Max wiki pages to include.")] = 5,
    smart: Annotated[bool, typer.Option("--smart", help="Use Karpathy Index-First LLM routing for cross-lingual/multi-hop packing.")] = False,
    no_copy: Annotated[bool, typer.Option("--no-copy", help="Do not copy to clipboard.")] = False,
    stdout: Annotated[bool, typer.Option("--stdout", help="Print the full packed context to stdout.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Pack relevant wiki pages into a paste-ready context block for web GPT/Gemini/Claude."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    res = build_context_pack(
        vp,
        topic,
        config=cfg,
        max_pages=max_pages,
        max_chars_per_page=cfg.query.max_chars_per_page,
        copy_to_clipboard=not no_copy,
        smart=smart,
    )
    if not res.pages:
        console.print("[yellow]No pages found in wiki yet.[/yellow]")
        raise typer.Exit(1)

    if stdout:
        typer.echo(res.bundle_text)
        return

    page_lines = "\n".join(
        f"- {escape(f'[[{p.slug}|{p.frontmatter.title}]]')} (`{p.rel_path}`)" for p in res.pages
    )
    clip_msg = "[green]Copied to clipboard! Paste directly into ChatGPT / Gemini / Claude.[/green]" if res.copied_to_clipboard else "[yellow]Not copied to clipboard.[/yellow]"
    console.print(
        Panel.fit(
            f"{clip_msg}\n\n"
            f"Mode: [cyan]{res.route_mode}[/cyan] | Pages packed ({len(res.pages)}):\n{page_lines}\n\n"
            f"Size: {res.char_count:,} chars (~{res.estimated_tokens:,} tokens)",
            title=f"wiki pack: {topic}",
        )
    )


@app.command()
def lint(
    llm: Annotated[bool, typer.Option("--llm", help="Also run optional LLM cross-page contradiction audit.")] = False,
    fix_index: Annotated[bool, typer.Option("--fix-index", help="Deterministically rebuild wiki/index.md and SQLite index.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Run deterministic health checks (broken links, orphans, provenance, bloat ratio)."""
    vp = _ensure_vault_exists(vault)
    if fix_index:
        rebuild_index_md(vp)
        count = WikiStore(vp).rebuild()
        console.print(f"[cyan]Rebuilt wiki/index.md and SQLite index ({count} pages).[/cyan]")

    report = run_deterministic_lint(vp)
    console.print(
        f"[bold]Deterministic Lint:[/bold] {report.total_pages} wiki pages, {report.total_raw} raw files, "
        f"bloat ratio={report.bloat_ratio:.2f}x | "
        f"[red]{report.error_count} errors[/red], [yellow]{report.warn_count} warnings[/yellow]"
    )

    if report.issues:
        table = Table(show_lines=False)
        table.add_column("Level", no_wrap=True)
        table.add_column("Code", style="cyan", no_wrap=True)
        table.add_column("Path")
        table.add_column("Message")
        for issue in report.issues:
            lvl = "[red]ERROR[/red]" if issue.severity == "error" else "[yellow]WARN[/yellow]"
            table.add_row(lvl, issue.code, escape(issue.path), escape(issue.message))
        console.print(table)
    else:
        console.print("[green]All deterministic checks passed with 0 issues![/green]")

    if llm:
        cfg = load_config(vp)
        with console.status(f"Running semantic audit with {cfg.llm.model}..."):
            notes, usage = run_llm_semantic_lint(vp, cfg)
        console.print(Panel(Markdown(notes), title=f"LLM Semantic Audit ({usage.total_tokens:,} tok)"))


@app.command()
def mcp(vault: VaultOpt = None) -> None:
    """Run minimal 3-tool read-only MCP server over stdio."""
    vp = _ensure_vault_exists(vault)
    run_mcp_stdio(vp)


@trace_app.command("list")
def trace_list(
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max recent spans to display.")] = 20,
    op: Annotated[Optional[str], typer.Option("--op", help="Filter by op: ingest | query | lint.")] = None,
    status: Annotated[Optional[str], typer.Option("--status", help="Filter by status: ok | retry | error.")] = None,
    days: Annotated[int, typer.Option("--days", "-d", help="Look back N days.")] = 30,
    vault: VaultOpt = None,
) -> None:
    """List recent DeepSeek / LLM call traces."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    spans = TraceStore(vp, cfg.trace).list_spans(limit=limit, op=op, status=status, days=days)
    if not spans:
        console.print("[yellow]No trace records found yet. Run `wiki ingest` or `wiki query` first.[/yellow]")
        return

    table = Table(title=f"LLM Traces ({len(spans)} shown)")
    table.add_column("Span ID", style="cyan", no_wrap=True)
    table.add_column("Time", no_wrap=True)
    table.add_column("Op", no_wrap=True)
    table.add_column("Target", max_width=28, overflow="ellipsis")
    table.add_column("Model", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Latency", justify="right", no_wrap=True)
    table.add_column("Tokens (Hit%)", justify="right", no_wrap=True)
    table.add_column("Cost", justify="right", no_wrap=True)

    for sp in spans:
        st_color = "green" if sp.status == "ok" else ("yellow" if sp.status == "retry" else "red")
        att = f" #{sp.attempt}" if sp.attempt > 1 else ""
        table.add_row(
            sp.span_id[:11],
            sp.timestamp.replace("T", " ")[5:16],
            sp.op,
            escape(sp.target or "-"),
            sp.model,
            f"[{st_color}]{sp.status}{att}[/{st_color}]",
            f"{sp.latency_ms / 1000:.2f}s",
            f"{sp.total_tokens:,} ({sp.cache_hit_rate * 100:.0f}%)",
            f"¥{sp.est_cost_cny:.4f}",
        )
    console.print(table)


@trace_app.command("stats")
def trace_stats(
    days: Annotated[int, typer.Option("--days", "-d", help="Aggregate over the past N days.")] = 30,
    vault: VaultOpt = None,
) -> None:
    """Summarize total tokens, DeepSeek KV-Cache hit rate, latency, and estimated CNY cost."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    stats = TraceStore(vp, cfg.trace).compute_stats(days=days)
    if stats.total_calls == 0:
        console.print(f"[yellow]No traces recorded in the past {days} days.[/yellow]")
        return

    summary = Table(title=f"LLM Trace Stats (last {days} days)", show_header=False)
    summary.add_row("Total Calls", f"{stats.total_calls} (ok={stats.ok_calls}, retry={stats.retry_calls}, error={stats.error_calls})")
    summary.add_row("Total Tokens", f"{stats.total_tokens:,} (in={stats.total_prompt_tokens:,}, out={stats.total_completion_tokens:,})")
    summary.add_row(
        "KV-Cache Hit",
        f"{stats.avg_cache_hit_rate * 100:.1f}% (hit={stats.total_cache_hit_tokens:,}, miss={stats.total_cache_miss_tokens:,})",
    )
    summary.add_row("Latency", f"avg={stats.avg_latency_ms / 1000:.2f}s | p95={stats.p95_latency_ms / 1000:.2f}s")
    summary.add_row("Estimated Cost", f"¥{stats.total_cost_cny:.4f}")
    console.print(summary)

    if stats.by_op:
        op_tbl = Table(title="Breakdown by Operation")
        op_tbl.add_column("Op", style="cyan")
        op_tbl.add_column("Calls", justify="right")
        op_tbl.add_column("Tokens", justify="right")
        op_tbl.add_column("Cache Hit%", justify="right")
        op_tbl.add_column("Cost (¥)", justify="right")
        for op_name, b in sorted(stats.by_op.items()):
            hr = (b["cache_hit"] / b["prompt"] * 100) if b["prompt"] else 0.0
            op_tbl.add_row(op_name, str(b["calls"]), f"{b['tokens']:,}", f"{hr:.1f}%", f"¥{b['cost_cny']:.4f}")
        console.print(op_tbl)


@trace_app.command("show")
def trace_show(
    id_prefix: Annotated[str, typer.Argument(help="Span ID or Trace ID prefix (e.g. sp_a1b2).")],
    max_chars: Annotated[int, typer.Option("--max-chars", help="Max characters to print per section.")] = 2000,
    vault: VaultOpt = None,
) -> None:
    """Inspect full metadata, prompt, reasoning chain, and response for a specific trace span."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    store = TraceStore(vp, cfg.trace)
    span = store.find_span(id_prefix)
    if span is None:
        console.print(f"[red]No trace span matching `{id_prefix}`.[/red]")
        raise typer.Exit(1)

    blob = store.load_blob(span) or {}
    meta_lines = [
        f"Trace ID: {span.trace_id} | Span ID: {span.span_id}",
        f"Time: {span.timestamp} | Op: {span.op}/{span.stage} | Target: {span.target}",
        f"Model: {span.provider}/{span.model} | Attempt: {span.attempt} | Status: {span.status} | Latency: {span.latency_ms}ms",
        f"Tokens: total={span.total_tokens:,} (hit={span.cache_hit_tokens:,}, miss={span.cache_miss_tokens:,}, out={span.completion_tokens:,}) | Cost: ¥{span.est_cost_cny:.4f}",
    ]
    if span.output_pages:
        meta_lines.append("Output Pages: " + ", ".join(span.output_pages))
    if span.error:
        meta_lines.append(f"Error: {span.error}")
    console.print(Panel("\n".join(meta_lines), title=f"Span {span.span_id}"))

    if blob.get("user_prompt"):
        up = str(blob["user_prompt"])
        console.print(Panel(up[:max_chars] + ("\n…[truncated]" if len(up) > max_chars else ""), title="User Prompt"))
    if blob.get("reasoning_content"):
        rc = str(blob["reasoning_content"])
        console.print(Panel(rc[:max_chars] + ("\n…[truncated]" if len(rc) > max_chars else ""), title="Reasoning Content"))
    if blob.get("raw_response"):
        rr = str(blob["raw_response"])
        console.print(Panel(rr[:max_chars] + ("\n…[truncated]" if len(rr) > max_chars else ""), title="Raw Response"))


@trace_app.command("report")
def trace_report(
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max recent spans to embed in HTML dashboard.")] = 100,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Custom output HTML file path.")] = None,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open generated dashboard in browser.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Generate a single-file offline HTML Trace Replay Dashboard."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    store = TraceStore(vp, cfg.trace)
    html_path, count = generate_trace_dashboard(store, limit=limit, out_path=out)
    console.print(f"[green]Generated Trace Dashboard ({count} spans):[/green] `{html_path}`")
    if open_browser:
        webbrowser.open(html_path.as_uri())


@trace_app.command("prune")
def trace_prune(
    keep_days: Annotated[int, typer.Option("--keep-days", help="Delete compressed prompt/response blobs older than N days.")] = 30,
    vault: VaultOpt = None,
) -> None:
    """Prune old gzipped trace payload blobs while retaining lightweight JSONL metrics."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    deleted, freed = TraceStore(vp, cfg.trace).prune_blobs(keep_days=keep_days)
    console.print(f"[cyan]Pruned {deleted} blob files, freed {freed / 1024:.1f} KB (JSONL stats kept).[/cyan]")


@project_app.command("pull-ssh")
def project_pull_ssh(
    host: Annotated[str, typer.Argument(help="SSH host alias (e.g. my-dev-server).")],
    project: Annotated[str, typer.Option("--project", "-p", help="Project slug inside raw/projects/ and wiki/projects/.")],
    cwd_filter: Annotated[
        Optional[list[str]],
        typer.Option("--cwd-filter", "-f", help="Substring(s) matched against session CWD (repeatable; defaults to project name)."),
    ] = None,
    include_subagents: Annotated[bool, typer.Option("--include-subagents", help="Include Codex subagent worker sessions.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Slim Codex & Claude Code sessions read-only on a remote SSH host and pull into raw/projects/<project>/."""
    vp = _ensure_vault_exists(vault)
    filters = cwd_filter or [project]
    with console.status(f"Running read-only slimmer on `{host}` and pulling archive..."):
        summary = pull_remote_sessions_ssh(
            host=host,
            vault_path=vp,
            project_slug=project,
            cwd_filters=filters,
            include_subagents=include_subagents,
        )
    st = summary.stats
    raw_mb = (st.get("raw_bytes", 0) or 0) / (1024 * 1024)
    slim_mb = (st.get("slim_bytes", 0) or 0) / (1024 * 1024)
    console.print(
        Panel.fit(
            f"[green]Pulled slimmed sessions to:[/green] `{summary.project_raw_dir}`\n"
            f"Scanned: {st.get('scanned_files', 0)} files ({raw_mb:,.1f} MB) -> "
            f"[bold]{st.get('kept_sessions', 0)} main sessions[/bold] ({slim_mb:,.1f} MB)\n"
            f"Filtered: subagents={st.get('skipped_subagents', 0)}, other-cwd={st.get('skipped_cwd', 0)}, empty={st.get('skipped_empty', 0)}\n"
            f"Claude memory files: {len(st.get('claude_memory_files', []))}",
            title=f"wiki project pull-ssh ({project})",
        )
    )


@project_app.command("plan")
def project_plan(
    project: Annotated[str, typer.Argument(help="Project slug already pulled into raw/projects/<project>/.")],
    batch_size: Annotated[int, typer.Option("--batch-size", help="Sessions per Map LLM call.")] = 10,
    min_turns: Annotated[int, typer.Option("--min-turns", help="Minimum turns required to keep a session.")] = 2,
    min_chars: Annotated[int, typer.Option("--min-chars", help="Minimum characters required to keep a session.")] = 300,
    force_remap: Annotated[bool, typer.Option("--force-remap", help="Ignore cached session triage map.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Triage slimmed sessions and generate a human-reviewable `plan-<project>.yaml`."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    with console.status(f"Triaging sessions & clustering phases for `{project}` with {cfg.llm.model}..."):
        res = generate_project_plan(
            vp,
            cfg,
            project,
            batch_size=batch_size,
            min_turns=min_turns,
            min_chars=min_chars,
            force_remap=force_remap,
        )
    console.print(
        Panel.fit(
            f"[green]Generated reviewable plan:[/green] `{res.plan_path}`\n"
            f"Total sessions: {res.total_sessions} -> Kept: [bold]{res.included_sessions}[/bold] across "
            f"[bold]{res.phase_count} phases[/bold] | Skipped: {res.skipped_sessions}\n"
            f"Tokens used: {res.usage.total_tokens:,}\n\n"
            f"Review/edit `{res.plan_path.name}`, then run: `uv run wiki project compile {project}`",
            title=f"wiki project plan ({project})",
        )
    )


@project_app.command("compile")
def project_compile(
    project: Annotated[str, typer.Argument(help="Project slug with a reviewed `plan-<project>.yaml`.")],
    force: Annotated[bool, typer.Option("--force", help="Recompile all phases ignoring phase cache.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Compile a reviewed `plan-<project>.yaml` chronologically into `wiki/projects/<project>/`."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    with console.status(f"Compiling evolution phases for `{project}` with {cfg.llm.model}..."):
        res = compile_project_from_plan(vp, cfg, project, force=force)
    console.print(
        Panel.fit(
            f"[green]Project evolution compiled:[/green] `wiki/projects/{res.project_slug}/`\n"
            f"Phases: {res.phases_compiled} compiled ({res.phases_skipped} cached)\n"
            f"Decisions: {res.decisions_written} written ({res.decisions_superseded} superseded)\n"
            f"Experiments: {res.experiments_written} written\n"
            f"Overview: `{res.overview_rel_path}`\n"
            f"Timeline: `{res.timeline_rel_path}`\n"
            f"Tokens used: {res.usage.total_tokens:,}",
            title=f"wiki project compile ({project})",
        )
    )


@site_app.command("build")
def site_build(
    out: Annotated[
        Optional[Path],
        typer.Option("--out", "-o", help="Output directory (defaults to <vault>/.wiki/site)."),
    ] = None,
    trace_limit: Annotated[
        int,
        typer.Option("--trace-limit", "-n", help="Max recent LLM trace spans to embed (0 to omit traces)."),
    ] = 120,
    open_browser: Annotated[
        bool,
        typer.Option("--open/--no-open", help="Open generated Editorial Studio in browser."),
    ] = True,
    vault: VaultOpt = None,
) -> None:
    """Compile the vault's Wiki pages, Graph, Chronicle, and Traces into a self-contained static Editorial Studio site."""
    vp = _ensure_vault_exists(vault)
    index_html, page_cnt, span_cnt = build_editorial_site(
        vp,
        out_dir=out,
        trace_limit=trace_limit,
    )
    console.print(
        Panel.fit(
            f"[green]Editorial Research Studio built:[/green] `{index_html}`\n"
            f"Pages compiled: [bold]{page_cnt}[/bold] | Trace spans embedded: [bold]{span_cnt}[/bold]\n"
            f"Views: Knowledge Wiki · Radar & Inbox · Evolution Chronicle · Interactive Atlas · Trace Observatory",
            title="wiki site build",
        )
    )
    if open_browser:
        webbrowser.open(index_html.as_uri())


@site_app.command("serve")
def site_serve(
    port: Annotated[int, typer.Option("--port", "-p", help="Local HTTP port to serve on.")] = 8765,
    host: Annotated[str, typer.Option("--host", help="Bind address.")] = "127.0.0.1",
    out: Annotated[
        Optional[Path],
        typer.Option("--out", "-o", help="Output directory (defaults to <vault>/.wiki/site)."),
    ] = None,
    trace_limit: Annotated[
        int,
        typer.Option("--trace-limit", "-n", help="Max recent LLM trace spans to embed (0 to omit traces)."),
    ] = 120,
    open_browser: Annotated[
        bool,
        typer.Option("--open/--no-open", help="Open local URL in browser."),
    ] = True,
    wechat_listen: Annotated[
        bool,
        typer.Option("--wechat-listen/--no-wechat-listen", help="Enable background real-time WeChat ClawBot listener when logged in."),
    ] = True,
    vault: VaultOpt = None,
) -> None:
    """Build the Editorial Research Studio site and serve it with local interactive Radar/Inbox actions."""
    vp = _ensure_vault_exists(vault)
    index_html, page_cnt, span_cnt = build_editorial_site(
        vp,
        out_dir=out,
        trace_limit=trace_limit,
    )
    site_dir = index_html.parent
    url = f"http://{host}:{port}"
    httpd = create_studio_server(
        vp,
        site_dir,
        host=host,
        port=port,
        trace_limit=trace_limit,
        wechat_listen=wechat_listen,
    )
    wechat_active = wechat_listen and (load_wechat_session(vp) is not None)
    wechat_line = "\n[green]WeChat ClawBot real-time listener active[/green] (instant replies & live Radar sync)." if wechat_active else ""
    console.print(
        Panel.fit(
            f"[green]Serving Editorial Research Studio at:[/green] [bold]{url}[/bold]\n"
            f"Directory: `{site_dir}` ({page_cnt} pages, {span_cnt} trace spans)\n"
            f"Interactive API enabled on local loopback (Radar fetch / Promote / Inbox add).{wechat_line}\n"
            f"Press [bold]Ctrl+C[/bold] to stop.",
            title="wiki site serve",
        )
    )
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped local site server.[/yellow]")
    finally:
        httpd.server_close()


@radar_app.command("init")
def radar_init(
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing radar.toml.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Create <vault>/radar.toml with default AI Infra, Agentic RL, tech blog, and AI news feeds."""
    vp = _ensure_vault_exists(vault)
    cfg_path = init_radar_config(vp, force=force)
    console.print(
        Panel.fit(
            f"[green]Radar config ready:[/green] `{cfg_path}`\n"
            f"Edit topics, feeds, GitHub releases, or focus_prompt anytime, then run `uv run wiki radar fetch`.",
            title="wiki radar init",
        )
    )


@radar_app.command("fetch")
def radar_fetch(
    digest_date: Annotated[
        Optional[str],
        typer.Option("--date", help="Digest date YYYY-MM-DD (defaults to today)."),
    ] = None,
    use_llm: Annotated[
        bool,
        typer.Option("--llm/--no-llm", help="Score and summarize items with configured LLM."),
    ] = True,
    force: Annotated[
        bool,
        typer.Option("--force", help="Re-fetch items even if already seen in previous digests."),
    ] = False,
    rebuild_site: Annotated[
        bool,
        typer.Option("--rebuild-site/--no-rebuild-site", help="Refresh Editorial Studio site data after fetch."),
    ] = True,
    pull_gdoc: Annotated[
        bool,
        typer.Option("--pull-gdoc/--no-pull-gdoc", help="Also pull configured Google Docs inbox if set in radar.toml."),
    ] = True,
    pull_wechat: Annotated[
        bool,
        typer.Option("--pull-wechat/--no-pull-wechat", help="Also pull unread WeChat ClawBot forwards if logged in."),
    ] = True,
    vault: VaultOpt = None,
) -> None:
    """Fetch daily AI Infra, Agentic RL, tech news & papers, triage with LLM, and build today's candidate digest."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    init_radar_config(vp, force=False)

    with console.status("Fetching configured radar feeds and triaging candidates..."):
        res = fetch_daily_radar(vp, cfg, digest_date=digest_date, use_llm=use_llm, force=force)

    extra_msgs = []
    if pull_gdoc and load_radar_config(vp).gdocs_inbox_id.strip():
        try:
            with console.status("Syncing configured Google Docs inbox..."):
                _, g_added, g_skipped = pull_gdocs_inbox(vp, cfg, use_llm=use_llm)
            extra_msgs.append(f"Google Docs inbox: [green]+{len(g_added)} new[/green] ({g_skipped} already seen)")
        except Exception as exc:
            extra_msgs.append(f"[yellow]Google Docs sync skipped:[/yellow] {escape(str(exc)[:140])}")

    if pull_wechat and load_wechat_session(vp) is not None:
        try:
            with console.status("Syncing WeChat ClawBot forwards..."):
                w_sum = sync_wechat_messages(vp, cfg, use_llm=use_llm)
            extra_msgs.append(
                f"WeChat ClawBot: [green]+{len(w_sum.queued_items)} new[/green] ({w_sum.skipped_duplicates} already seen)"
            )
        except Exception as exc:
            extra_msgs.append(f"[yellow]WeChat sync skipped:[/yellow] {escape(str(exc)[:140])}")

    extra_block = ("\n" + "\n".join(extra_msgs)) if extra_msgs else ""

    ok_sources = sum(1 for s in res.source_stats if s.ok)
    failed_sources = [s for s in res.source_stats if not s.ok]
    tok_info = f" | LLM tokens: {res.usage.total_tokens:,}" if res.usage.total_tokens else ""
    console.print(
        Panel.fit(
            f"Date: [bold]{res.digest_date}[/bold] | New candidates: [green bold]{len(res.new_items)}[/green bold] "
            f"| Duplicates skipped: {res.skipped_duplicates}{tok_info}\n"
            f"Sources succeeded: [bold]{ok_sources}/{len(res.source_stats)}[/bold]\n"
            f"Markdown checklist: `{res.markdown_path}`{extra_block}",
            title="wiki radar fetch",
        )
    )
    if failed_sources:
        for fs in failed_sources[:6]:
            console.print(f"[dim]  source skipped ({escape(fs.name)}): {escape(fs.error)}[/dim]")

    if res.new_items:
        table = Table(title=f"Top Candidates ({res.digest_date})")
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Score", justify="right", no_wrap=True)
        table.add_column("Category", style="magenta", no_wrap=True)
        table.add_column("Title & Summary")
        for it in res.new_items[:15]:
            score_str = f"{it.score:.1f}" if it.score > 0 else "-"
            summary_part = f"\n[dim]{escape(it.summary_zh)}[/dim]" if it.summary_zh else ""
            table.add_row(it.id, score_str, it.category, f"{escape(it.title)}{summary_part}")
        console.print(table)

    if rebuild_site:
        build_editorial_site(vp)
        console.print("[dim]Refreshed Editorial Studio site data (`wiki site serve` to review in browser).[/dim]")


@radar_app.command("list")
def radar_list(
    digest_date: Annotated[Optional[str], typer.Option("--date", help="Filter to a single YYYY-MM-DD digest.")] = None,
    days: Annotated[int, typer.Option("--days", "-d", help="How many recent digest files to scan.")] = 7,
    status: Annotated[str, typer.Option("--status", "-s", help="pending | ingested | dismissed | error | all")] = "pending",
    category: Annotated[str, typer.Option("--category", "-c", help="Category filter or 'all'.")] = "all",
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max rows to display.")] = 30,
    vault: VaultOpt = None,
) -> None:
    """List pending or historical Radar & Inbox candidate items."""
    vp = _ensure_vault_exists(vault)
    store = RadarStore(vp)
    items = store.list_items(digest_date=digest_date, days=days, status=status, category=category)
    if not items:
        console.print("[yellow]No matching radar/inbox items found.[/yellow]")
        return

    table = Table(title=f"Radar & Inbox Queue ({len(items[:limit])}/{len(items)})")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Date", no_wrap=True)
    table.add_column("Score", justify="right", no_wrap=True)
    table.add_column("Cat/Origin", style="magenta", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Title")
    for it in items[:limit]:
        cat_label = f"{it.category}" if it.origin == "radar" else f"{it.origin}:{it.category}"
        table.add_row(
            it.id,
            it.date,
            f"{it.score:.1f}" if it.score > 0 else "-",
            cat_label,
            it.status,
            escape(it.title),
        )
    console.print(table)


@radar_app.command("promote")
def radar_promote(
    ids: Annotated[Optional[list[str]], typer.Argument(help="Radar item ID(s) to compile (e.g. rd_abc123).")] = None,
    from_md: Annotated[
        Optional[Path],
        typer.Option("--from-md", help="Read checked `- [x]` item IDs from a digest Markdown file."),
    ] = None,
    min_score: Annotated[
        Optional[float],
        typer.Option("--min-score", help="Promote all pending items with score >= threshold."),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Force recompile even if raw SHA-256 unchanged.")] = False,
    rebuild_site: Annotated[
        bool,
        typer.Option("--rebuild-site/--no-rebuild-site", help="Refresh Editorial Studio after compilation."),
    ] = True,
    vault: VaultOpt = None,
) -> None:
    """Fetch first-hand sources for selected Radar/Inbox items and compile them into formal wiki/ pages."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    target_ids: list[str] = list(ids or [])

    if from_md is not None:
        md_path = from_md if from_md.is_absolute() else (vp / from_md)
        if not md_path.is_file():
            console.print(f"[red]Digest Markdown not found:[/red] `{md_path}`")
            raise typer.Exit(1)
        target_ids.extend(parse_checked_ids_from_markdown(md_path))

    if min_score is not None:
        store = RadarStore(vp)
        for it in store.list_items(days=7, status="pending"):
            if it.score >= min_score:
                target_ids.append(it.id)

    target_ids = list(dict.fromkeys(i.strip() for i in target_ids if i.strip()))
    if not target_ids:
        console.print("[yellow]No item IDs specified. Pass IDs, `--from-md`, or `--min-score`.[/yellow]")
        raise typer.Exit(1)

    with console.status(f"Promoting & compiling {len(target_ids)} selected item(s)..."):
        outcomes = promote_radar_items(vp, cfg, target_ids, force=force)

    for o in outcomes:
        if o.ok:
            console.print(
                f"[green]Compiled[/green] `{o.item_id}` {escape(o.title)} -> `{escape(o.ingested_page)}`"
            )
        else:
            console.print(f"[red]Failed[/red] `{o.item_id}` {escape(o.title)}: {escape(o.error)}")

    if rebuild_site:
        build_editorial_site(vp)


@radar_app.command("dismiss")
def radar_dismiss(
    ids: Annotated[list[str], typer.Argument(help="Radar item ID(s) to mark dismissed.")],
    vault: VaultOpt = None,
) -> None:
    """Dismiss unwanted Radar/Inbox candidate items."""
    vp = _ensure_vault_exists(vault)
    store = RadarStore(vp)
    cnt = 0
    for iid in ids:
        found = store.find_item(iid)
        if found:
            d_date, item = found
            item.status = "dismissed"
            store.update_item(d_date, item)
            cnt += 1
    console.print(f"[green]Dismissed {cnt} item(s).[/green]")


@inbox_app.command("add")
def inbox_add(
    text_or_url: Annotated[
        Optional[str],
        typer.Argument(help="URL, WeChat article excerpt, or screenshot notes (optional if --file/--image is set)."),
    ] = None,
    file: Annotated[Optional[Path], typer.Option("--file", "-f", help="Read capture text from a local file.")] = None,
    image: Annotated[
        Optional[Path],
        typer.Option("--image", "-i", help="Analyze a local screenshot via vision model (default: deepseek-flash)."),
    ] = None,
    title: Annotated[str, typer.Option("--title", "-t", help="Optional title hint.")] = "",
    origin: Annotated[str, typer.Option("--origin", help="inbox | gdocs | chat")] = "inbox",
    compile_now: Annotated[
        bool,
        typer.Option("--compile/--no-compile", help="Immediately compile into wiki/ instead of queuing."),
    ] = False,
    use_llm: Annotated[
        bool,
        typer.Option("--llm/--no-llm", help="Use LLM clue extraction when resolving secondary text."),
    ] = True,
    vault: VaultOpt = None,
) -> None:
    """Resolve primary source (arXiv/GitHub/blog) from a URL, WeChat excerpt, screenshot, or note."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)

    payload_text = (text_or_url or "").strip()
    if file is not None:
        payload_text = file.expanduser().resolve().read_text(encoding="utf-8", errors="replace").strip()
        if not title:
            title = file.stem
    if image is not None:
        img_path = image.expanduser().resolve()
        if not img_path.is_file():
            console.print(f"[red]Image not found:[/red] `{img_path}`")
            raise typer.Exit(1)
        with console.status(f"Analyzing screenshot `{img_path.name}` with {cfg.llm.vision_model}..."):
            vres = analyze_image_with_vision(img_path, cfg, caption=payload_text, vault_path=vp)
        payload_text = (f"{payload_text}\n\n" if payload_text else "") + vres.extracted_markdown
    if not payload_text:
        console.print("[red]Provide text/URL, `--file`, or `--image`.[/red]")
        raise typer.Exit(1)

    norm_origin = origin if origin in {"inbox", "gdocs", "chat"} else "inbox"
    with console.status("Resolving primary source & staging inbox item..."):
        item, outcome = stage_inbox_item(
            vp,
            cfg,
            text_or_url=payload_text,
            title=title,
            origin=norm_origin,  # type: ignore[arg-type]
            compile_now=compile_now,
            use_llm=use_llm,
        )

    build_editorial_site(vp)
    lines = [
        f"ID: [cyan]{item.id}[/cyan] | Title: [bold]{escape(item.title)}[/bold]",
        f"Primary URL: {escape(item.primary_url or '(note only)')}",
    ]
    if item.summary_zh:
        lines.append(f"Summary: {escape(item.summary_zh)}")
    if outcome:
        if outcome.ok:
            lines.append(f"[green]Compiled -> `{escape(outcome.ingested_page)}`[/green]")
        else:
            lines.append(f"[red]Compile error: {escape(outcome.error)}[/red]")
    else:
        lines.append("Status: [yellow]pending review[/yellow] (run `wiki radar promote` or review in `wiki site serve`)")
    console.print(Panel.fit("\n".join(lines), title="wiki inbox add"))


@inbox_app.command("scan")
def inbox_scan(
    compile_now: Annotated[
        bool,
        typer.Option("--compile/--no-compile", help="Immediately compile discovered items."),
    ] = False,
    use_llm: Annotated[bool, typer.Option("--llm/--no-llm", help="Use LLM clue extraction.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Scan <vault>/inbox/drops/ for new PDFs, Markdown/text notes, and urls.txt."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    with console.status("Scanning inbox/drops/ and resolving new items..."):
        added, skipped = scan_inbox_drops(vp, cfg, compile_now=compile_now, use_llm=use_llm)
    if added:
        build_editorial_site(vp)
    console.print(
        f"[green]Inbox scan finished:[/green] {len(added)} new item(s) added, {skipped} unchanged skipped."
    )
    for it in added:
        console.print(f"  - `{it.id}` {escape(it.title)} -> {escape(it.primary_url or it.raw_rel_path)}")


@inbox_app.command("import-gdoc-md")
def inbox_import_gdoc_md(
    md_file: Annotated[Path, typer.Argument(help="Exported Markdown file from your Google Docs inbox.")],
    title: Annotated[str, typer.Option("--title", "-t", help="Source label for imported items.")] = "Google Docs Inbox",
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Compile immediately.")] = False,
    use_llm: Annotated[bool, typer.Option("--llm/--no-llm", help="Use LLM clue extraction.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Parse new entries from an exported Google Docs inbox Markdown file with deduplication."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    p = md_file.expanduser().resolve()
    if not p.is_file():
        console.print(f"[red]File not found:[/red] `{p}`")
        raise typer.Exit(1)
    content = p.read_text(encoding="utf-8", errors="replace")
    with console.status("Importing new Google Docs inbox entries & resolving primary sources..."):
        added, skipped = import_gdocs_inbox_markdown(
            vp,
            cfg,
            content,
            doc_title=title,
            compile_now=compile_now,
            use_llm=use_llm,
        )
    if added:
        build_editorial_site(vp)
    console.print(
        f"[green]Google Docs inbox synced:[/green] {len(added)} new item(s) queued, {skipped} already seen."
    )
    for it in added:
        console.print(f"  - `{it.id}` {escape(it.title)} ({escape(it.primary_url or 'note')})")


@inbox_app.command("pull-gdoc")
def inbox_pull_gdoc(
    doc_url_or_id: Annotated[
        Optional[str],
        typer.Argument(help="Google Docs URL or Document ID (omit after first run if saved in radar.toml)."),
    ] = None,
    save: Annotated[
        bool,
        typer.Option("--save", help="Persist this Google Docs ID into <vault>/radar.toml for future one-click sync."),
    ] = False,
    title: Annotated[str, typer.Option("--title", "-t", help="Source label for imported items.")] = "Google Docs Inbox",
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Compile immediately.")] = False,
    use_llm: Annotated[bool, typer.Option("--llm/--no-llm", help="Use LLM clue extraction.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Pull new entries directly from a Google Doc inbox via HTTPS/proxy (no TUN or external plugin needed)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    try:
        with console.status("Pulling Google Docs inbox & resolving primary sources..."):
            doc_id, added, skipped = pull_gdocs_inbox(
                vp,
                cfg,
                doc_url_or_id=doc_url_or_id or "",
                doc_title=title,
                save_to_config=save,
                compile_now=compile_now,
                use_llm=use_llm,
            )
    except Exception as exc:
        console.print(f"[red]Google Docs sync failed:[/red] {escape(str(exc))}")
        raise typer.Exit(1)

    if added:
        build_editorial_site(vp)
    console.print(
        Panel.fit(
            f"Doc ID: [cyan]{doc_id}[/cyan]\n"
            f"New items queued: [green bold]{len(added)}[/green bold] | Already seen skipped: {skipped}\n"
            f"Review & compile in browser: `uv run wiki site serve` -> **Radar** tab",
            title="wiki inbox pull-gdoc",
        )
    )
    for it in added:
        console.print(f"  - `{it.id}` {escape(it.title)} ({escape(it.primary_url or 'note')})")


@wechat_app.command("status")
def wechat_status(vault: VaultOpt = None) -> None:
    """Check whether WeChat ClawBot (iLink) is currently linked to this vault."""
    vp = _ensure_vault_exists(vault)
    sess = load_wechat_session(vp)
    if sess is None:
        console.print("[yellow]WeChat ClawBot is not linked yet.[/yellow] Run `uv run wiki wechat login` to scan QR.")
        return
    console.print(
        Panel.fit(
            f"Status: [green bold]Linked[/green bold]\n"
            f"Bot ID: `{sess.ilink_bot_id or '(unknown)'}`\n"
            f"Base URL: `{sess.baseurl}`\n"
            f"Allowed sender(s): {len(sess.allowed_user_ids)} | Processed messages: {len(sess.seen_message_ids)}\n"
            f"Updated: {sess.updated_at or '-'}",
            title="wiki wechat status",
        )
    )


@wechat_app.command("login")
def wechat_login(
    open_browser: Annotated[
        bool,
        typer.Option("--open/--no-open", help="Open local QR code page in browser for phone scanning."),
    ] = True,
    timeout_seconds: Annotated[
        int,
        typer.Option("--timeout", help="Max seconds to wait for QR scan confirmation."),
    ] = 240,
    vault: VaultOpt = None,
) -> None:
    """Generate an official WeChat ClawBot QR code and bind this vault after phone scan."""
    vp = _ensure_vault_exists(vault)
    client = WeChatILinkClient()
    qr_data = client.request_login_qr()
    qr_token = str(qr_data.get("qrcode") or "").strip()
    qr_content = str(qr_data.get("qrcode_img_content") or "").strip()
    baseurl = str(qr_data.get("baseurl") or client.base_url).strip()
    if not qr_token or not qr_content:
        console.print(f"[red]Unexpected QR response from WeChat iLink:[/red] {escape(str(qr_data))}")
        raise typer.Exit(1)

    qr_png, qr_html = render_qr_login_assets(vp, qr_content)
    console.print(
        Panel.fit(
            f"[bold]请用手机微信「我 → 设置 → 插件 → 微信 ClawBot → 开始扫一扫」扫描二维码[/bold]\n"
            f"二维码图片：`{qr_png}`\n"
            f"离线网页：`{qr_html}`\n"
            f"二维码内容：{escape(qr_content)}",
            title="wiki wechat login",
        )
    )
    if open_browser:
        import os as _os

        if hasattr(_os, "startfile"):
            _os.startfile(str(qr_png))  # type: ignore[attr-defined]
        else:
            webbrowser.open(qr_html.as_uri())

    import sys as _sys
    import time as _time

    deadline = _time.monotonic() + max(30, timeout_seconds)
    last_state = ""
    poll_base_url = client.base_url
    pending_verify_code = ""
    while _time.monotonic() < deadline:
        try:
            st = client.poll_login_status(
                qr_token,
                verify_code=pending_verify_code,
                base_url=poll_base_url,
                timeout=35.0,
            )
        except Exception:
            continue
        status = str(st.get("status") or "").lower()
        if status and status != last_state:
            console.print(f"[cyan]QR status:[/cyan] {status}")
            last_state = status
        if status == "scaned_but_redirect":
            rhost = str(st.get("redirect_host") or "").strip()
            if rhost:
                poll_base_url = f"https://{rhost}"
                console.print(f"[dim]Switched IDC polling host -> {rhost}[/dim]")
            continue
        if status == "scaned":
            pending_verify_code = ""
            continue
        if status == "need_verifycode":
            console.print("[yellow bold]NEED_VERIFYCODE: 请输入手机微信上显示的数字验证码并回车：[/yellow bold]")
            _sys.stdout.flush()
            code_line = _sys.stdin.readline().strip()
            pending_verify_code = code_line
            continue
        if status == "confirmed":
            bot_token = str(st.get("bot_token") or "").strip()
            if not bot_token:
                console.print(f"[red]Confirmed but missing bot_token:[/red] {escape(str(st))}")
                raise typer.Exit(1)
            session = WeChatSession(
                bot_token=bot_token,
                ilink_bot_id=str(st.get("ilink_bot_id") or ""),
                ilink_user_id=str(st.get("ilink_user_id") or ""),
                baseurl=str(st.get("baseurl") or poll_base_url or baseurl),
            )
            saved = save_wechat_session(vp, session)
            console.print(
                Panel.fit(
                    f"[green bold]WeChat ClawBot 绑定成功！[/green bold]\n"
                    f"Session saved locally: `{saved}` (gitignored)\n"
                    f"现在可在微信「微信 ClawBot」对话里转发文章、链接或截图，然后运行 `wiki wechat sync` 或 `wiki wechat listen`。",
                    title="wiki wechat login",
                )
            )
            return
        if status in {"expired", "verify_code_blocked"}:
            console.print(f"[red]Login stopped ({status}). Run `uv run wiki wechat login` again.[/red]")
            raise typer.Exit(1)

    console.print("[yellow]Timed out waiting for QR scan confirmation.[/yellow]")
    raise typer.Exit(1)


@wechat_app.command("sync")
def wechat_sync(
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Compile all synced forwards immediately.")] = False,
    reply: Annotated[bool, typer.Option("--reply/--no-reply", help="Send confirmation reply back in WeChat.")] = True,
    use_llm: Annotated[bool, typer.Option("--llm/--no-llm", help="Use LLM clue extraction & vision OCR.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Pull unread / offline messages from WeChat ClawBot, analyze screenshots via deepseek-flash, and queue."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    try:
        with console.status("Syncing unread messages from WeChat ClawBot..."):
            summary = sync_wechat_messages(
                vp,
                cfg,
                auto_compile=compile_now,
                send_reply=reply,
                use_llm=use_llm,
            )
    except Exception as exc:
        console.print(f"[red]WeChat sync failed:[/red] {escape(str(exc))}")
        raise typer.Exit(1)

    if summary.queued_items:
        build_editorial_site(vp)
    console.print(
        Panel.fit(
            f"Fetched messages: [bold]{summary.fetched_messages}[/bold] | "
            f"New items queued: [green bold]{len(summary.queued_items)}[/green bold] | "
            f"Auto-compiled: {summary.compiled_count} | Duplicates skipped: {summary.skipped_duplicates}",
            title="wiki wechat sync",
        )
    )
    for it in summary.queued_items:
        console.print(f"  - `{it.id}` {escape(it.title)} ({escape(it.primary_url or 'note')})")
    for err in summary.errors:
        console.print(f"  [red]error:[/red] {escape(err)}")


@wechat_app.command("listen")
def wechat_listen(
    compile_now: Annotated[bool, typer.Option("--compile/--no-compile", help="Auto-compile every forwarded item.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Run real-time long-polling listener for WeChat ClawBot forwards (Ctrl+C to stop)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    console.print(
        Panel.fit(
            "[green]WeChat ClawBot 实时监听已启动[/green]\n"
            "现在直接在微信里给「微信 ClawBot」转发公众号文章、链接或截图，系统会自动识图溯源并回复确认。\n"
            "消息中附带 `#编译` 可直接编译入正式 Wiki。按 [bold]Ctrl+C[/bold] 退出。",
            title="wiki wechat listen",
        )
    )
    try:
        listen_wechat_forever(
            vp,
            cfg,
            auto_compile=compile_now,
            on_event=lambda msg: console.print(f"[dim]{escape(msg)}[/dim]"),
            on_item_processed=lambda it, ok: (
                build_editorial_site(vp),
                console.print(
                    f"[green]{'Compiled' if ok else 'Queued'}[/green] `{it.id}` {escape(it.title)} -> {escape(it.primary_url or 'note')}"
                ),
            ),
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped WeChat listener.[/yellow]")


@domains_app.command("list")
def domains_list(vault: VaultOpt = None) -> None:
    """Show configured domains and page counts across the vault."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    pages = list_wiki_pages(vp)
    counts: dict[str, int] = {}
    for p in pages:
        dom = p.frontmatter.domain or "general"
        counts[dom] = counts.get(dom, 0) + 1

    table = Table(title="Configured Knowledge Domains")
    table.add_column("Domain ID", style="bold cyan")
    table.add_column("Label")
    table.add_column("Pages", justify="right")
    table.add_column("Description", style="dim")
    for d in cfg.vault.domains:
        table.add_row(d.id, d.label, str(counts.get(d.id, 0)), d.description)
    console.print(table)


@domains_app.command("backfill")
def domains_backfill(
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Re-classify pages that already have a non-general domain.")] = False,
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site after backfill.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Deterministically assign domain tags to existing wiki pages (0 LLM tokens)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    counts = backfill_vault_domains(vp, cfg, overwrite=overwrite)
    updated = counts.pop("_updated", 0)
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    console.print(f"[green]Domain backfill complete[/green] (updated {updated} files, 0 LLM tokens): {summary}")
    if rebuild_site:
        build_editorial_site(vp)
        console.print("[dim]Rebuilt Editorial Studio site.[/dim]")


@concept_app.command("create")
def concept_create(
    topic: Annotated[str, typer.Argument(help="Concept name to author (e.g. 'Colocation 放置策略' or 'PagedAttention').")],
    slug: Annotated[Optional[str], typer.Option("--slug", "-s", help="Explicit filename slug (optional).")] = None,
    domain: Annotated[Optional[str], typer.Option("--domain", "-d", help="Target domain ID (ai-infra / agentic-rl / agent-memory / general).")] = None,
    notes: Annotated[str, typer.Option("--notes", "-n", help="Optional focus questions or angle.")] = "",
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site after writing.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Author a standalone 7-section Concept Encyclopedia entry grounded in your vault."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    res = author_concept_page(vp, cfg, topic, slug=slug, domain=domain, notes=notes)
    action = "Rewrote" if res.rewritten else "Created"
    console.print(
        Panel.fit(
            f"[green]{action} concept encyclopedia page[/green]: `{res.rel_path}`\n"
            f"Title: {escape(res.title)} | Domain: `{res.domain}`\n"
            f"Grounded in {len(res.grounded_pages)} vault pages | Tokens: {res.usage.total_tokens:,}",
            title="wiki concept create",
        )
    )
    if rebuild_site:
        build_editorial_site(vp)


@concept_app.command("rewrite")
def concept_rewrite(
    slug: Annotated[str, typer.Argument(help="Existing concept slug (without .md) to rewrite with the encyclopedia template.")],
    domain: Annotated[Optional[str], typer.Option("--domain", "-d", help="Optional updated domain ID.")] = None,
    notes: Annotated[str, typer.Option("--notes", "-n", help="Optional extra guidance.")] = "",
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site after rewriting.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Upgrade an existing concept stub into a deep, standalone Concept Encyclopedia entry."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    res = author_concept_page(vp, cfg, slug, slug=slug, domain=domain, notes=notes)
    console.print(
        f"[green]Rewrote[/green] `{res.rel_path}` ({escape(res.title)}, domain=`{res.domain}`, "
        f"{len(res.grounded_pages)} vault refs, {res.usage.total_tokens:,} tokens)"
    )
    if rebuild_site:
        build_editorial_site(vp)


@concept_app.command("candidates")
def concept_candidates(
    min_mentions: Annotated[int, typer.Option("--min", "-m", help="Minimum distinct source pages mentioning the term.")] = 2,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max candidates to show.")] = 15,
    vault: VaultOpt = None,
) -> None:
    """List recurring tags / missing wikilinks worth promoting to dedicated Concept Encyclopedia pages (0 LLM tokens)."""
    vp = _ensure_vault_exists(vault)
    cands = suggest_concept_candidates(vp, min_mentions=min_mentions, limit=limit)
    if not cands:
        console.print("[dim]No recurring unbuilt concept candidates found.[/dim]")
        return
    table = Table(title=f"Concept Candidates (min mentions >= {min_mentions})")
    table.add_column("Term", style="bold cyan")
    table.add_column("Suggested Slug")
    table.add_column("Kind")
    table.add_column("Pages", justify="right")
    table.add_column("Sample Pages", style="dim")
    for c in cands:
        table.add_row(c.term, c.suggested_slug, c.kind, str(c.mention_count), ", ".join(c.sample_pages[:3]))
    console.print(table)


@concept_app.command("archive")
def concept_archive(
    slug: Annotated[str, typer.Argument(help="Concept slug (without .md) to remove or merge.")],
    merge_into: Annotated[Optional[str], typer.Option("--merge-into", "-m", help="Target concept slug to absorb links & sources.")] = None,
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site after cleanup.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Cleanly remove or merge a noisy concept page while keeping zero broken wikilinks."""
    vp = _ensure_vault_exists(vault)
    res = archive_or_merge_concept(vp, slug, merge_into=merge_into)
    msg = (
        f"Merged `{res.removed_slug}` -> `{res.merged_into}`"
        if res.merged_into
        else f"Archived `{res.removed_slug}` (demoted links to plain text)"
    )
    console.print(f"[green]{msg}[/green] | Updated {len(res.rewritten_files)} referencing pages.")
    if rebuild_site:
        build_editorial_site(vp)


@media_app.command("backfill")
def media_backfill(
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Re-extract figures even for pages that already have one.")] = False,
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site after extraction.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Backfill 1 representative architecture figure for existing paper/source pages (0 LLM tokens)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    z_storage = (Path(cfg.zotero.data_dir) / "storage") if cfg.zotero.data_dir else None
    results = backfill_vault_figures(vp, zotero_storage_dir=z_storage, overwrite=overwrite)
    ok_cnt = sum(1 for r in results if r["ok"])
    for r in results:
        if r["ok"]:
            console.print(f"[green]Extracted[/green] `{r['slug']}` -> `{r['hero_image']}` ({r['source']}, {r['size']})")
        else:
            console.print(f"[dim]Skipped[/dim] `{r['slug']}` (no suitable figure found)")
    console.print(f"[bold]Backfill complete:[/bold] {ok_cnt}/{len(results)} page(s) updated.")
    if ok_cnt > 0 and rebuild_site:
        build_editorial_site(vp)


@sync_app.command("setup")
def sync_setup(
    remote_url: Annotated[Optional[str], typer.Option("--remote-url", "-u", help="Private GitHub repository URL (HTTPS or SSH).")] = None,
    remote: Annotated[str, typer.Option("--remote", help="Git remote name.")] = "origin",
    branch: Annotated[str, typer.Option("--branch", "-b", help="Git branch name.")] = "main",
    poll_interval: Annotated[int, typer.Option("--poll-interval", help="Background pull interval in seconds.")] = 120,
    auto_compile: Annotated[bool, typer.Option("--auto-compile/--no-auto-compile", help="Auto-compile new inbox/drops files pulled from GitHub.")] = False,
    include_raw: Annotated[bool, typer.Option("--include-raw/--no-include-raw", help="Also track raw/ folder (default: False to keep cloud repo lean).")] = False,
    vault: VaultOpt = None,
) -> None:
    """Initialize safe private GitHub sync in your vault (hardens .gitignore & writes Muse guide README)."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    info = setup_vault_git_sync(
        vp,
        cfg,
        remote_url=remote_url,
        remote_name=remote,
        branch=branch,
        poll_interval_seconds=poll_interval,
        auto_compile_drops=auto_compile,
        include_raw=include_raw,
        enable=None,
    )
    console.print(
        Panel.fit(
            f"[green]Vault Git Sync configured[/green]\n"
            f"Remote: `{info['remote']}` -> `{info['remote_url'] or '(not set yet — pass --remote-url)'}`\n"
            f"Branch: `{info['branch']}` | Poll: {poll_interval}s | Auto-compile drops: {auto_compile} | Include raw/: {include_raw}\n"
            f"Muse Guide written: `{info['readme_path']}`\n"
            f"Protected in `.gitignore`: `.env`, `.wiki/`, `radar.toml`" + (", `raw/`" if not include_raw else ""),
            title="wiki sync setup",
        )
    )


@sync_app.command("status")
def sync_status(vault: VaultOpt = None) -> None:
    """Show private GitHub sync status for the vault."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    st = get_vault_git_status(vp, cfg)
    console.print(
        Panel.fit(
            f"Enabled: [bold]{st['enabled']}[/bold] | Git repo: {st['is_git_repo']}\n"
            f"Remote: `{st['remote']}` -> `{st['remote_url'] or '(none)'}` (branch `{st['branch']}`)\n"
            f"Uncommitted files: {st['dirty_files']} | Poll interval: {st['poll_interval_seconds']}s | Auto-compile drops: {st['auto_compile_drops']}",
            title="wiki sync status",
        )
    )


@sync_app.command("now")
def sync_now(
    pull: Annotated[bool, typer.Option("--pull/--no-pull", help="Fetch and pull remote changes first.")] = True,
    push: Annotated[bool, typer.Option("--push/--no-push", help="Commit and push local changes.")] = True,
    rebuild_site: Annotated[bool, typer.Option("--site/--no-site", help="Rebuild Editorial Studio site if new drops arrived.")] = True,
    vault: VaultOpt = None,
) -> None:
    """Run one immediate pull -> scan inbox/drops -> push sync cycle with your private GitHub repo."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    res = sync_vault_git(vp, cfg, pull=pull, push=push, scan_drops=True)
    if res.ok:
        console.print(f"[green]{escape(res.message)}[/green]")
        if rebuild_site and (res.pulled_commits > 0 or res.drops_added > 0):
            build_editorial_site(vp)
    else:
        console.print(f"[red]Sync failed:[/red] {escape(res.error)}")
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
