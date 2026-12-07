"""Web page and GitHub repository README fetcher/cleaner."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import httpx
import trafilatura

from llm_wiki.vault import dump_markdown_frontmatter, slugify

_GITHUB_REPO_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$")


@dataclass
class FetchedWebPage:
    url: str
    title: str
    markdown_body: str
    author: str = ""
    published: str = ""


def _try_fetch_github_readme(url: str, client: httpx.Client) -> FetchedWebPage | None:
    match = _GITHUB_REPO_RE.match(url.strip())
    if not match:
        return None
    owner, repo = match.group(1), match.group(2)
    for branch in ("main", "master"):
        for filename in ("README.md", "readme.md", "README.rst"):
            raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{filename}"
            resp = client.get(raw_url)
            if resp.status_code == 200 and resp.text.strip():
                return FetchedWebPage(
                    url=url,
                    title=f"{owner}/{repo}",
                    markdown_body=resp.text.strip(),
                    author=owner,
                )
    return None


def fetch_web_url(url: str, timeout: float = 20.0) -> FetchedWebPage:
    """Fetch a web page or GitHub repo README and return clean Markdown."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as client:
        gh = _try_fetch_github_readme(url, client)
        if gh is not None:
            return gh

        resp = client.get(url)
        resp.raise_for_status()
        html = resp.text

    meta = trafilatura.extract_metadata(html, default_url=url)
    extracted = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        include_formatting=True,
    )
    if not extracted or not extracted.strip():
        raise RuntimeError(f"Could not extract readable text from URL: {url}")

    parsed_url = urlparse(url)
    title = (meta.title if meta and meta.title else "") or f"{parsed_url.netloc}{parsed_url.path}"
    author = (meta.author if meta and meta.author else "") or ""
    published = (meta.date if meta and meta.date else "") or ""

    return FetchedWebPage(
        url=url,
        title=title.strip(),
        markdown_body=extracted.strip(),
        author=author.strip(),
        published=published.strip(),
    )


def save_web_to_raw(vault_path: Path, page: FetchedWebPage) -> Path:
    """Save a cleaned web page as an immutable Markdown file inside raw/web/."""
    slug = slugify(page.title)
    target = vault_path / "raw" / "web" / f"{date.today().isoformat()}-{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "source_type": "web",
        "title": page.title,
        "url": page.url,
        "author": page.author or None,
        "published": page.published or None,
        "captured": date.today().isoformat(),
    }
    body = f"# {page.title}\n\n- Source URL: {page.url}\n\n{page.markdown_body}\n"
    target.write_text(dump_markdown_frontmatter(meta, body), encoding="utf-8")
    return target
