"""Web page and GitHub repository README fetcher/cleaner."""

from __future__ import annotations

import os
import re
import urllib.request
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
    raw_html: str = ""
    is_github_readme: bool = False
    readme_base_url: str = ""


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
                    is_github_readme=True,
                    readme_base_url=f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/",
                )
    return None


_DIRECT_DOMAINS = (
    "mp.weixin.qq.com",
    "weixin.qq.com",
    "zhihu.com",
    "juejin.cn",
    "csdn.net",
    "cnblogs.com",
)


def _should_bypass_proxy(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _DIRECT_DOMAINS)


def fetch_web_url(url: str, timeout: float = 20.0) -> FetchedWebPage:
    """Fetch a web page or GitHub repo README and return clean Markdown."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    client_kwargs: dict[str, object] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": headers,
    }
    if _should_bypass_proxy(url):
        client_kwargs["trust_env"] = False
    elif not any(
        os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    ):
        sys_proxies = urllib.request.getproxies()
        detected_proxy = sys_proxies.get("https") or sys_proxies.get("http")
        if detected_proxy:
            client_kwargs["proxy"] = detected_proxy

    with httpx.Client(**client_kwargs) as client:  # type: ignore[arg-type]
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
        raw_html=html,
    )


def save_web_to_raw(vault_path: Path, page: FetchedWebPage) -> Path:
    """Save a cleaned web page as an immutable Markdown file inside raw/web/ (plus 1 hero figure if found)."""
    from llm_wiki.media import extract_hero_figure_from_html, extract_hero_figure_from_markdown

    slug = slugify(page.title)
    target = vault_path / "raw" / "web" / f"{date.today().isoformat()}-{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)

    hero_image: str | None = None
    hero_caption = ""
    try:
        fig = None
        if page.is_github_readme and page.readme_base_url:
            fig = extract_hero_figure_from_markdown(page.markdown_body, page.readme_base_url, vault_path, slug)
        elif page.raw_html:
            fig = extract_hero_figure_from_html(page.raw_html, page.url, vault_path, slug)
        if fig is not None:
            hero_image = fig.rel_path
            hero_caption = fig.caption
    except Exception:
        pass

    meta = {
        "source_type": "web",
        "title": page.title,
        "url": page.url,
        "author": page.author or None,
        "published": page.published or None,
        "hero_image": hero_image,
        "hero_caption": hero_caption or None,
        "captured": date.today().isoformat(),
    }
    body = f"# {page.title}\n\n- Source URL: {page.url}\n\n{page.markdown_body}\n"
    target.write_text(dump_markdown_frontmatter(meta, body), encoding="utf-8")
    return target
