"""Typer CLI entry point for llm-wiki."""

from __future__ import annotations

import functools
import http.server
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
from llm_wiki.compiler import compile_raw_file, normalize_input_to_raw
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
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.mcp_server import run_mcp_stdio
from llm_wiki.pack import build_context_pack
from llm_wiki.project_compiler import compile_project_from_plan, generate_project_plan
from llm_wiki.query import answer_query, run_llm_semantic_lint
from llm_wiki.site_builder import build_editorial_site
from llm_wiki.store import StateLedger, WikiStore
from llm_wiki.trace_report import generate_trace_dashboard
from llm_wiki.tracing import TraceStore
from llm_wiki.vault import (
    init_vault,
    list_raw_files,
    list_wiki_pages,
    rebuild_index_md,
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
site_app = typer.Typer(help="Build or preview the Editorial Research Studio static frontend (Wiki + Graph + Traces).")
app.add_typer(site_app, name="site")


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
    save: Annotated[bool, typer.Option("--save", help="Save the synthesis back into wiki/synthesis/.")] = False,
    vault: VaultOpt = None,
) -> None:
    """Query your LLM Wiki with Index-First routing + local search complement."""
    vp = _ensure_vault_exists(vault)
    cfg = load_config(vp)
    with console.status(f"Routing & synthesizing with {cfg.llm.model}..."):
        res = answer_query(vp, cfg, question, max_pages=max_pages, save=save, fast=fast)

    pages_list = ", ".join(escape(f"[[{p.slug}]]") for p in res.pages_used)
    console.print(
        Panel(
            Markdown(res.answer),
            title=f"Answer [{res.route_mode}] ({len(res.pages_used)} pages: {pages_list})",
        )
    )
    if res.usage.total_tokens:
        console.print(f"[dim]Tokens used: {res.usage.total_tokens:,} (intent={res.intent})[/dim]")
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
            f"Views: Knowledge Wiki · Evolution Chronicle · Interactive Atlas · Trace Observatory",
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
    vault: VaultOpt = None,
) -> None:
    """Build the Editorial Research Studio site and serve it over a lightweight local HTTP server."""
    vp = _ensure_vault_exists(vault)
    index_html, page_cnt, span_cnt = build_editorial_site(
        vp,
        out_dir=out,
        trace_limit=trace_limit,
    )
    site_dir = index_html.parent
    url = f"http://{host}:{port}"
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site_dir))
    httpd = http.server.ThreadingHTTPServer((host, port), handler)
    console.print(
        Panel.fit(
            f"[green]Serving Editorial Research Studio at:[/green] [bold]{url}[/bold]\n"
            f"Directory: `{site_dir}` ({page_cnt} pages, {span_cnt} trace spans)\n"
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


if __name__ == "__main__":
    app()
