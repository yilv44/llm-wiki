"""Representative hero figure extraction from PDFs, arXiv HTML, and web articles (0 LLM tokens)."""

from __future__ import annotations

import os
import re
import tempfile
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import pymupdf

from llm_wiki.vault import dump_markdown_frontmatter, list_wiki_pages, parse_markdown_frontmatter, slugify

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_DIRECT_DOMAINS = (
    "mp.weixin.qq.com",
    "weixin.qq.com",
    "mmbiz.qpic.cn",
    "mmbiz.qlogo.cn",
    "zhihu.com",
    "zhimg.com",
    "juejin.cn",
    "csdn.net",
)

_JUNK_IMG_RE = re.compile(
    r"(?:logo|avatar|icon|favicon|badge|shields\.io|qrcode|qr[-_]?code|emoji|smiley|"
    r"pixel|tracker|analytics|spinner|loading|button|banner[-_]?ad|author[-_]?photo|"
    r"headshot|profile[-_]?pic|wechat[-_]?qr|subscribe|sponsor|placeholder|blank\.gif|1x1)",
    re.I,
)
_GOOD_CAPTION_RE = re.compile(
    r"(?:figure\s*[12]|fig\.?\s*[12]|architecture|overview|framework|pipeline|system|"
    r"workflow|design|diagram|comparison|illustration|topology|架构|总览|流程|框架|系统)",
    re.I,
)
_CAPTION_START_RE = re.compile(r"^(?:Figure|Fig\.?)\s*(\d+)\s*[:.\-–—]?\s*(.*)", re.I | re.S)
_ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|ar5iv\.labs\.arxiv\.org/html/)(\d{4}\.\d{4,5})(?:v\d+)?",
    re.I,
)
_GITHUB_REPO_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$")


@dataclass
class ExtractedFigure:
    rel_path: str  # e.g. "wiki/assets/<slug>-fig1.png"
    caption: str = ""
    source: str = "pdf_crop"  # ar5iv | pdf_crop | pdf_image | web_img | og_image | github_img
    width: int = 0
    height: int = 0


def _should_bypass_proxy(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _DIRECT_DOMAINS)


def _make_http_client(url: str, *, timeout: float = 20.0, referer: str = "") -> httpx.Client:
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": headers,
    }
    if _should_bypass_proxy(url):
        kwargs["trust_env"] = False
    elif not any(
        os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    ):
        sys_proxies = urllib.request.getproxies()
        detected = sys_proxies.get("https") or sys_proxies.get("http")
        if detected:
            kwargs["proxy"] = detected
    return httpx.Client(**kwargs)


def _save_pixmap_png(pix: pymupdf.Pixmap, dest: Path, *, max_width: int = 1400) -> tuple[int, int]:
    """Convert any PyMuPDF pixmap to RGB PNG, optionally downscaling wide figures cleanly."""
    if pix.n - pix.alpha > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if pix.alpha:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if pix.width > max_width:
        scale = max_width / float(pix.width)
        tmp_doc = pymupdf.open()
        try:
            p = tmp_doc.new_page(width=pix.width, height=pix.height)
            p.insert_image(p.rect, pixmap=pix)
            pix = p.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        finally:
            tmp_doc.close()
    dest.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(dest))
    return pix.width, pix.height


def _nonwhite_ratio(pix: pymupdf.Pixmap) -> float:
    """Fast check to reject nearly blank or solid-white crops."""
    samples = pix.samples
    if not samples:
        return 0.0
    step = max(1, (len(samples) // 3) // 4000) * pix.n
    checked = 0
    nonwhite = 0
    for i in range(0, len(samples) - 2, step):
        checked += 1
        if samples[i] < 244 or samples[i + 1] < 244 or samples[i + 2] < 244:
            nonwhite += 1
    return (nonwhite / checked) if checked else 0.0


def _clean_caption(raw: str, max_len: int = 180) -> str:
    txt = re.sub(r"\s+", " ", (raw or "")).strip()
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def extract_hero_figure_from_pdf(
    pdf_path: Path,
    vault_path: Path,
    target_slug: str,
    *,
    max_pages: int = 6,
) -> ExtractedFigure | None:
    """Extract 1 representative diagram/figure from a paper PDF (supports vector & raster figures)."""
    pdf_path = pdf_path.expanduser().resolve()
    if not pdf_path.is_file():
        return None

    vault = vault_path.expanduser().resolve()
    clean_slug = slugify(target_slug, max_len=64)
    dest = vault / "wiki" / "assets" / f"{clean_slug}-fig1.png"

    doc = pymupdf.open(pdf_path)
    try:
        limit = min(len(doc), max_pages)

        # Strategy 1: Caption-guided vector+raster smart crop (handles LaTeX/TikZ vector Figure 1!)
        candidates: list[tuple[float, int, pymupdf.Rect, str]] = []
        for idx in range(limit):
            page = doc[idx]
            pw, ph = page.rect.width, page.rect.height
            blocks = page.get_text("blocks")

            for blk in blocks:
                if len(blk) < 5:
                    continue
                bx0, by0, bx1, by1, btext = blk[0], blk[1], blk[2], blk[3], str(blk[4] or "").strip()
                m = _CAPTION_START_RE.match(btext)
                if not m:
                    continue
                fig_num = int(m.group(1))
                if fig_num > 4:
                    continue

                # Determine clean top boundary below any prose paragraph sitting above the figure
                top_bound = ph * 0.045
                for ob in blocks:
                    ox0, oy0, ox1, oy1, otext = ob[0], ob[1], ob[2], ob[3], str(ob[4] or "").strip()
                    if oy1 >= by0 - 4:
                        continue
                    if _CAPTION_START_RE.match(otext):
                        continue
                    # Ignore small diagram labels; stop only at real multi-sentence prose blocks
                    bw = ox1 - ox0
                    if bw > pw * 0.34 and len(otext) > 130 and ("\n" in otext or ". " in otext):
                        # Only count prose in the same horizontal column (or full-width)
                        overlap = min(ox1, bx1) - max(ox0, bx0)
                        if overlap > min(bw, bx1 - bx0) * 0.35 or bw > pw * 0.65:
                            top_bound = max(top_bound, oy1 + 5)

                visual_rects: list[pymupdf.Rect] = []
                for info in page.get_image_info(xrefs=False):
                    r = pymupdf.Rect(info["bbox"])
                    if r.width >= 40 and r.height >= 25 and r.y0 >= top_bound - 12 and r.y1 <= by0 + 10:
                        visual_rects.append(r)

                for drw in page.get_drawings():
                    r = pymupdf.Rect(drw["rect"])
                    if r.is_empty or r.width > pw * 0.96 and r.height > ph * 0.90:
                        continue
                    if r.width < 6 and r.height < 6:
                        continue
                    if r.y0 >= top_bound - 6 and r.y1 <= by0 + 6:
                        visual_rects.append(r)

                if not visual_rects:
                    continue

                ux0 = min(r.x0 for r in visual_rects)
                uy0 = min(r.y0 for r in visual_rects)
                ux1 = max(r.x1 for r in visual_rects)
                uy1 = max(r.y1 for r in visual_rects)

                # Expand slightly to include crisp diagram edge labels right around drawings
                for ob in blocks:
                    ox0, oy0, ox1, oy1, otext = ob[0], ob[1], ob[2], ob[3], str(ob[4] or "").strip()
                    if oy0 >= uy0 - 12 and oy1 <= by0 - 1 and ox0 >= ux0 - 18 and ox1 <= ux1 + 18:
                        if len(otext) <= 120:
                            ux0 = min(ux0, ox0)
                            uy0 = min(uy0, oy0)
                            ux1 = max(ux1, ox1)
                            uy1 = max(uy1, oy1)

                crop = pymupdf.Rect(
                    max(8.0, ux0 - 8.0),
                    max(8.0, uy0 - 8.0),
                    min(pw - 8.0, ux1 + 8.0),
                    min(by0 - 2.0, uy1 + 6.0),
                )
                cw, ch = crop.width, crop.height
                if cw < 170 or ch < 75:
                    continue
                ratio = cw / max(1.0, ch)
                if ratio < 0.45 or ratio > 4.2:
                    continue

                score = 100.0 - idx * 8.0
                if fig_num == 1:
                    score += 30.0
                elif fig_num == 2:
                    score += 12.0
                if _GOOD_CAPTION_RE.search(btext):
                    score += 22.0
                score += min(25.0, (cw * ch) / 4500.0)
                candidates.append((score, idx, crop, _clean_caption(btext)))

        candidates.sort(key=lambda x: x[0], reverse=True)
        for _score, pg_idx, crop_rect, caption in candidates[:4]:
            pix = doc[pg_idx].get_pixmap(clip=crop_rect, dpi=180, alpha=False)
            if pix.width < 320 or pix.height < 140:
                continue
            if _nonwhite_ratio(pix) < 0.025:
                continue
            w, h = _save_pixmap_png(pix, dest)
            return ExtractedFigure(
                rel_path=f"wiki/assets/{dest.name}",
                caption=caption,
                source="pdf_crop",
                width=w,
                height=h,
            )

        # Strategy 2: Largest embedded raster image in first N pages
        best_raster: tuple[float, int, str] | None = None
        for idx in range(limit):
            page = doc[idx]
            for img in page.get_images(full=True):
                xref = img[0]
                try:
                    meta = doc.extract_image(xref)
                except Exception:
                    continue
                iw, ih = int(meta.get("width") or 0), int(meta.get("height") or 0)
                if iw < 380 or ih < 180:
                    continue
                ratio = iw / max(1.0, float(ih))
                if ratio < 0.45 or ratio > 3.6:
                    continue
                area_score = (iw * ih) / 10000.0 - idx * 15.0
                if best_raster is None or area_score > best_raster[0]:
                    best_raster = (area_score, xref, f"Figure from page {idx + 1}")

        if best_raster is not None:
            _, xref, cap = best_raster
            pix = pymupdf.Pixmap(doc, xref)
            if _nonwhite_ratio(pix) >= 0.025:
                w, h = _save_pixmap_png(pix, dest)
                return ExtractedFigure(
                    rel_path=f"wiki/assets/{dest.name}",
                    caption=cap,
                    source="pdf_image",
                    width=w,
                    height=h,
                )
    finally:
        doc.close()
    return None


class _HtmlFigureParser(HTMLParser):
    """Zero-dependency HTML scanner collecting <figure>/<img> and og:image candidates."""

    _SKIP_CONTAINERS = frozenset({"nav", "aside", "footer"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_figure = False
        self.in_figcaption = False
        self.article_depth = 0
        self.skip_depth = 0
        self._cur_fig_imgs: list[dict[str, str]] = []
        self._cur_caption_parts: list[str] = []
        self.candidates: list[dict[str, Any]] = []
        self.og_image: str = ""
        self._order = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t in {"article", "main"}:
            self.article_depth += 1
        elif t in self._SKIP_CONTAINERS:
            self.skip_depth += 1
        if t == "figure":
            self.in_figure = True
            self._cur_fig_imgs = []
            self._cur_caption_parts = []
        elif t == "figcaption" and self.in_figure:
            self.in_figcaption = True
        elif t == "meta":
            prop = (amap.get("property") or amap.get("name") or "").lower()
            if prop in {"og:image", "twitter:image"} and amap.get("content") and not self.og_image:
                self.og_image = amap["content"].strip()
        elif t == "img":
            if self.skip_depth > 0:
                return
            src = (amap.get("data-src") or amap.get("data-original") or amap.get("src") or "").strip()
            if not src or src.startswith("data:"):
                return
            self._order += 1
            entry = {
                "src": src,
                "alt": amap.get("alt", "").strip(),
                "cls": amap.get("class", "").strip(),
                "width": amap.get("width", "").strip(),
                "height": amap.get("height", "").strip(),
                "order": self._order,
                "in_figure": self.in_figure,
                "in_article": self.article_depth > 0,
                "caption": "",
            }
            if self.in_figure:
                self._cur_fig_imgs.append(entry)
            else:
                self.candidates.append(entry)

    def handle_data(self, data: str) -> None:
        if self.in_figcaption:
            self._cur_caption_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"article", "main"} and self.article_depth > 0:
            self.article_depth -= 1
        elif t in self._SKIP_CONTAINERS and self.skip_depth > 0:
            self.skip_depth -= 1
        if t == "figcaption":
            self.in_figcaption = False
        elif t == "figure" and self.in_figure:
            cap = _clean_caption(" ".join(self._cur_caption_parts))
            for entry in self._cur_fig_imgs:
                entry["caption"] = cap
                self.candidates.append(entry)
            self.in_figure = False
            self._cur_fig_imgs = []
            self._cur_caption_parts = []


def _download_and_save_web_image(
    img_url: str,
    page_url: str,
    dest: Path,
    *,
    timeout: float = 15.0,
) -> tuple[int, int] | None:
    """Download a candidate image URL, validate resolution/aspect via PyMuPDF, and save as PNG."""
    try:
        with _make_http_client(img_url, timeout=timeout, referer=page_url) as client:
            resp = client.get(img_url)
            if resp.status_code != 200:
                return None
            ctype = (resp.headers.get("content-type") or "").lower()
            if "svg" in ctype or "html" in ctype or "xml" in ctype:
                return None
            raw = resp.content
            if len(raw) < 4096 or len(raw) > 8 * 1024 * 1024:
                return None
    except Exception:
        return None

    ext = Path(urlparse(img_url).path).suffix.lower().lstrip(".")
    ftype = ext if ext in {"png", "jpg", "jpeg", "webp", "gif", "bmp"} else "png"
    if "jpeg" in ctype or "jpg" in ctype:
        ftype = "jpg"
    elif "webp" in ctype:
        ftype = "webp"
    elif "png" in ctype:
        ftype = "png"

    try:
        img_doc = pymupdf.open(stream=raw, filetype=ftype)
        try:
            if len(img_doc) == 0:
                return None
            page = img_doc[0]
            iw, ih = int(page.rect.width), int(page.rect.height)
            if iw < 380 or ih < 170:
                return None
            ratio = iw / max(1.0, float(ih))
            if ratio < 0.38 or ratio > 3.8:
                return None
            pix = page.get_pixmap(alpha=False)
            if _nonwhite_ratio(pix) < 0.02:
                return None
            return _save_pixmap_png(pix, dest)
        finally:
            img_doc.close()
    except Exception:
        return None


def extract_hero_figure_from_html(
    html_text: str,
    page_url: str,
    vault_path: Path,
    target_slug: str,
    *,
    source_tag: str = "web_img",
    timeout: float = 15.0,
) -> ExtractedFigure | None:
    """Pick and download the 1 most informative diagram/figure from an HTML page."""
    if not html_text:
        return None
    parser = _HtmlFigureParser()
    try:
        parser.feed(html_text)
    except Exception:
        return None

    scored: list[tuple[float, str, str, str]] = []
    seen_urls: set[str] = set()
    for c in parser.candidates:
        full_url = urljoin(page_url, c["src"])
        if not full_url.startswith(("http://", "https://")) or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        if full_url.lower().split("?")[0].endswith(".svg"):
            continue
        sig = f"{full_url} {c.get('alt', '')} {c.get('cls', '')}"
        if _JUNK_IMG_RE.search(sig):
            continue

        score = 10.0
        if c.get("in_article"):
            score += 25.0
        if c.get("in_figure"):
            score += 40.0
        if "thumbnail" in full_url.lower():
            score -= 22.0
        cap = c.get("caption") or c.get("alt") or ""
        if _GOOD_CAPTION_RE.search(cap):
            score += 36.0
        if c.get("order", 99) <= 6:
            score += max(0.0, 14.0 - c.get("order", 1) * 1.5)
        raw_w = (c.get("width") or "").strip()
        if raw_w and "%" not in raw_w:
            try:
                w_attr = int(re.sub(r"\D", "", raw_w) or "0")
                if w_attr and w_attr < 240:
                    continue
                if w_attr >= 600:
                    score += 12.0
            except ValueError:
                pass
        scored.append((score, full_url, _clean_caption(cap), source_tag))

    if parser.og_image:
        og_full = urljoin(page_url, parser.og_image)
        if og_full.startswith(("http://", "https://")) and og_full not in seen_urls and not _JUNK_IMG_RE.search(og_full):
            scored.append((-10.0, og_full, "", "og_image"))

    scored.sort(key=lambda x: x[0], reverse=True)
    vault = vault_path.expanduser().resolve()
    dest = vault / "wiki" / "assets" / f"{slugify(target_slug, max_len=64)}-fig1.png"

    for _score, img_url, cap, stag in scored[:5]:
        saved = _download_and_save_web_image(img_url, page_url, dest, timeout=timeout)
        if saved is not None:
            w, h = saved
            return ExtractedFigure(
                rel_path=f"wiki/assets/{dest.name}",
                caption=cap,
                source=stag,
                width=w,
                height=h,
            )
    return None


def extract_hero_figure_from_markdown(
    markdown_text: str,
    base_url: str,
    vault_path: Path,
    target_slug: str,
    *,
    timeout: float = 15.0,
) -> ExtractedFigure | None:
    """Extract the best diagram image referenced in a GitHub README or Markdown document."""
    matches = re.findall(r"!\[([^\]]*)\]\(([^)\s]+)", markdown_text or "")
    matches += [(m[1], m[0]) for m in re.findall(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*alt=["\']([^"\']*)["\']', markdown_text or "", re.I)]
    matches += [("", m) for m in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', markdown_text or "", re.I)]

    scored: list[tuple[float, str, str]] = []
    seen: set[str] = set()
    for idx, (alt, raw_src) in enumerate(matches):
        full_url = urljoin(base_url, raw_src.strip())
        if not full_url.startswith(("http://", "https://")) or full_url in seen:
            continue
        seen.add(full_url)
        if full_url.lower().split("?")[0].endswith(".svg") or _JUNK_IMG_RE.search(f"{full_url} {alt}"):
            continue
        score = 15.0 - idx * 1.5 + (30.0 if _GOOD_CAPTION_RE.search(f"{full_url} {alt}") else 0.0)
        scored.append((score, full_url, _clean_caption(alt)))

    scored.sort(key=lambda x: x[0], reverse=True)
    vault = vault_path.expanduser().resolve()
    dest = vault / "wiki" / "assets" / f"{slugify(target_slug, max_len=64)}-fig1.png"
    for _score, img_url, cap in scored[:4]:
        saved = _download_and_save_web_image(img_url, base_url, dest, timeout=timeout)
        if saved is not None:
            w, h = saved
            return ExtractedFigure(
                rel_path=f"wiki/assets/{dest.name}",
                caption=cap,
                source="github_img",
                width=w,
                height=h,
            )
    return None


def extract_hero_figure_for_arxiv(
    arxiv_id: str,
    vault_path: Path,
    target_slug: str,
    *,
    timeout: float = 25.0,
) -> ExtractedFigure | None:
    """Extract 1 hero architecture figure for an arXiv paper (ar5iv HTML first, then PDF crop)."""
    clean_id = arxiv_id.strip()
    if not clean_id:
        return None
    ar5iv_url = f"https://ar5iv.labs.arxiv.org/html/{clean_id}"
    try:
        with _make_http_client(ar5iv_url, timeout=timeout) as client:
            r = client.get(ar5iv_url)
            if r.status_code == 200 and len(r.text) > 2000:
                fig = extract_hero_figure_from_html(
                    r.text,
                    ar5iv_url,
                    vault_path,
                    target_slug,
                    source_tag="ar5iv",
                    timeout=15.0,
                )
                if fig is not None:
                    return fig
    except Exception:
        pass

    pdf_url = f"https://arxiv.org/pdf/{clean_id}.pdf"
    try:
        with _make_http_client(pdf_url, timeout=timeout) as client:
            r_pdf = client.get(pdf_url)
            if r_pdf.status_code == 200 and r_pdf.content[:4] == b"%PDF":
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(r_pdf.content)
                    tmp_pdf = Path(tf.name)
                try:
                    return extract_hero_figure_from_pdf(tmp_pdf, vault_path, target_slug)
                finally:
                    tmp_pdf.unlink(missing_ok=True)
    except Exception:
        pass
    return None


def extract_hero_figure_for_url(
    url: str,
    vault_path: Path,
    target_slug: str,
    *,
    timeout: float = 20.0,
) -> ExtractedFigure | None:
    """Resolve an arXiv, GitHub, or web article URL and extract 1 representative figure."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return None

    m_arxiv = _ARXIV_ID_RE.search(u)
    if m_arxiv:
        return extract_hero_figure_for_arxiv(m_arxiv.group(1), vault_path, target_slug, timeout=timeout)

    m_gh = _GITHUB_REPO_RE.match(u)
    if m_gh:
        owner, repo = m_gh.group(1), m_gh.group(2)
        with _make_http_client(u, timeout=timeout) as client:
            for branch in ("main", "master"):
                for fname in ("README.md", "readme.md"):
                    raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{fname}"
                    try:
                        r = client.get(raw_url)
                        if r.status_code == 200 and r.text.strip():
                            fig = extract_hero_figure_from_markdown(
                                r.text,
                                f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/",
                                vault_path,
                                target_slug,
                                timeout=15.0,
                            )
                            if fig is not None:
                                return fig
                    except Exception:
                        continue
        return None

    try:
        with _make_http_client(u, timeout=timeout) as client:
            r = client.get(u)
            if r.status_code == 200 and "html" in (r.headers.get("content-type") or "").lower():
                return extract_hero_figure_from_html(r.text, str(r.url), vault_path, target_slug, timeout=15.0)
    except Exception:
        pass
    return None


def inject_hero_image_markdown(body: str, hero_image: str, hero_caption: str = "") -> str:
    """Insert a relative Obsidian-compatible Markdown image near the top of a page if absent."""
    fname = Path(hero_image).name
    if not fname or fname in body:
        return body
    cap = _clean_caption(hero_caption) or "Core Architecture Figure"
    md_img = f"![{cap}](../assets/{fname})"
    lines = body.splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        insert_at = 1
        while insert_at < len(lines) and not lines[insert_at].strip():
            insert_at += 1
        if insert_at < len(lines) and lines[insert_at].lstrip().startswith("> "):
            while insert_at < len(lines) and lines[insert_at].lstrip().startswith("> "):
                insert_at += 1
        new_lines = lines[:insert_at] + ["", md_img, ""] + lines[insert_at:]
        return "\n".join(new_lines).strip() + "\n"
    return f"{md_img}\n\n{body.lstrip()}"


def _find_zotero_pdf(zotero_storage: Path | None, zotero_key: str) -> Path | None:
    if not zotero_storage or not zotero_key:
        return None
    base = zotero_storage.expanduser()
    if not base.is_dir():
        return None
    direct = base / zotero_key
    if direct.is_dir():
        pdfs = sorted(direct.glob("*.pdf"))
        if pdfs:
            return pdfs[0]
    return None


def backfill_vault_figures(
    vault_path: Path,
    *,
    zotero_storage_dir: Path | None = None,
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    """Backfill 1 representative hero figure for existing paper/source pages in the vault."""
    vault = vault_path.expanduser().resolve()
    results: list[dict[str, Any]] = []

    for page in list_wiki_pages(vault):
        if page.frontmatter.type not in {"paper", "source"}:
            continue
        if page.frontmatter.hero_image and not overwrite:
            existing_file = vault / page.frontmatter.hero_image
            if existing_file.is_file():
                continue

        fig: ExtractedFigure | None = None
        raw_meta: dict[str, Any] = {}
        raw_text = ""
        for src_rel in page.frontmatter.sources:
            raw_path = vault / src_rel
            if raw_path.is_file():
                try:
                    raw_meta, raw_text = parse_markdown_frontmatter(raw_path.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    raw_meta = {}
                break

        # 1. Local Zotero PDF (fastest & highest fidelity for Zotero-imported papers)
        zkey = str(page.frontmatter.zotero_key or raw_meta.get("zotero_key") or "").strip()
        pdf_file = _find_zotero_pdf(zotero_storage_dir, zkey)
        if pdf_file is None and raw_meta.get("pdf_path"):
            cand_pdf = Path(str(raw_meta["pdf_path"]))
            if cand_pdf.is_file():
                pdf_file = cand_pdf
        if pdf_file is None and zotero_storage_dir and zotero_storage_dir.expanduser().is_dir():
            # Fuzzy fallback: match by title tokens inside Zotero storage PDFs
            title_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]{4,}", page.frontmatter.title)][:4]
            if title_words:
                for p_cand in zotero_storage_dir.expanduser().rglob("*.pdf"):
                    low = p_cand.name.lower()
                    if sum(1 for w in title_words if w in low) >= min(2, len(title_words)):
                        pdf_file = p_cand
                        break

        if pdf_file is not None:
            fig = extract_hero_figure_from_pdf(pdf_file, vault, page.slug)

        # 2. arXiv ID or primary URL fallback
        if fig is None:
            arxiv_id = str(raw_meta.get("arxiv_id") or "").strip()
            if not arxiv_id:
                m_aid = _ARXIV_ID_RE.search(f"{raw_meta.get('url', '')} {raw_meta.get('primary_url', '')} {raw_text[:2000]}")
                if m_aid:
                    arxiv_id = m_aid.group(1)
            if arxiv_id:
                fig = extract_hero_figure_for_arxiv(arxiv_id, vault, page.slug)

        if fig is None:
            for u_cand in (raw_meta.get("primary_url"), raw_meta.get("url"), raw_meta.get("original_url")):
                if u_cand and str(u_cand).startswith(("http://", "https://")):
                    fig = extract_hero_figure_for_url(str(u_cand), vault, page.slug)
                    if fig is not None:
                        break

        if fig is not None:
            new_fm = page.frontmatter.model_copy(
                update={"hero_image": fig.rel_path, "hero_caption": fig.caption}
            )
            new_body = inject_hero_image_markdown(page.body, fig.rel_path, fig.caption)
            (vault / page.rel_path).write_text(
                dump_markdown_frontmatter(new_fm.model_dump(mode="json"), new_body),
                encoding="utf-8",
            )
            results.append(
                {
                    "slug": page.slug,
                    "ok": True,
                    "hero_image": fig.rel_path,
                    "source": fig.source,
                    "size": f"{fig.width}x{fig.height}",
                    "caption": fig.caption,
                }
            )
        else:
            results.append({"slug": page.slug, "ok": False, "hero_image": "", "source": "", "size": "", "caption": ""})

    return results
