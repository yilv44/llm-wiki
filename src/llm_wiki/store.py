"""Disposable SQLite FTS5 + wikilink index and SHA-256 ingest state ledger."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki.models import SearchHit
from llm_wiki.vault import list_wiki_pages, slugify

_CJK_CHAR_RE = re.compile(r"([\u4e00-\u9fff\u3400-\u4dbf])")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
_LATIN_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-\.]*[A-Za-z0-9]|[A-Za-z0-9]")

_STOPWORDS_EN = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "in", "is", "it", "of", "on", "or", "that", "the", "this",
    "to", "vs", "was", "were", "what", "when", "where", "which", "who", "why", "with",
}
_STOPCHARS_ZH = set("的了是在和与对为什么怎么吗呢这那一个中上下有把被从到用以或等哪谁几很都也就要会能可把让给")
_STOPWORDS_ZH = {
    "今天", "今日", "昨天", "昨日", "最近", "本周", "这周", "近期",
    "内容", "哪些", "什么", "请问", "帮我", "一下", "怎么", "如何",
    "有无", "多少", "一共", "全部", "所有", "收录", "情况",
}

_HISTORICAL_HINTS = (
    "历史", "演进", "演变", "为什么放弃", "放弃", "废弃", "旧方案", "旧版", "曾经",
    "推翻", "取代", "替代", "superseded", "abandoned", "history", "evolution", "pivot", "deprecated",
)

_TEXT_EXTENSIONS = {".md", ".txt", ".json", ".toml", ".yaml", ".yml"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Compute SHA-256 of a file, normalizing CRLF->LF for text files to avoid OS/Obsidian line-ending churn."""
    if path.suffix.lower() in _TEXT_EXTENSIONS:
        normalized = path.read_bytes().replace(b"\r\n", b"\n")
        return hashlib.sha256(normalized).hexdigest()
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_for_fts(text: str) -> str:
    """Space-separate CJK characters while keeping ASCII/Latin words intact for SQLite FTS5."""
    spaced = _CJK_CHAR_RE.sub(r" \1 ", text)
    return re.sub(r"\s+", " ", spaced).strip()


def is_historical_query(query: str) -> bool:
    low = query.lower()
    return any(hint in low for hint in _HISTORICAL_HINTS)


def build_fts_query(raw_query: str) -> str:
    """Build a precision-oriented bilingual FTS5 MATCH expression.

    - Keeps meaningful English/alphanumeric terms (filtering stopwords).
    - Converts contiguous Chinese runs into adjacent bigrams (and short exact phrases)
      instead of noisy isolated unigrams, eliminating false matches on common chars.
    """
    clauses: list[str] = []
    seen: set[str] = set()

    def _add(expr: str) -> None:
        key = expr.lower()
        if key not in seen:
            seen.add(key)
            clauses.append(expr)

    # 1. Latin / numeric / code tokens (e.g. FTS5, BM25, Case-42, v0.3)
    for tok in _LATIN_TOKEN_RE.findall(raw_query):
        low = tok.lower()
        if low in _STOPWORDS_EN:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        escaped = tok.replace('"', '""')
        _add(f'"{escaped}"')

    # 2. Chinese runs: strip stop-characters at edges/inside, then emit bigrams + short phrase
    single_zh_fallback: list[str] = []
    for run in _CJK_RUN_RE.findall(raw_query):
        # Split on stop-characters so phrases don't bridge across "的/了/是/为什么"
        sub_runs = re.split(f"[{''.join(_STOPCHARS_ZH)}]+", run)
        for sub in sub_runs:
            sub = sub.strip()
            if not sub:
                continue
            if len(sub) == 1:
                single_zh_fallback.append(sub)
                continue
            if sub in _STOPWORDS_ZH:
                continue
            # Short exact phrase (2-5 chars) matches adjacent tokens in normalized FTS5
            if 2 <= len(sub) <= 5:
                phrase = " ".join(sub)
                _add(f'"{phrase}"')
            # Adjacent bigrams handle longer Chinese compound words cleanly
            for i in range(len(sub) - 1):
                pair = sub[i : i + 2]
                if pair in _STOPWORDS_ZH:
                    continue
                _add(f'"{pair[0]} {pair[1]}"')

    # Only fall back to single Chinese chars if no stronger terms were extracted
    if not clauses and single_zh_fallback:
        for ch in single_zh_fallback:
            _add(f'"{ch}"')

    return " OR ".join(clauses)


class StateLedger:
    """Tracks SHA-256 fingerprints of ingested raw files in `.wiki/state.json`."""

    def __init__(self, vault_path: Path) -> None:
        self.path = vault_path / ".wiki" / "state.json"
        self.data: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except json.JSONDecodeError:
                self.data = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def get(self, raw_rel_path: str) -> dict[str, Any] | None:
        return self.data.get(raw_rel_path)

    def is_unchanged(self, raw_rel_path: str, file_sha256: str) -> bool:
        rec = self.data.get(raw_rel_path)
        return rec is not None and rec.get("sha256") == file_sha256

    def record(
        self,
        raw_rel_path: str,
        file_sha256: str,
        primary_page: str,
        concept_pages: list[str],
        model: str,
        tokens_used: int = 0,
    ) -> None:
        self.data[raw_rel_path] = {
            "sha256": file_sha256,
            "compiled_at": datetime.now().isoformat(timespec="seconds"),
            "primary_page": primary_page,
            "concept_pages": concept_pages,
            "model": model,
            "tokens_used": tokens_used,
        }
        self.save()


@dataclass
class PageMeta:
    """Lightweight page metadata served directly from SQLite without reading Markdown files."""

    slug: str
    rel_path: str
    page_type: str
    status: str
    project_role: str
    title: str
    summary: str
    tags: list[str] = field(default_factory=list)
    created: str = ""
    updated: str = ""
    domain: str = "general"
    topic: str = ""


def compute_wiki_fingerprint(vault_path: Path) -> str:
    """Fast stat-only fingerprint over wiki/**/*.md (~1-2ms for 100+ files; zero file reads)."""
    wiki_dir = vault_path / "wiki"
    if not wiki_dir.is_dir():
        return "empty"

    records: list[str] = []
    for sub in ("papers", "concepts", "sources", "synthesis"):
        sub_dir = wiki_dir / sub
        if not sub_dir.is_dir():
            continue
        with os.scandir(sub_dir) as it:
            for entry in it:
                if entry.is_file() and entry.name.endswith(".md"):
                    st = entry.stat()
                    records.append(f"{sub}/{entry.name}:{st.st_mtime_ns}:{st.st_size}")

    projects_dir = wiki_dir / "projects"
    if projects_dir.is_dir():
        stack = [projects_dir]
        while stack:
            cur = stack.pop()
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir():
                        stack.append(Path(entry.path))
                    elif entry.is_file() and entry.name.endswith(".md"):
                        st = entry.stat()
                        rel = Path(entry.path).relative_to(wiki_dir).as_posix()
                        records.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")

    if not records:
        return "empty"
    records.sort()
    h = hashlib.sha1("\n".join(records).encode("utf-8")).hexdigest()[:20]
    return f"{len(records)}:{h}"


class WikiStore:
    """Disposable local SQLite FTS5 + wikilink edge cache (`.wiki/index.sqlite`)."""

    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path.resolve()
        self.db_path = self.vault_path / ".wiki" / "index.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS pages (
                    slug TEXT PRIMARY KEY,
                    rel_path TEXT UNIQUE NOT NULL,
                    page_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    project_role TEXT NOT NULL DEFAULT '',
                    domain TEXT NOT NULL DEFAULT 'general',
                    topic TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    sources TEXT NOT NULL,
                    created TEXT NOT NULL DEFAULT '',
                    updated TEXT NOT NULL,
                    char_count INTEGER NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                    slug UNINDEXED,
                    title,
                    summary,
                    tags,
                    body,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS links (
                    source_slug TEXT NOT NULL,
                    target_raw TEXT NOT NULL,
                    target_slug TEXT NOT NULL,
                    rel_type TEXT NOT NULL DEFAULT 'mentions',
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_slug);
                CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_slug);
                """
            )
            # Seamless schema migrations for older vaults
            cols = {r[1] for r in conn.execute("PRAGMA table_info(pages)").fetchall()}
            if "status" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN status TEXT NOT NULL DEFAULT 'draft'")
            if "project_role" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN project_role TEXT NOT NULL DEFAULT ''")
            if "domain" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN domain TEXT NOT NULL DEFAULT 'general'")
            if "topic" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN topic TEXT NOT NULL DEFAULT ''")
            if "created" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN created TEXT NOT NULL DEFAULT ''")
                # Force next ensure_fresh() to populate `created` from Markdown frontmatter
                conn.execute("DELETE FROM meta WHERE key = 'vault_fingerprint'")

            link_cols = {r[1] for r in conn.execute("PRAGMA table_info(links)").fetchall()}
            if "rel_type" not in link_cols:
                conn.execute("ALTER TABLE links ADD COLUMN rel_type TEXT NOT NULL DEFAULT 'mentions'")
            if "note" not in link_cols:
                conn.execute("ALTER TABLE links ADD COLUMN note TEXT NOT NULL DEFAULT ''")

    def page_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM pages").fetchone()
        return int(row[0]) if row else 0

    def ensure_fresh(self) -> bool:
        """Rebuild SQLite only when wiki/**/*.md stat fingerprint changed. Returns True if rebuilt."""
        fp = compute_wiki_fingerprint(self.vault_path)
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'vault_fingerprint'").fetchone()
            cached_fp = str(row[0]) if row else ""
            if cached_fp == fp:
                return False
        self.rebuild(fingerprint=fp)
        return True

    def list_page_metas(self) -> list[PageMeta]:
        """Return lightweight metadata for all indexed pages in a single SQLite query (<1ms)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT slug, rel_path, page_type, status, project_role, domain, topic,
                       title, summary, tags, created, updated
                FROM pages
                ORDER BY page_type, slug
                """
            ).fetchall()
        return [
            PageMeta(
                slug=r["slug"],
                rel_path=r["rel_path"],
                page_type=r["page_type"],
                status=r["status"],
                project_role=r["project_role"],
                title=r["title"],
                summary=r["summary"],
                tags=json.loads(r["tags"]),
                created=r["created"] or r["updated"] or "",
                updated=r["updated"] or "",
                domain=r["domain"] or "general",
                topic=r["topic"] or "",
            )
            for r in rows
        ]

    def list_pages_filtered(
        self,
        *,
        domain: str | None = None,
        page_type: str | None = None,
        status: str | None = None,
        created_after: str | None = None,
        updated_after: str | None = None,
        sort_by: str = "updated",
        limit: int = 25,
    ) -> list[PageMeta]:
        """Structured metadata query over SQLite pages table (<1ms)."""
        sql = """
            SELECT slug, rel_path, page_type, status, project_role, domain, topic,
                   title, summary, tags, created, updated
            FROM pages
            WHERE 1=1
        """
        params: list[Any] = []
        if domain and domain.strip() and domain.strip().lower() != "all":
            sql += " AND lower(domain) = ?"
            params.append(domain.strip().lower())
        if page_type and page_type.strip() and page_type.strip().lower() != "all":
            sql += " AND lower(page_type) = ?"
            params.append(page_type.strip().lower())
        if status and status.strip() and status.strip().lower() != "all":
            sql += " AND lower(status) = ?"
            params.append(status.strip().lower())
        if created_after and created_after.strip():
            sql += " AND created >= ?"
            params.append(created_after.strip()[:10])
        if updated_after and updated_after.strip():
            sql += " AND updated >= ?"
            params.append(updated_after.strip()[:10])

        order_col = "created DESC, updated DESC" if sort_by == "created" else (
            "title ASC" if sort_by == "title" else "updated DESC, created DESC"
        )
        sql += f" ORDER BY {order_col} LIMIT ?"
        params.append(max(1, min(int(limit), 100)))

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            PageMeta(
                slug=r["slug"],
                rel_path=r["rel_path"],
                page_type=r["page_type"],
                status=r["status"],
                project_role=r["project_role"],
                title=r["title"],
                summary=r["summary"],
                tags=json.loads(r["tags"]),
                created=r["created"] or r["updated"] or "",
                updated=r["updated"] or "",
                domain=r["domain"] or "general",
                topic=r["topic"] or "",
            )
            for r in rows
        ]

    def rebuild(self, *, fingerprint: str | None = None) -> int:
        """Rebuild the entire SQLite index deterministically from Markdown files."""
        fp = fingerprint if fingerprint is not None else compute_wiki_fingerprint(self.vault_path)
        pages = list_wiki_pages(self.vault_path)
        lookup: dict[str, str] = {}
        for page in pages:
            lookup[page.slug.lower()] = page.slug
            lookup[page.frontmatter.title.strip().lower()] = page.slug
            lookup[slugify(page.frontmatter.title).lower()] = page.slug

        with self._connect() as conn:
            conn.execute("DELETE FROM pages")
            conn.execute("DELETE FROM pages_fts")
            conn.execute("DELETE FROM links")

            for page in pages:
                tags_json = json.dumps(page.frontmatter.tags, ensure_ascii=False)
                sources_json = json.dumps(page.frontmatter.sources, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO pages
                    (slug, rel_path, page_type, status, project_role, domain, topic, title, summary, tags, sources, created, updated, char_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        page.slug,
                        page.rel_path,
                        page.frontmatter.type,
                        page.frontmatter.status,
                        page.frontmatter.project_role or "",
                        page.frontmatter.domain or "general",
                        page.frontmatter.topic or "",
                        page.frontmatter.title,
                        page.frontmatter.summary,
                        tags_json,
                        sources_json,
                        page.frontmatter.created or page.frontmatter.updated,
                        page.frontmatter.updated,
                        page.char_count,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO pages_fts (slug, title, summary, tags, body)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        page.slug,
                        normalize_for_fts(page.frontmatter.title),
                        normalize_for_fts(page.frontmatter.summary),
                        normalize_for_fts(" ".join(page.frontmatter.tags)),
                        normalize_for_fts(page.body),
                    ),
                )

                def _resolve_target(raw_t: str) -> str:
                    base_t = raw_t.split("/")[-1]
                    return (
                        lookup.get(raw_t.lower())
                        or lookup.get(base_t.lower())
                        or lookup.get(slugify(base_t).lower())
                        or slugify(base_t)
                    )

                typed_targets: set[tuple[str, str]] = set()
                for rel in page.frontmatter.relations:
                    res_t = _resolve_target(rel.target)
                    if res_t and res_t != page.slug:
                        typed_targets.add((rel.type, res_t))
                        conn.execute(
                            "INSERT INTO links (source_slug, target_raw, target_slug, rel_type, note) VALUES (?, ?, ?, ?, ?)",
                            (page.slug, rel.target, res_t, rel.type, rel.note or ""),
                        )
                for sup_t in page.frontmatter.supersedes:
                    res_t = _resolve_target(sup_t)
                    if res_t and res_t != page.slug and ("supersedes", res_t) not in typed_targets:
                        typed_targets.add(("supersedes", res_t))
                        conn.execute(
                            "INSERT INTO links (source_slug, target_raw, target_slug, rel_type, note) VALUES (?, ?, ?, ?, ?)",
                            (page.slug, sup_t, res_t, "supersedes", ""),
                        )

                for raw_target in page.wikilinks:
                    resolved = _resolve_target(raw_target)
                    conn.execute(
                        "INSERT INTO links (source_slug, target_raw, target_slug, rel_type, note) VALUES (?, ?, ?, 'mentions', '')",
                        (page.slug, raw_target, resolved),
                    )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('vault_fingerprint', ?)",
                (fp,),
            )
        return len(pages)

    def get_backlinks(self, slug: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT source_slug FROM links WHERE target_slug = ? AND source_slug != ? ORDER BY source_slug",
                (slug, slug),
            ).fetchall()
        return [r["source_slug"] for r in rows]

    def get_outlinks(self, slug: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT l.target_slug
                FROM links l
                JOIN pages p ON p.slug = l.target_slug
                WHERE l.source_slug = ? AND l.target_slug != ?
                ORDER BY l.target_slug
                """,
                (slug, slug),
            ).fetchall()
        return [r["target_slug"] for r in rows]

    def get_typed_links(self, slug: str) -> dict[str, list[dict[str, str]]]:
        """Return explicit typed relations (outgoing and incoming) excluding generic mentions."""
        with self._connect() as conn:
            out_rows = conn.execute(
                """
                SELECT DISTINCT l.rel_type, l.target_slug AS slug, l.note
                FROM links l
                JOIN pages p ON p.slug = l.target_slug
                WHERE l.source_slug = ? AND l.target_slug != ? AND l.rel_type != 'mentions'
                ORDER BY l.rel_type, l.target_slug
                """,
                (slug, slug),
            ).fetchall()
            in_rows = conn.execute(
                """
                SELECT DISTINCT l.rel_type, l.source_slug AS slug, l.note
                FROM links l
                JOIN pages p ON p.slug = l.source_slug
                WHERE l.target_slug = ? AND l.source_slug != ? AND l.rel_type != 'mentions'
                ORDER BY l.rel_type, l.source_slug
                """,
                (slug, slug),
            ).fetchall()
        return {
            "outgoing": [{"type": r["rel_type"], "slug": r["slug"], "note": r["note"]} for r in out_rows],
            "incoming": [{"type": r["rel_type"], "slug": r["slug"], "note": r["note"]} for r in in_rows],
        }

    def get_neighbors(self, slug: str) -> list[str]:
        seen: set[str] = set()
        neighbors: list[str] = []
        for s in self.get_outlinks(slug) + self.get_backlinks(slug):
            if s not in seen:
                seen.add(s)
                neighbors.append(s)
        return neighbors

    def get_page_row(self, slug: str) -> SearchHit | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pages WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        return SearchHit(
            slug=row["slug"],
            rel_path=row["rel_path"],
            page_type=row["page_type"],
            title=row["title"],
            summary=row["summary"],
            tags=json.loads(row["tags"]),
            backlinks=self.get_backlinks(row["slug"]),
        )

    def search(
        self,
        query: str,
        limit: int = 8,
        page_type: str | None = None,
        *,
        include_superseded_penalty: bool = True,
    ) -> list[SearchHit]:
        """Search wiki pages using properly weighted SQLite FTS5 BM25 + status awareness."""
        fts_expr = build_fts_query(query)
        historical = is_historical_query(query)
        fetch_limit = max(limit * 3, 20)
        hits: list[SearchHit] = []

        def _backlinks_in_conn(conn: sqlite3.Connection, slug: str) -> list[str]:
            brows = conn.execute(
                "SELECT DISTINCT source_slug FROM links WHERE target_slug = ? AND source_slug != ? ORDER BY source_slug",
                (slug, slug),
            ).fetchall()
            return [r["source_slug"] for r in brows]

        with self._connect() as conn:
            if fts_expr:
                # 5 columns in pages_fts: slug (UNINDEXED -> 0.0), title (4.0), summary (2.5), tags (2.0), body (1.0)
                sql = """
                    SELECT
                        p.slug, p.rel_path, p.page_type, p.status, p.project_role,
                        p.title, p.summary, p.tags,
                        bm25(pages_fts, 0.0, 4.0, 2.5, 2.0, 1.0) AS rank_score,
                        snippet(pages_fts, 4, '[', ']', ' ... ', 20) AS snip
                    FROM pages_fts
                    JOIN pages p ON p.slug = pages_fts.slug
                    WHERE pages_fts MATCH ?
                """
                params: list[Any] = [fts_expr]
                if page_type:
                    sql += " AND p.page_type = ?"
                    params.append(page_type)
                sql += " ORDER BY rank_score ASC LIMIT ?"
                params.append(fetch_limit)
                try:
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.OperationalError:
                    rows = []

                for row in rows:
                    raw_score = max(0.001, -float(row["rank_score"]))
                    # Gently discount superseded pages unless user asks about history/pivots
                    if include_superseded_penalty and not historical and row["status"] == "superseded":
                        raw_score *= 0.55
                    if row["project_role"] == "overview":
                        raw_score *= 1.15
                    hits.append(
                        SearchHit(
                            slug=row["slug"],
                            rel_path=row["rel_path"],
                            page_type=row["page_type"],
                            title=row["title"],
                            summary=row["summary"],
                            tags=json.loads(row["tags"]),
                            score=round(raw_score, 4),
                            snippet=row["snip"] or "",
                            backlinks=_backlinks_in_conn(conn, row["slug"]),
                        )
                    )
                hits.sort(key=lambda h: h.score, reverse=True)
                hits = hits[:limit]

            # Fallback substring search if FTS returned nothing
            if not hits and query.strip():
                like_pat = f"%{query.strip()}%"
                sql = """
                    SELECT slug, rel_path, page_type, title, summary, tags
                    FROM pages
                    WHERE (title LIKE ? OR summary LIKE ? OR tags LIKE ? OR slug LIKE ?)
                """
                params = [like_pat, like_pat, like_pat, like_pat]
                if page_type:
                    sql += " AND page_type = ?"
                    params.append(page_type)
                sql += " ORDER BY updated DESC LIMIT ?"
                params.append(limit)
                for row in conn.execute(sql, params).fetchall():
                    hits.append(
                        SearchHit(
                            slug=row["slug"],
                            rel_path=row["rel_path"],
                            page_type=row["page_type"],
                            title=row["title"],
                            summary=row["summary"],
                            tags=json.loads(row["tags"]),
                            score=0.5,
                            snippet=row["summary"],
                            backlinks=_backlinks_in_conn(conn, row["slug"]),
                        )
                    )
        return hits
