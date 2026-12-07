"""PDF text (with page markers) and embedded annotation extraction via PyMuPDF."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf


@dataclass
class PdfAnnotation:
    page: int
    kind: str
    quote: str = ""
    comment: str = ""


@dataclass
class ExtractedPdf:
    title: str
    page_count: int
    pages_markdown: str
    annotations: list[PdfAnnotation] = field(default_factory=list)


def _clean_page_text(raw_text: str) -> str:
    # Join soft hyphenated line breaks and collapse excessive blank lines
    text = re.sub(r"-\r?\n(?=[a-z])", "", raw_text)
    text = re.sub(r"\r\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pdf(pdf_path: Path, max_pages: int | None = None) -> ExtractedPdf:
    """Extract paginated text and embedded PDF highlights/comments."""
    pdf_path = pdf_path.expanduser().resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = pymupdf.open(pdf_path)
    try:
        meta_title = (doc.metadata or {}).get("title") or ""
        title = meta_title.strip() or pdf_path.stem
        total_pages = len(doc)
        limit = min(total_pages, max_pages) if max_pages else total_pages

        page_chunks: list[str] = []
        annotations: list[PdfAnnotation] = []

        for idx in range(limit):
            page = doc[idx]
            page_num = idx + 1
            text = _clean_page_text(page.get_text("text"))
            if text:
                page_chunks.append(f"### [p.{page_num}]\n\n{text}")

            # Extract embedded PDF annotations (Highlight / Underline / Text / FreeText)
            for annot in page.annots() or []:
                annot_type = (annot.type[1] if annot.type else "").strip()
                if annot_type not in {"Highlight", "Underline", "Squiggly", "StrikeOut", "Text", "FreeText"}:
                    continue
                info = annot.info or {}
                comment = (info.get("content") or "").strip()
                quote = ""
                if annot_type in {"Highlight", "Underline", "Squiggly", "StrikeOut"}:
                    try:
                        quote = page.get_textbox(annot.rect).strip()
                        quote = re.sub(r"\s+", " ", quote)
                    except Exception:
                        quote = ""
                if quote or comment:
                    annotations.append(
                        PdfAnnotation(
                            page=page_num,
                            kind=annot_type.lower(),
                            quote=quote,
                            comment=comment,
                        )
                    )

        return ExtractedPdf(
            title=title,
            page_count=total_pages,
            pages_markdown="\n\n".join(page_chunks),
            annotations=annotations,
        )
    finally:
        doc.close()
