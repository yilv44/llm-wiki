"""Option-3 phased project evolution planner & rolling stateful compiler (Codex / Claude sessions -> Wiki)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from llm_wiki.config import WikiConfig
from llm_wiki.importers.codex_claude import SlimSession, load_slim_sessions
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage, PageFrontmatter
from llm_wiki.store import WikiStore, sha256_bytes
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import (
    append_log,
    read_wiki_page,
    rebuild_index_md,
    slugify,
    to_posix_rel,
    write_project_page,
)


# ---------------------------------------------------------------------------
# Pydantic schemas for Map, Plan Clustering, Phase Compilation & Final Views
# ---------------------------------------------------------------------------


class SessionMapItem(BaseModel):
    session_id: str
    importance: Literal["high", "medium", "low", "skip"] = "medium"
    category: Literal[
        "idea_design",
        "architecture",
        "experiment",
        "baseline_repro",
        "debugging",
        "paper_writing",
        "other",
    ] = "other"
    one_liner: str = ""
    key_points: list[str] = Field(default_factory=list)
    skip_reason: str | None = None


class SessionMapBatch(BaseModel):
    items: list[SessionMapItem] = Field(default_factory=list)


class PhaseClusterDraft(BaseModel):
    slug: str = Field(description="Concise hyphenated slug like phase-01-baseline-repro")
    title: str = Field(description="Concise Chinese phase title")
    goal: str = Field(description="1-2 sentence summary of what this phase aimed to solve or achieved")
    session_ids: list[str] = Field(default_factory=list)


class PlanClusteringOutput(BaseModel):
    project_title: str
    phases: list[PhaseClusterDraft] = Field(default_factory=list)


class DecisionDraft(BaseModel):
    slug: str = Field(description="Short ASCII/CJK slug without project prefix")
    title: str
    summary: str
    status: Literal["active", "superseded"] = "active"
    supersedes: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    markdown_body: str


class SupersededUpdate(BaseModel):
    old_slug: str
    replaced_by: str
    reason: str = ""


class ExperimentDraft(BaseModel):
    slug: str = Field(description="Short slug without project prefix")
    title: str
    summary: str
    tags: list[str] = Field(default_factory=list)
    markdown_body: str


class PhaseCompileOutput(BaseModel):
    phase_summary: str
    phase_body: str
    timeline_milestones: list[str] = Field(default_factory=list)
    decisions: list[DecisionDraft] = Field(default_factory=list)
    superseded_existing_decisions: list[SupersededUpdate] = Field(default_factory=list)
    experiments: list[ExperimentDraft] = Field(default_factory=list)
    updated_overview_snapshot: str = ""


class FinalProjectSynthesis(BaseModel):
    overview_summary: str
    overview_body: str
    mermaid_evolution: str = Field(
        description="Valid Mermaid flowchart TD or LR diagram (without outer ```mermaid fences) summarizing the project evolution."
    )


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

MAP_SYSTEM_PROMPT = """You are triaging raw Codex/Claude Code development sessions from an 8-month research project.
For EACH input session, classify its value to reconstructing the project's true architectural & scientific evolution:
- `high`: major idea proposal, architectural redesign, pivoting away from an older method, core ablation/benchmark findings, paper structure/rebuttal strategy.
- `medium`: useful baseline reproduction, targeted implementation milestone, meaningful bug root-cause that changed design.
- `low`: minor refactor, small script tweak, routine run check.
- `skip`: greetings, pure transient syntax/env errors with no design takeaway, empty/aborted runs, duplicate checks.

Keep `one_liner` concise in Chinese (<=45 chars) and `key_points` to 0-2 concrete bullets with key metrics or decisions if any.
Return an item for EVERY `session_id` provided in the input batch."""

CLUSTER_SYSTEM_PROMPT = """You are organizing a research project's chronological development sessions into 4 to 6 clean, non-overlapping chronological evolution phases.
Rules:
1. Phases MUST follow chronological order from project inception to final paper/rebuttal.
2. Each phase should represent a coherent technical milestone (e.g., baseline reproduction & pain-point discovery -> initial prototype -> major pivot/redesign -> caching/cost optimization -> large-scale evaluation & ablation -> paper writing & rebuttal).
3. Assign EVERY provided non-skipped `session_id` to exactly one phase.
4. Keep phase titles crisp in Chinese, and slugs concise ASCII (`phase-01-...`, `phase-02-...`)."""

PHASE_COMPILE_SYSTEM_PROMPT = """You are compiling ONE chronological evolution phase of a research project into structured Obsidian Markdown Wiki pages.

Strict Rules:
1. Write crisp, high-signal Chinese (preserving English technical terms, datasets, models, and exact metrics).
2. Explicitly capture **evolution & pivots**: what was tried, what failed or hit bottlenecks, why it was abandoned, and what replaced it.
3. Ground claims with concrete session provenance tags like `[2026-05-12]` or `[session:<short_id>]` and never fabricate numbers.
4. If this phase invalidates or replaces an earlier decision listed in `Existing Project Decisions`, explicitly list it in `superseded_existing_decisions` using its EXACT `old_slug`!
5. Reuse existing slugs from `Current Vault wiki/index.md` as Obsidian wikilinks (`[[slug|Title]]`) whenever referencing related papers (e.g. EverMemOS, Mnemis, HyperMem, PlugMem, etc.) or shared concepts.
6. Stay selective and high-signal: emit ONLY 0–3 genuinely major decisions and 0–2 major experiments for this phase (skip trivial implementation tweaks).
7. Strict length discipline (NEVER exceed max_tokens): keep `phase_body` concise (~600–900 Chinese chars), and each decision/experiment `markdown_body` crisp (~400–650 Chinese chars, dense bullet points/tables, zero repetition), so the full JSON stays comfortably under 4,500 tokens.
8. Keep `phase_body`, `decisions[].markdown_body`, and `experiments[].markdown_body` pure Markdown WITHOUT YAML frontmatter."""

FINAL_SYNTHESIS_SYSTEM_PROMPT = """You are writing the definitive top-level `overview.md` and a clean Mermaid evolution diagram for a completed multi-phase project Wiki.
Rules:
1. Write crisp, structured Chinese (preserving English technical terms and verified numbers).
2. Clearly distinguish the **final settled architecture** from **superseded historical approaches** (and explain briefly why pivots happened).
3. Link explicitly to the project's phases, active decisions, key experiments, and related papers/concepts using exact `[[slug|Title]]` wikilinks.
4. For `mermaid_evolution`, output ONLY valid `flowchart TD` or `flowchart LR` code (NO ```mermaid fences, quote every node label containing parentheses or special characters like `P1["阶段一：基线复现 (2026.03)"]`)."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class PlanResult:
    plan_path: Path
    total_sessions: int
    included_sessions: int
    skipped_sessions: int
    phase_count: int
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass
class ProjectCompileResult:
    project_slug: str
    phases_compiled: int = 0
    phases_skipped: int = 0
    decisions_written: int = 0
    decisions_superseded: int = 0
    experiments_written: int = 0
    overview_rel_path: str = ""
    timeline_rel_path: str = ""
    usage: LLMUsage = field(default_factory=LLMUsage)


def _add_usage(total: LLMUsage, delta: LLMUsage) -> None:
    total.prompt_tokens += delta.prompt_tokens
    total.cache_hit_tokens += delta.cache_hit_tokens
    total.cache_miss_tokens += delta.cache_miss_tokens
    total.completion_tokens += delta.completion_tokens
    total.total_tokens += delta.total_tokens


def _session_digest_for_map(s: SlimSession, max_chars: int = 1800) -> str:
    """Build a compact high-signal digest of a session (first user prompts + final conclusions)."""
    turns = s.turns or []
    picked: list[dict[str, Any]] = []
    if len(turns) <= 6:
        picked = turns
    else:
        picked = turns[:2] + turns[len(turns) // 2 : len(turns) // 2 + 2] + turns[-2:]

    lines = [
        f"SESSION_ID: {s.session_id}",
        f"DATE: {s.started_at[:10]} | TOOL: {s.source_tool} | CWD: {s.cwd}",
        f"TITLE: {s.title} | TURNS: {s.turn_count} | CHARS: {s.char_count}",
    ]
    body_parts: list[str] = []
    per_turn = max(220, (max_chars - 200) // max(1, len(picked)))
    for t in picked:
        txt = str(t.get("text") or "").strip()
        if len(txt) > per_turn:
            txt = txt[: int(per_turn * 0.75)] + " … " + txt[-int(per_turn * 0.2) :]
        body_parts.append(f"[T{t.get('idx', '?')} {t.get('role', '?')}] {txt}")
    return "\n".join(lines + body_parts)


def _load_claude_memories(project_raw_dir: Path) -> list[tuple[str, str]]:
    mem_dir = project_raw_dir / "claude-memory"
    if not mem_dir.is_dir():
        return []
    items: list[tuple[str, str]] = []
    for mf in sorted(mem_dir.glob("*.md")):
        txt = mf.read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            items.append((mf.name, txt))
    return items


def _ensure_prefixed_slug(project_slug: str, kind_prefix: str, raw_slug: str) -> str:
    base = slugify(raw_slug, max_len=52)
    full_prefix = f"{project_slug}-{kind_prefix}-"
    if base.startswith(full_prefix):
        return base[:64]
    if base.startswith(f"{kind_prefix}-"):
        return f"{project_slug}-{base}"[:64]
    if base.startswith(f"{project_slug}-"):
        rest = base[len(project_slug) + 1 :]
        if rest.startswith(f"{kind_prefix}-"):
            return f"{project_slug}-{rest}"[:64]
        return f"{full_prefix}{rest}"[:64]
    return f"{full_prefix}{base}"[:64]


# ---------------------------------------------------------------------------
# Step 1: Generate Human-Reviewable plan-<project>.yaml
# ---------------------------------------------------------------------------


def generate_project_plan(
    vault_path: Path,
    config: WikiConfig,
    project_slug: str,
    *,
    batch_size: int = 10,
    min_turns: int = 2,
    min_chars: int = 300,
    force_remap: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> PlanResult:
    """Triage slimmed sessions (cached Map) and cluster into a human-reviewable plan-<project>.yaml."""
    vault_path = vault_path.resolve()
    safe_proj = slugify(project_slug)
    raw_dir = vault_path / "raw" / "projects" / safe_proj
    sessions_file = raw_dir / "sessions-slim.jsonl"
    if not sessions_file.is_file():
        raise FileNotFoundError(
            f"Slimmed sessions not found at `{sessions_file}`. Run `wiki project pull-ssh` first."
        )

    sessions = load_slim_sessions(sessions_file)
    by_id = {s.session_id: s for s in sessions}

    # Deterministic pre-filter
    auto_skipped: list[dict[str, Any]] = []
    candidates: list[SlimSession] = []
    for s in sessions:
        if s.turn_count < min_turns or s.char_count < min_chars:
            auto_skipped.append(
                {
                    "id": s.session_id,
                    "date": s.started_at[:10],
                    "title": s.title,
                    "turns": s.turn_count,
                    "reason": f"确定性初筛：轮数({s.turn_count})或有效字数({s.char_count})过短",
                }
            )
        else:
            candidates.append(s)

    # Load resumable map cache
    cache_dir = vault_path / ".wiki" / "projects" / safe_proj
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "map_cache.json"
    map_cache: dict[str, dict[str, Any]] = {}
    if not force_remap and cache_file.is_file():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                map_cache = loaded
        except json.JSONDecodeError:
            map_cache = {}

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault_path, trace_settings=config.trace
    )
    total_usage = LLMUsage()

    # Batch-map uncached candidates
    to_map = [s for s in candidates if s.session_id not in map_cache]
    for start_idx in range(0, len(to_map), batch_size):
        batch = to_map[start_idx : start_idx + batch_size]
        digests = "\n\n---\n\n".join(_session_digest_for_map(s) for s in batch)
        user_prompt = (
            f"Project: `{safe_proj}` (batch {start_idx // batch_size + 1}, {len(batch)} sessions).\n"
            f"Triage every session below:\n\n{digests}"
        )
        with trace_scope(
            op="project-plan",
            stage=f"map_batch_{start_idx // batch_size + 1}",
            target=f"{safe_proj} ({len(batch)} sessions)",
        ):
            batch_out, u = client.generate_json(MAP_SYSTEM_PROMPT, user_prompt, SessionMapBatch)
            _add_usage(total_usage, u)

        returned_ids: set[str] = set()
        for item in batch_out.items:
            if item.session_id in by_id:
                map_cache[item.session_id] = item.model_dump(mode="json")
                returned_ids.add(item.session_id)
        # Fallback record if model missed any session_id in batch
        for s in batch:
            if s.session_id not in returned_ids:
                map_cache[s.session_id] = SessionMapItem(
                    session_id=s.session_id,
                    importance="medium",
                    category="other",
                    one_liner=s.title[:45],
                ).model_dump(mode="json")
        cache_file.write_text(json.dumps(map_cache, ensure_ascii=False, indent=2), encoding="utf-8")

    # Separate LLM-skipped vs kept substantive sessions
    llm_skipped: list[dict[str, Any]] = []
    kept_records: list[tuple[SlimSession, SessionMapItem]] = []
    for s in candidates:
        item = SessionMapItem.model_validate(map_cache[s.session_id])
        if item.importance == "skip":
            llm_skipped.append(
                {
                    "id": s.session_id,
                    "date": s.started_at[:10],
                    "title": s.title,
                    "turns": s.turn_count,
                    "reason": item.skip_reason or f"LLM 筛除 ({item.category}): {item.one_liner}",
                }
            )
        else:
            kept_records.append((s, item))

    # Build clustering prompt using all kept one-liners + Claude memory anchors
    claude_mems = _load_claude_memories(raw_dir)
    mem_hint = ""
    if claude_mems:
        mem_snippets = [f"### {name}\n{txt[:900]}" for name, txt in claude_mems[:8]]
        mem_hint = "## Claude Code Memory Files (High-Signal Project Context)\n\n" + "\n\n".join(mem_snippets) + "\n\n"

    summary_lines = [
        f"- `{s.session_id}` | {s.started_at[:10]} | [{item.importance}/{item.category}] {s.title} — {item.one_liner}"
        + (f" ({'; '.join(item.key_points[:2])})" if item.key_points else "")
        for s, item in kept_records
    ]

    cluster_prompt = (
        f"Project slug: `{safe_proj}`\n"
        f"Total substantive sessions: {len(kept_records)}\n\n"
        f"{mem_hint}"
        f"## Chronological Session List\n\n" + "\n".join(summary_lines)
    )
    with trace_scope(op="project-plan", stage="cluster_phases", target=f"{safe_proj} ({len(kept_records)} kept)"):
        clustered, u = client.generate_json(CLUSTER_SYSTEM_PROMPT, cluster_prompt, PlanClusteringOutput)
        _add_usage(total_usage, u)

    # Ensure every kept session is assigned to exactly one phase (no silent drops)
    kept_map = {s.session_id: (s, item) for s, item in kept_records}
    assigned: set[str] = set()
    yaml_phases: list[dict[str, Any]] = []

    for idx, ph in enumerate(clustered.phases, start=1):
        ph_sessions: list[dict[str, Any]] = []
        for sid in ph.session_ids:
            if sid in kept_map and sid not in assigned:
                assigned.add(sid)
                s, item = kept_map[sid]
                ph_sessions.append(
                    {
                        "id": s.session_id,
                        "date": s.started_at[:10],
                        "importance": item.importance,
                        "category": item.category,
                        "turns": s.turn_count,
                        "title": s.title,
                        "summary": item.one_liner,
                    }
                )
        if not ph_sessions:
            continue
        ph_sessions.sort(key=lambda x: (x["date"], x["id"]))
        yaml_phases.append(
            {
                "id": f"phase-{idx:02d}",
                "slug": slugify(ph.slug or f"phase-{idx:02d}-{ph.title}", max_len=48),
                "title": ph.title,
                "date_range": f"{ph_sessions[0]['date']} ~ {ph_sessions[-1]['date']}",
                "goal": ph.goal,
                "human_note": "",
                "sessions": ph_sessions,
            }
        )

    # Attach any leftover kept sessions to nearest phase by date (or last phase)
    unassigned = [sid for sid in kept_map if sid not in assigned]
    if unassigned and yaml_phases:
        for sid in unassigned:
            s, item = kept_map[sid]
            s_date = s.started_at[:10]
            target_ph = yaml_phases[-1]
            for ph in yaml_phases:
                end_d = ph["date_range"].split("~")[-1].strip()
                if s_date <= end_d:
                    target_ph = ph
                    break
            target_ph["sessions"].append(
                {
                    "id": s.session_id,
                    "date": s_date,
                    "importance": item.importance,
                    "category": item.category,
                    "turns": s.turn_count,
                    "title": s.title,
                    "summary": item.one_liner,
                }
            )
            target_ph["sessions"].sort(key=lambda x: (x["date"], x["id"]))
            target_ph["date_range"] = (
                f"{target_ph['sessions'][0]['date']} ~ {target_ph['sessions'][-1]['date']}"
            )

    plan_doc = {
        "project": safe_proj,
        "title": clustered.project_title or safe_proj,
        "generated_at": date.today().isoformat(),
        "human_notes": "",
        "claude_memory_files": [name for name, _ in claude_mems],
        "phases": yaml_phases,
        "skipped_sessions": auto_skipped + llm_skipped,
    }

    plan_path = raw_dir / f"plan-{safe_proj}.yaml"
    header_comment = (
        f"# {safe_proj} 项目演进编译大纲（可自由编辑后再运行 `wiki project compile {safe_proj}`）\n"
        "# 用法提示：\n"
        "#   1. 删掉某个不想入库的 session 条目即可跳过它；\n"
        "#   2. 可以修改阶段 title / goal，或在 human_note 里写你自己的背景补充（最高权重）；\n"
        "#   3. 可以把 skipped_sessions 里的条目挪回某个 phase.sessions 中恢复编译。\n\n"
    )
    yaml_body = yaml.safe_dump(plan_doc, allow_unicode=True, sort_keys=False, width=110)
    plan_path.write_text(header_comment + yaml_body, encoding="utf-8")

    return PlanResult(
        plan_path=plan_path,
        total_sessions=len(sessions),
        included_sessions=len(kept_records),
        skipped_sessions=len(auto_skipped) + len(llm_skipped),
        phase_count=len(yaml_phases),
        usage=total_usage,
    )


# ---------------------------------------------------------------------------
# Step 3: Phased Rolling Compilation from Reviewed plan-<project>.yaml
# ---------------------------------------------------------------------------


def _format_phase_sessions_bundle(
    phase_sessions: list[dict[str, Any]],
    session_map: dict[str, SlimSession],
    max_total_chars: int = 52000,
) -> str:
    """Pack a phase's sessions into a bounded prompt, prioritizing high-importance sessions."""
    # Allocate budget weighted by importance
    weights = {"high": 3.0, "medium": 1.5, "low": 0.7}
    valid_entries = [
        (entry, session_map[entry["id"]])
        for entry in phase_sessions
        if entry.get("id") in session_map
    ]
    if not valid_entries:
        return "(No session transcripts available for this phase)"

    total_weight = sum(weights.get(str(e.get("importance", "medium")), 1.0) for e, _ in valid_entries)
    blocks: list[str] = []
    for entry, sess in valid_entries:
        w = weights.get(str(entry.get("importance", "medium")), 1.0)
        budget = max(1200, int(max_total_chars * (w / max(total_weight, 1.0))))
        header = (
            f"### Session `{sess.session_id[:8]}` | {sess.started_at[:10]} | "
            f"[{entry.get('importance', 'medium')}] {sess.title}\n"
            f"- CWD: `{sess.cwd}` | Summary: {entry.get('summary', '')}\n"
        )
        turn_lines: list[str] = []
        used = len(header)
        turns = sess.turns or []
        # Always include first 2 and last 2 turns; fill middle within budget
        if len(turns) <= 6:
            ordered = turns
        else:
            ordered = turns[:2] + turns[-2:] + turns[2:-2]
        selected_indices: set[int] = set()
        for t in ordered:
            t_str = f"[T{t.get('idx', '?')} {t.get('role', '?')}]: {t.get('text', '')}"
            if len(t_str) > 2200:
                t_str = t_str[:1600] + "\n…[truncated]…\n" + t_str[-450:]
            if used + len(t_str) + 2 > budget and len(selected_indices) >= 2:
                continue
            selected_indices.add(int(t.get("idx", 0)))
            used += len(t_str) + 2
        for t in turns:
            if int(t.get("idx", 0)) in selected_indices:
                t_str = f"[T{t.get('idx', '?')} {t.get('role', '?')}]: {t.get('text', '')}"
                if len(t_str) > 2200:
                    t_str = t_str[:1600] + "\n…[truncated]…\n" + t_str[-450:]
                turn_lines.append(t_str)
        blocks.append(header + "\n".join(turn_lines))

    return "\n\n---\n\n".join(blocks)


def _mark_decision_superseded(
    vault_path: Path,
    project_slug: str,
    old_slug: str,
    replaced_by: str,
    reason: str,
) -> bool:
    """Deterministically mark an earlier project decision page as `status: superseded`."""
    candidates = [
        vault_path / "wiki" / "projects" / project_slug / "decisions" / f"{old_slug}.md",
        vault_path / "wiki" / "projects" / project_slug / "decisions" / f"{_ensure_prefixed_slug(project_slug, 'dec', old_slug)}.md",
    ]
    target_path = next((p for p in candidates if p.is_file()), None)
    if target_path is None:
        return False

    page = read_wiki_page(vault_path, target_path)
    today = date.today().isoformat()
    fm = page.frontmatter.model_copy(
        update={
            "status": "superseded",
            "superseded_by": replaced_by,
            "updated": today,
        }
    )
    callout = f"> [!WARNING] 已被替代（Superseded）\n> 该决策已被 [[{replaced_by}]] 替代。{reason}\n\n"
    body = page.body
    if "已被替代（Superseded）" not in body:
        body = callout + body.lstrip()
    write_project_page(vault_path, project_slug, "decisions", page.slug, fm, body)
    return True


def compile_project_from_plan(
    vault_path: Path,
    config: WikiConfig,
    project_slug: str,
    *,
    force: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> ProjectCompileResult:
    """Compile a reviewed `plan-<project>.yaml` chronologically into `wiki/projects/<project>/`."""
    vault_path = vault_path.resolve()
    safe_proj = slugify(project_slug)
    raw_dir = vault_path / "raw" / "projects" / safe_proj
    plan_path = raw_dir / f"plan-{safe_proj}.yaml"
    sessions_file = raw_dir / "sessions-slim.jsonl"
    if not plan_path.is_file():
        raise FileNotFoundError(
            f"Plan file not found at `{plan_path}`. Run `wiki project plan {safe_proj}` first."
        )

    plan_doc = yaml.safe_load(plan_path.read_text(encoding="utf-8"))
    project_title = str(plan_doc.get("title") or safe_proj)
    global_human_notes = str(plan_doc.get("human_notes") or "").strip()
    phases: list[dict[str, Any]] = list(plan_doc.get("phases") or [])

    sessions = load_slim_sessions(sessions_file)
    session_map = {s.session_id: s for s in sessions}
    claude_mems = _load_claude_memories(raw_dir)
    claude_mem_block = ""
    if claude_mems:
        claude_mem_block = "\n\n".join(f"### Claude Memory: `{n}`\n{t[:1800]}" for n, t in claude_mems[:8])

    state_dir = vault_path / ".wiki" / "projects" / safe_proj
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / "compile_state.json"
    compile_state: dict[str, Any] = {}
    if not force and state_file.is_file():
        try:
            compile_state = json.loads(state_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            compile_state = {}

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault_path, trace_settings=config.trace
    )
    res = ProjectCompileResult(project_slug=safe_proj)
    today = date.today().isoformat()
    raw_rel = to_posix_rel(vault_path, sessions_file)
    plan_rel = to_posix_rel(vault_path, plan_path)

    rolling_overview = str(compile_state.get("rolling_overview") or "")
    existing_decisions: list[dict[str, str]] = list(compile_state.get("decisions_registry") or [])
    timeline_sections: list[dict[str, Any]] = list(compile_state.get("timeline_sections") or [])
    phase_links: list[tuple[str, str, str]] = []
    experiment_links: list[tuple[str, str]] = []

    index_path = vault_path / "wiki" / "index.md"
    vault_index = index_path.read_text(encoding="utf-8")[:10000] if index_path.is_file() else ""

    for ph in phases:
        ph_id = str(ph.get("id") or "phase")
        ph_slug = _ensure_prefixed_slug(safe_proj, "phase", str(ph.get("slug") or ph_id))
        ph_title = str(ph.get("title") or ph_id)
        date_range = str(ph.get("date_range") or "")
        ph_goal = str(ph.get("goal") or "")
        ph_human_note = str(ph.get("human_note") or "").strip()
        ph_sessions = list(ph.get("sessions") or [])
        phase_links.append((ph_slug, ph_title, date_range))

        phase_hash = sha256_bytes(
            json.dumps(
                {
                    "title": ph_title,
                    "goal": ph_goal,
                    "human_note": ph_human_note,
                    "global_notes": global_human_notes,
                    "session_ids": [s.get("id") for s in ph_sessions],
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        )

        cached_ph = (compile_state.get("phases") or {}).get(ph_id)
        if not force and cached_ph and cached_ph.get("hash") == phase_hash:
            # Preserve exact slug of cached phase file on disk
            cached_slug = str(cached_ph.get("slug") or ph_slug)
            phase_links[-1] = (cached_slug, ph_title, date_range)
            res.phases_skipped += 1
            for exp_pair in cached_ph.get("experiments") or []:
                experiment_links.append((exp_pair[0], exp_pair[1]))
            continue

        transcript_bundle = _format_phase_sessions_bundle(ph_sessions, session_map)
        dec_list_str = "\n".join(
            f"- `{d['slug']}` ({d['status']}): {d['title']} — {d.get('summary', '')}"
            for d in existing_decisions
        ) or "(None yet)"

        user_prompt = (
            f"## Project: {project_title} (`{safe_proj}`)\n"
            f"- Current Phase: **{ph_title}** (`{ph_slug}`, {date_range})\n"
            f"- Phase Goal: {ph_goal}\n"
            + (f"- Global Author Notes: {global_human_notes}\n" if global_human_notes else "")
            + (f"- **Author Note for This Phase (HIGHEST PRIORITY)**: {ph_human_note}\n" if ph_human_note else "")
            + f"\n## Rolling Project State Before This Phase\n{rolling_overview or '(Project inception — no prior phases yet.)'}\n\n"
            f"## Existing Project Decisions (reference exact slug if superseding!)\n{dec_list_str}\n\n"
            f"## Current Vault `wiki/index.md` (cross-link related papers/concepts)\n{vault_index[:6000]}\n\n"
            + (f"## Claude Code Project Memory Anchors\n{claude_mem_block[:4500]}\n\n" if claude_mem_block else "")
            + f"## Phase Session Transcripts ({len(ph_sessions)} sessions)\n\n{transcript_bundle}"
        )

        with trace_scope(op="project-compile", stage=ph_id, target=f"{safe_proj}/{ph_slug}") as tctx:
            ph_out, u = client.generate_json(PHASE_COMPILE_SYSTEM_PROMPT, user_prompt, PhaseCompileOutput)
            _add_usage(res.usage, u)

        produced_paths: list[str] = []

        # Write decision pages
        new_dec_links: list[str] = []
        for dec in ph_out.decisions[:3]:
            dec_slug = _ensure_prefixed_slug(safe_proj, "dec", dec.slug)
            dec_fm = PageFrontmatter(
                type="project",
                title=dec.title,
                summary=dec.summary,
                status=dec.status,
                created=today,
                updated=today,
                sources=[raw_rel, plan_rel],
                tags=list(dict.fromkeys([safe_proj, "decision", *dec.tags])),
                project=safe_proj,
                project_role="decision",
                supersedes=[
                    _ensure_prefixed_slug(safe_proj, "dec", s) for s in dec.supersedes if s.strip()
                ],
            )
            dec_body = dec.markdown_body.strip()
            if ph_slug not in dec_body:
                dec_body += f"\n\n---\n_所属阶段：[[{ph_slug}|{ph_title}]] · 项目总览：[[{safe_proj}-overview|{project_title}]]_\n"
            dec_path = write_project_page(vault_path, safe_proj, "decisions", dec_slug, dec_fm, dec_body)
            produced_paths.append(to_posix_rel(vault_path, dec_path))
            new_dec_links.append(f"[[{dec_slug}|{dec.title}]]")
            res.decisions_written += 1
            existing_decisions = [d for d in existing_decisions if d["slug"] != dec_slug]
            existing_decisions.append(
                {"slug": dec_slug, "title": dec.title, "summary": dec.summary, "status": dec.status}
            )

        # Apply supersession updates to earlier decisions
        for sup in ph_out.superseded_existing_decisions:
            rep_slug = _ensure_prefixed_slug(safe_proj, "dec", sup.replaced_by)
            if _mark_decision_superseded(vault_path, safe_proj, sup.old_slug, rep_slug, sup.reason):
                res.decisions_superseded += 1
                for d in existing_decisions:
                    if d["slug"] in {sup.old_slug, _ensure_prefixed_slug(safe_proj, "dec", sup.old_slug)}:
                        d["status"] = "superseded"

        # Write experiment pages
        new_exp_links: list[str] = []
        ph_exp_pairs: list[list[str]] = []
        for exp in ph_out.experiments[:2]:
            exp_slug = _ensure_prefixed_slug(safe_proj, "exp", exp.slug)
            exp_fm = PageFrontmatter(
                type="project",
                title=exp.title,
                summary=exp.summary,
                status="draft",
                created=today,
                updated=today,
                sources=[raw_rel, plan_rel],
                tags=list(dict.fromkeys([safe_proj, "experiment", *exp.tags])),
                project=safe_proj,
                project_role="experiment",
            )
            exp_body = exp.markdown_body.strip()
            if ph_slug not in exp_body:
                exp_body += f"\n\n---\n_所属阶段：[[{ph_slug}|{ph_title}]] · 项目总览：[[{safe_proj}-overview|{project_title}]]_\n"
            exp_path = write_project_page(vault_path, safe_proj, "experiments", exp_slug, exp_fm, exp_body)
            produced_paths.append(to_posix_rel(vault_path, exp_path))
            new_exp_links.append(f"[[{exp_slug}|{exp.title}]]")
            experiment_links.append((exp_slug, exp.title))
            ph_exp_pairs.append([exp_slug, exp.title])
            res.experiments_written += 1

        # Write phase review page (linking all created decisions & experiments to prevent orphans)
        ph_body = ph_out.phase_body.strip()
        footer_parts: list[str] = []
        if new_dec_links:
            footer_parts.append("- **本阶段关键决策**：" + " · ".join(new_dec_links))
        if new_exp_links:
            footer_parts.append("- **本阶段关键实验**：" + " · ".join(new_exp_links))
        footer_parts.append(
            f"- **导航**：[[{safe_proj}-overview|{project_title} 总览]] · [[{safe_proj}-timeline|演进时间线]]"
        )
        ph_body += "\n\n## 本阶段关联索引\n\n" + "\n".join(footer_parts) + "\n"

        ph_fm = PageFrontmatter(
            type="project",
            title=f"{ph_title} ({date_range})",
            summary=ph_out.phase_summary,
            status="draft",
            created=today,
            updated=today,
            sources=[raw_rel, plan_rel],
            tags=[safe_proj, "phase"],
            project=safe_proj,
            project_role="phase",
        )
        ph_path = write_project_page(vault_path, safe_proj, "phases", ph_slug, ph_fm, ph_body)
        produced_paths.append(to_posix_rel(vault_path, ph_path))
        res.phases_compiled += 1

        if ph_out.updated_overview_snapshot.strip():
            rolling_overview = ph_out.updated_overview_snapshot.strip()

        timeline_sections = [ts for ts in timeline_sections if ts.get("id") != ph_id]
        timeline_sections.append(
            {
                "id": ph_id,
                "slug": ph_slug,
                "title": ph_title,
                "date_range": date_range,
                "milestones": ph_out.timeline_milestones,
                "decisions": new_dec_links,
                "experiments": new_exp_links,
            }
        )

        compile_state.setdefault("phases", {})[ph_id] = {
            "hash": phase_hash,
            "slug": ph_slug,
            "experiments": ph_exp_pairs,
        }
        compile_state["rolling_overview"] = rolling_overview
        compile_state["decisions_registry"] = existing_decisions
        compile_state["timeline_sections"] = timeline_sections
        state_file.write_text(json.dumps(compile_state, ensure_ascii=False, indent=2), encoding="utf-8")

        if config.trace.enabled:
            TraceStore(vault_path, config.trace).attach_output_pages(tctx.trace_id, produced_paths)

    # Final Synthesis: overview.md & timeline.md
    final_prompt = (
        f"## Project: {project_title} (`{safe_proj}`)\n"
        + (f"- Global Author Notes: {global_human_notes}\n" if global_human_notes else "")
        + f"\n## Latest Rolling State\n{rolling_overview}\n\n"
        f"## Phases\n"
        + "\n".join(f"- [[{slug}|{title}]] ({dr})" for slug, title, dr in phase_links)
        + "\n\n## All Decisions\n"
        + "\n".join(
            f"- [[{d['slug']}|{d['title']}]] (`{d['status']}`) — {d.get('summary', '')}"
            for d in existing_decisions
        )
        + "\n\n## All Experiments\n"
        + "\n".join(f"- [[{slug}|{title}]]" for slug, title in experiment_links)
        + f"\n\n## Vault Index (cross-link related papers & concepts)\n{vault_index[:5000]}"
    )

    with trace_scope(op="project-compile", stage="final_synthesis", target=f"{safe_proj}/overview+timeline") as tctx:
        final_out, u = client.generate_json(FINAL_SYNTHESIS_SYSTEM_PROMPT, final_prompt, FinalProjectSynthesis)
        _add_usage(res.usage, u)

    overview_slug = f"{safe_proj}-overview"
    timeline_slug = f"{safe_proj}-timeline"

    # Build overview.md with guaranteed links to all phases/decisions/experiments
    ov_body = final_out.overview_body.strip()
    ov_index_lines = [
        "",
        "## 项目演进全览索引",
        "",
        f"- **完整时间线与路线图**：[[{timeline_slug}|{project_title} 演进时间线]]",
        "",
        "### 演进阶段",
        *[f"- [[{slug}|{title}]]（{dr}）" for slug, title, dr in phase_links],
    ]
    if existing_decisions:
        ov_index_lines.append("")
        ov_index_lines.append("### 关键技术决策（ADR）")
        for d in existing_decisions:
            badge = " `[superseded]`" if d["status"] == "superseded" else " `[active]`"
            ov_index_lines.append(f"- [[{d['slug']}|{d['title']}]]{badge} — {d.get('summary', '')}")
    if experiment_links:
        ov_index_lines.append("")
        ov_index_lines.append("### 关键实验与消融记录")
        for slug, title in experiment_links:
            ov_index_lines.append(f"- [[{slug}|{title}]]")

    ov_fm = PageFrontmatter(
        type="project",
        title=f"{project_title} — 项目总览",
        summary=final_out.overview_summary,
        status="draft",
        created=today,
        updated=today,
        sources=[raw_rel, plan_rel],
        tags=[safe_proj, "project-overview"],
        project=safe_proj,
        project_role="overview",
    )
    ov_path = write_project_page(
        vault_path, safe_proj, "", overview_slug, ov_fm, ov_body + "\n" + "\n".join(ov_index_lines) + "\n"
    )
    res.overview_rel_path = to_posix_rel(vault_path, ov_path)

    # Build timeline.md with Mermaid evolution graph + chronological phase milestones
    mermaid_clean = final_out.mermaid_evolution.strip()
    if mermaid_clean.startswith("```"):
        mermaid_clean = "\n".join(
            ln for ln in mermaid_clean.splitlines() if not ln.strip().startswith("```")
        ).strip()

    tl_lines = [
        f"# {project_title} — 演进时间线",
        "",
        f"> 返回 [[{overview_slug}|项目总览]]",
        "",
        "## 演进路线图",
        "",
        "```mermaid",
        mermaid_clean,
        "```",
        "",
        "## 分阶段里程碑",
        "",
    ]
    for ts in timeline_sections:
        tl_lines.append(f"### [[{ts['slug']}|{ts['title']}]]（{ts['date_range']}）")
        tl_lines.append("")
        for m in ts.get("milestones") or []:
            tl_lines.append(f"- {m}")
        if ts.get("decisions"):
            tl_lines.append("- **决策**：" + " · ".join(ts["decisions"]))
        if ts.get("experiments"):
            tl_lines.append("- **实验**：" + " · ".join(ts["experiments"]))
        tl_lines.append("")

    tl_fm = PageFrontmatter(
        type="project",
        title=f"{project_title} — 演进时间线",
        summary=f"{project_title} 跨阶段完整演进里程碑与决策转向路线图。",
        status="draft",
        created=today,
        updated=today,
        sources=[raw_rel, plan_rel],
        tags=[safe_proj, "timeline"],
        project=safe_proj,
        project_role="timeline",
    )
    tl_path = write_project_page(vault_path, safe_proj, "", timeline_slug, tl_fm, "\n".join(tl_lines))
    res.timeline_rel_path = to_posix_rel(vault_path, tl_path)

    if config.trace.enabled:
        TraceStore(vault_path, config.trace).attach_output_pages(
            tctx.trace_id, [res.overview_rel_path, res.timeline_rel_path]
        )

    rebuild_index_md(vault_path)
    WikiStore(vault_path).rebuild()
    append_log(
        vault_path,
        "project-compile",
        project_title,
        (
            f"- Phases: {res.phases_compiled} compiled ({res.phases_skipped} cached)\n"
            f"- Decisions: {res.decisions_written} ({res.decisions_superseded} superseded)\n"
            f"- Experiments: {res.experiments_written}\n"
            f"- Overview: `[[{overview_slug}]]` | Timeline: `[[{timeline_slug}]]`"
        ),
    )
    return res
