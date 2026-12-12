"""Pydantic data models for pages, compilation plans, search hits, and lint reports."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

PageType = Literal["paper", "concept", "source", "synthesis", "project"]
PageStatus = Literal["draft", "active", "verified", "superseded"]
ProjectRole = Literal["overview", "timeline", "phase", "decision", "experiment"]
RelationType = Literal["extends", "compares", "applied_in", "supersedes"]
ContentKind = Literal["paper", "engineering", "repo", "news"]


class PageRelation(BaseModel):
    type: RelationType
    target: str = Field(description="Target page slug (no .md extension)")
    note: str = Field(default="", description="Optional short phrase explaining the relation")

PAGE_TYPE_TO_DIR: dict[PageType, str] = {
    "paper": "papers",
    "concept": "concepts",
    "source": "sources",
    "synthesis": "synthesis",
    "project": "projects",
}

DIR_TO_PAGE_TYPE: dict[str, PageType] = {v: k for k, v in PAGE_TYPE_TO_DIR.items()}


class PageFrontmatter(BaseModel):
    type: PageType
    title: str
    summary: str = ""
    status: PageStatus = "draft"
    created: str = Field(default_factory=lambda: date.today().isoformat())
    updated: str = Field(default_factory=lambda: date.today().isoformat())
    sources: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    domain: str = "general"
    topic: str | None = None
    relations: list[PageRelation] = Field(default_factory=list)
    zotero_key: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    hero_image: str | None = None
    hero_caption: str = ""
    project: str | None = None
    project_role: ProjectRole | None = None
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: str | None = None


class WikiPage(BaseModel):
    slug: str
    rel_path: str  # POSIX path relative to vault root, e.g. wiki/papers/foo.md
    frontmatter: PageFrontmatter
    body: str
    wikilinks: list[str] = Field(default_factory=list)
    char_count: int = 0


class ConceptUpdate(BaseModel):
    slug: str = Field(description="Lowercase hyphenated slug (ASCII or concise CJK), no .md extension")
    title: str = Field(description="Concise concept name")
    summary: str = Field(description="One-sentence TL;DR for wiki/index.md")
    tags: list[str] = Field(default_factory=list)
    key_points: list[str] = Field(
        default_factory=list,
        description="Structured bullet points extracted from the current source with citations",
    )
    related_links: list[str] = Field(
        default_factory=list,
        description="Existing or newly created page slugs to cross-link",
    )


class CompilePlan(BaseModel):
    primary_type: Literal["paper", "source"] = "paper"
    content_kind: ContentKind = "paper"
    domain: str = Field(default="general", description="Primary domain id chosen from the provided Domain Registry")
    topic: str | None = Field(default=None, description="Optional concise sub-topic slug (e.g. rl-training-framework)")
    primary_slug: str = Field(description="Filename slug without .md extension")
    primary_title: str
    primary_summary: str = Field(description="One-sentence TL;DR for wiki/index.md")
    primary_tags: list[str] = Field(default_factory=list)
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    primary_body: str = Field(
        description=(
            "Well-structured Markdown body (without YAML frontmatter) with clear headings, "
            "explicit [[wikilinks]] to related concepts/papers, and source/page citations."
        )
    )
    relations: list[PageRelation] = Field(
        default_factory=list,
        description="Up to 5 typed relations (extends / compares / applied_in / supersedes) pointing to existing slugs",
    )
    concepts: list[ConceptUpdate] = Field(
        default_factory=list,
        description="0 to max_concepts genuinely reusable cross-article concepts (reuse existing slugs first; do not pad)",
    )
    synthesis_title: str | None = Field(
        default=None,
        description="Leave null during normal single-source ingest unless explicitly requested",
    )
    synthesis_summary: str | None = None
    synthesis_body: str | None = None


class SearchHit(BaseModel):
    slug: str
    rel_path: str
    page_type: str
    title: str
    summary: str
    tags: list[str] = Field(default_factory=list)
    score: float = 0.0
    snippet: str = ""
    backlinks: list[str] = Field(default_factory=list)


class LintIssue(BaseModel):
    severity: Literal["error", "warn"]
    code: str
    path: str
    message: str


class LintReport(BaseModel):
    total_pages: int = 0
    total_raw: int = 0
    wiki_chars: int = 0
    raw_chars: int = 0
    bloat_ratio: float = 0.0
    issues: list[LintIssue] = Field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.issues if item.severity == "error")

    @property
    def warn_count(self) -> int:
        return sum(1 for item in self.issues if item.severity == "warn")


class LLMUsage(BaseModel):
    prompt_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class TraceSpan(BaseModel):
    trace_id: str
    span_id: str
    timestamp: str
    op: str = "unknown"
    stage: str = ""
    target: str = ""
    provider: str = ""
    model: str = ""
    attempt: int = 1
    status: Literal["ok", "retry", "error"] = "ok"
    latency_ms: int = 0
    prompt_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    est_cost_cny: float = 0.0
    has_reasoning: bool = False
    output_pages: list[str] = Field(default_factory=list)
    error: str | None = None
    blob_rel_path: str | None = None
