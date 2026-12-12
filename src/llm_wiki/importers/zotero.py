"""Safe read-only Zotero local SQLite + PDF/highlights/notes importer."""

from __future__ import annotations

import contextlib
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import html2text

from llm_wiki.importers.pdf import extract_pdf
from llm_wiki.vault import dump_markdown_frontmatter, slugify

_COLOR_LABELS = {
    "#ffd400": "Yellow",
    "#ff6666": "Red",
    "#5fb236": "Green",
    "#2ea8e5": "Blue",
    "#a28ae5": "Purple",
    "#e56eee": "Magenta",
    "#f19837": "Orange",
    "#aaaaaa": "Gray",
}

_EXCLUDED_ITEM_TYPES = {"attachment", "note", "annotation"}


@dataclass
class ZoteroAnnotation:
    page_label: str
    text: str
    comment: str
    color: str
    sort_index: str


@dataclass
class ZoteroNote:
    title: str
    markdown: str


@dataclass
class ZoteroPaper:
    item_id: int
    key: str
    item_type: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    date_raw: str = ""
    abstract: str = ""
    doi: str = ""
    url: str = ""
    date_modified: str = ""
    collections: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    pdf_path: Path | None = None
    annotations: list[ZoteroAnnotation] = field(default_factory=list)
    notes: list[ZoteroNote] = field(default_factory=list)


def resolve_zotero_db_dir(zotero_dir: Path | str) -> Path:
    """Locate the directory containing zotero.sqlite (supports passing parent or storage dir)."""
    candidate = Path(zotero_dir).expanduser().resolve()
    if (candidate / "zotero.sqlite").is_file():
        return candidate
    if (candidate.parent / "zotero.sqlite").is_file():
        return candidate.parent
    if (candidate / "storage" / "zotero.sqlite").is_file():
        return candidate / "storage"
    raise FileNotFoundError(
        f"Could not find `zotero.sqlite` in `{candidate}` (or parent/storage subfolder). "
        "Update `[zotero].data_dir` in `wiki.toml`."
    )


@contextlib.contextmanager
def open_zotero_readonly_copy(zotero_dir: Path | str) -> Iterator[tuple[sqlite3.Connection, Path]]:
    """Copy zotero.sqlite (+ WAL/SHM) to a temp dir and open read-only to avoid lock conflicts."""
    db_dir = resolve_zotero_db_dir(zotero_dir)
    temp_dir = Path(tempfile.mkdtemp(prefix="llm_wiki_zotero_"))
    conn: sqlite3.Connection | None = None
    try:
        for fname in ("zotero.sqlite", "zotero.sqlite-wal", "zotero.sqlite-shm"):
            src = db_dir / fname
            if src.is_file():
                shutil.copy2(src, temp_dir / fname)
        conn = sqlite3.connect(temp_dir / "zotero.sqlite")
        conn.row_factory = sqlite3.Row
        yield conn, db_dir
    finally:
        if conn is not None:
            conn.close()
        shutil.rmtree(temp_dir, ignore_errors=True)


def _html_to_markdown(html: str) -> str:
    conv = html2text.HTML2Text()
    conv.ignore_links = False
    conv.body_width = 0
    return conv.handle(html or "").strip()


def _extract_year(date_str: str) -> int | None:
    match = re.search(r"(19|20)\d{2}", date_str or "")
    return int(match.group(0)) if match else None


def _resolve_attachment_pdf(db_dir: Path, attach_key: str, raw_path: str | None) -> Path | None:
    """Resolve Zotero attachment path to an actual local PDF file."""
    filename = ""
    if raw_path:
        if raw_path.startswith("storage:"):
            filename = raw_path[len("storage:") :].strip()
        else:
            direct = Path(raw_path)
            if direct.is_file() and direct.suffix.lower() == ".pdf":
                return direct

    candidate_dirs = [
        db_dir / "storage" / attach_key,
        db_dir / attach_key,
    ]
    for folder in candidate_dirs:
        if not folder.is_dir():
            continue
        if filename and (folder / filename).is_file():
            return folder / filename
        pdfs = sorted(folder.glob("*.pdf"))
        if pdfs:
            return pdfs[0]
    return None


def list_zotero_collections(zotero_dir: Path | str) -> list[tuple[str, int]]:
    """Return list of (collection_name, item_count)."""
    with open_zotero_readonly_copy(zotero_dir) as (conn, _):
        rows = conn.execute(
            """
            SELECT c.collectionName, COUNT(ci.itemID) AS cnt
            FROM collections c
            LEFT JOIN collectionItems ci ON ci.collectionID = c.collectionID
                AND ci.itemID NOT IN (SELECT itemID FROM deletedItems)
            GROUP BY c.collectionID
            ORDER BY c.collectionName COLLATE NOCASE ASC
            """
        ).fetchall()
    return [(r["collectionName"], int(r["cnt"])) for r in rows]


def list_zotero_papers(
    zotero_dir: Path | str,
    *,
    collection: str | None = None,
    search: str | None = None,
    keys: list[str] | None = None,
    limit: int = 25,
) -> list[ZoteroPaper]:
    """Query top-level Zotero items with PDFs, annotations, and notes (read-only)."""
    with open_zotero_readonly_copy(zotero_dir) as (conn, db_dir):
        # Load item field metadata in bulk for fast lookup
        field_rows = conn.execute(
            """
            SELECT id.itemID, f.fieldName, idv.value
            FROM itemData id
            JOIN fields f ON f.fieldID = id.fieldID
            JOIN itemDataValues idv ON idv.valueID = id.valueID
            WHERE f.fieldName IN ('title', 'date', 'abstractNote', 'DOI', 'url')
            """
        ).fetchall()
        fields_by_item: dict[int, dict[str, str]] = {}
        for row in field_rows:
            fields_by_item.setdefault(row["itemID"], {})[row["fieldName"]] = row["value"] or ""

        # Load creators
        creator_rows = conn.execute(
            """
            SELECT ic.itemID, c.firstName, c.lastName, ic.orderIndex
            FROM itemCreators ic
            JOIN creators c ON c.creatorID = ic.creatorID
            ORDER BY ic.itemID, ic.orderIndex
            """
        ).fetchall()
        creators_by_item: dict[int, list[str]] = {}
        for row in creator_rows:
            full = f"{row['firstName'] or ''} {row['lastName'] or ''}".strip()
            if full:
                creators_by_item.setdefault(row["itemID"], []).append(full)

        # Load collections per item
        coll_rows = conn.execute(
            """
            SELECT ci.itemID, c.collectionName
            FROM collectionItems ci
            JOIN collections c ON c.collectionID = ci.collectionID
            """
        ).fetchall()
        colls_by_item: dict[int, list[str]] = {}
        for row in coll_rows:
            colls_by_item.setdefault(row["itemID"], []).append(row["collectionName"])

        # Load tags per item
        tag_rows = conn.execute(
            """
            SELECT it.itemID, t.name
            FROM itemTags it
            JOIN tags t ON t.tagID = it.tagID
            """
        ).fetchall()
        tags_by_item: dict[int, list[str]] = {}
        for row in tag_rows:
            if row["name"]:
                tags_by_item.setdefault(row["itemID"], []).append(row["name"])

        # Load attachments (PDF) grouped by parentItemID
        attach_rows = conn.execute(
            """
            SELECT ia.itemID, ia.parentItemID, i.key, ia.contentType, ia.path
            FROM itemAttachments ia
            JOIN items i ON i.itemID = ia.itemID
            WHERE ia.itemID NOT IN (SELECT itemID FROM deletedItems)
            """
        ).fetchall()
        pdf_by_parent: dict[int, tuple[int, Path]] = {}
        attach_ids_by_parent: dict[int, list[int]] = {}
        for row in attach_rows:
            parent_id = row["parentItemID"]
            if parent_id is None:
                continue
            attach_ids_by_parent.setdefault(parent_id, []).append(row["itemID"])
            if row["contentType"] == "application/pdf" or (row["path"] or "").lower().endswith(".pdf"):
                resolved = _resolve_attachment_pdf(db_dir, row["key"], row["path"])
                if resolved and parent_id not in pdf_by_parent:
                    pdf_by_parent[parent_id] = (row["itemID"], resolved)

        # Load annotations grouped by attachment itemID
        annot_rows = conn.execute(
            """
            SELECT ia.parentItemID, ia.text, ia.comment, ia.color, ia.pageLabel, ia.sortIndex
            FROM itemAnnotations ia
            WHERE ia.itemID NOT IN (SELECT itemID FROM deletedItems)
            ORDER BY ia.sortIndex ASC
            """
        ).fetchall()
        annots_by_attach: dict[int, list[ZoteroAnnotation]] = {}
        for row in annot_rows:
            text = (row["text"] or "").strip()
            comment = (row["comment"] or "").strip()
            if not text and not comment:
                continue
            annots_by_attach.setdefault(row["parentItemID"], []).append(
                ZoteroAnnotation(
                    page_label=str(row["pageLabel"] or "").strip(),
                    text=text,
                    comment=comment,
                    color=(row["color"] or "").strip().lower(),
                    sort_index=str(row["sortIndex"] or ""),
                )
            )

        # Load child notes grouped by parentItemID
        note_rows = conn.execute(
            """
            SELECT n.parentItemID, n.title, n.note
            FROM itemNotes n
            WHERE n.parentItemID IS NOT NULL
              AND n.itemID NOT IN (SELECT itemID FROM deletedItems)
            """
        ).fetchall()
        notes_by_parent: dict[int, list[ZoteroNote]] = {}
        for row in note_rows:
            md = _html_to_markdown(row["note"] or "")
            if md:
                notes_by_parent.setdefault(row["parentItemID"], []).append(
                    ZoteroNote(title=(row["title"] or "Note").strip(), markdown=md)
                )

        # Fetch top-level candidate items ordered by most recently modified
        item_rows = conn.execute(
            """
            SELECT i.itemID, i.key, it.typeName, i.dateModified
            FROM items i
            JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
            WHERE i.itemID NOT IN (SELECT itemID FROM deletedItems)
            ORDER BY i.dateModified DESC
            """
        ).fetchall()

        key_filter = {k.strip().upper() for k in keys} if keys else None
        coll_filter = collection.strip().lower() if collection else None
        search_filter = search.strip().lower() if search else None

        results: list[ZoteroPaper] = []
        for row in item_rows:
            type_name = row["typeName"]
            if type_name in _EXCLUDED_ITEM_TYPES:
                continue

            item_id = int(row["itemID"])
            item_key = str(row["key"])
            if key_filter and item_key.upper() not in key_filter:
                continue

            fmap = fields_by_item.get(item_id, {})
            title = fmap.get("title", "").strip()
            if not title:
                continue

            item_colls = colls_by_item.get(item_id, [])
            if coll_filter and not any(coll_filter in c.lower() for c in item_colls):
                continue

            authors = creators_by_item.get(item_id, [])
            tags = tags_by_item.get(item_id, [])
            if search_filter:
                haystack = " ".join([title, " ".join(authors), " ".join(tags), fmap.get("abstractNote", "")]).lower()
                if search_filter not in haystack:
                    continue

            # Gather annotations across all attachments of this paper
            annots: list[ZoteroAnnotation] = []
            for aid in attach_ids_by_parent.get(item_id, []):
                annots.extend(annots_by_attach.get(aid, []))
            annots.sort(key=lambda a: a.sort_index)

            pdf_entry = pdf_by_parent.get(item_id)
            paper = ZoteroPaper(
                item_id=item_id,
                key=item_key,
                item_type=type_name,
                title=title,
                authors=authors,
                year=_extract_year(fmap.get("date", "")),
                date_raw=fmap.get("date", ""),
                abstract=fmap.get("abstractNote", "").strip(),
                doi=fmap.get("DOI", "").strip(),
                url=fmap.get("url", "").strip(),
                date_modified=str(row["dateModified"] or ""),
                collections=item_colls,
                tags=tags,
                pdf_path=pdf_entry[1] if pdf_entry else None,
                annotations=annots,
                notes=notes_by_parent.get(item_id, []),
            )
            results.append(paper)
            if len(results) >= limit:
                break

        return results


def _is_dictionary_lookup_annotation(text: str, comment: str) -> bool:
    """Filter out single-word Zotero dictionary/translation popups (e.g. wrapped in `🔤...🔤`)."""
    c = comment.strip()
    if not c:
        return False
    if "🔤" in c and len(text.split()) <= 3:
        return True
    return False


def export_zotero_paper_to_raw(paper: ZoteroPaper, vault_path: Path) -> Path:
    """Export a Zotero paper (metadata + highlights + notes + paginated PDF text) into raw/papers/."""
    year_prefix = f"{paper.year}-" if paper.year else ""
    slug = slugify(f"{year_prefix}{paper.title}", max_len=64)
    target = vault_path / "raw" / "papers" / f"{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)

    extracted_pdf = None
    hero_image: str | None = None
    hero_caption = ""
    if paper.pdf_path and paper.pdf_path.is_file():
        extracted_pdf = extract_pdf(paper.pdf_path)
        try:
            from llm_wiki.media import extract_hero_figure_from_pdf

            fig = extract_hero_figure_from_pdf(paper.pdf_path, vault_path, slug)
            if fig is not None:
                hero_image = fig.rel_path
                hero_caption = fig.caption
        except Exception:
            pass

    meta = {
        "source_type": "zotero_paper",
        "zotero_key": paper.key,
        "title": paper.title,
        "authors": paper.authors,
        "year": paper.year,
        "doi": paper.doi or None,
        "url": paper.url or None,
        "collections": paper.collections,
        "tags": paper.tags,
        "pdf_path": str(paper.pdf_path) if paper.pdf_path else None,
        "hero_image": hero_image,
        "hero_caption": hero_caption or None,
        "imported_at": date.today().isoformat(),
    }

    sections: list[str] = [f"# {paper.title}"]

    info_lines: list[str] = []
    if paper.authors:
        info_lines.append(f"- **Authors**: {', '.join(paper.authors)}")
    if paper.year:
        info_lines.append(f"- **Year**: {paper.year}")
    if paper.collections:
        info_lines.append(f"- **Zotero Collections**: {', '.join(paper.collections)}")
    if paper.doi:
        info_lines.append(f"- **DOI**: {paper.doi}")
    if paper.url:
        info_lines.append(f"- **URL**: {paper.url}")
    if info_lines:
        sections.append("\n".join(info_lines))

    if paper.abstract:
        sections.append(f"## Abstract\n\n{paper.abstract}")

    # Combine Zotero DB annotations + embedded PDF annotations (deduplicated)
    highlight_lines: list[str] = []
    seen_quotes: set[str] = set()
    for ann in paper.annotations:
        if _is_dictionary_lookup_annotation(ann.text, ann.comment):
            continue
        page_tag = f"[p.{ann.page_label}]" if ann.page_label else "[p.?]"
        color_name = _COLOR_LABELS.get(ann.color, ann.color or "highlight")
        if ann.text:
            seen_quotes.add(re.sub(r"\s+", " ", ann.text).lower()[:120])
            highlight_lines.append(f"- **{page_tag} ({color_name})**: > {ann.text}")
        if ann.comment:
            prefix = "  - **My Comment**: " if ann.text else f"- **{page_tag} Note**: "
            highlight_lines.append(f"{prefix}{ann.comment}")

    if extracted_pdf:
        for pdf_ann in extracted_pdf.annotations:
            norm_q = re.sub(r"\s+", " ", pdf_ann.quote).lower()[:120]
            if norm_q and norm_q in seen_quotes:
                continue
            page_tag = f"[p.{pdf_ann.page}]"
            if pdf_ann.quote:
                highlight_lines.append(f"- **{page_tag} (PDF {pdf_ann.kind})**: > {pdf_ann.quote}")
            if pdf_ann.comment:
                prefix = "  - **My Comment**: " if pdf_ann.quote else f"- **{page_tag} PDF Note**: "
                highlight_lines.append(f"{prefix}{pdf_ann.comment}")

    note_blocks: list[str] = []
    for note in paper.notes:
        note_blocks.append(f"### {note.title}\n\n{note.markdown}")

    if highlight_lines or note_blocks:
        human_section = [
            "## My Zotero Highlights & Notes",
            "",
            "> High-priority personal highlights, comments, and notes from Zotero.",
            "",
        ]
        if highlight_lines:
            human_section.append("### Highlights & Comments")
            human_section.append("")
            human_section.extend(highlight_lines)
            human_section.append("")
        if note_blocks:
            human_section.append("### Zotero Notes")
            human_section.append("")
            human_section.extend(note_blocks)
        sections.append("\n".join(human_section).strip())

    if extracted_pdf and extracted_pdf.pages_markdown:
        sections.append(
            f"## Paper Text ({extracted_pdf.page_count} pages)\n\n{extracted_pdf.pages_markdown}"
        )

    body = "\n\n".join(sections) + "\n"
    target.write_text(dump_markdown_frontmatter(meta, body), encoding="utf-8")
    return target
