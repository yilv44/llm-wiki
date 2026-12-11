"""Editorial Research Studio static site builder (Knowledge Wiki + Graph + Trace Observatory)."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki.config import load_config
from llm_wiki.radar import RadarStore
from llm_wiki.store import WikiStore
from llm_wiki.tracing import TraceStore
from llm_wiki.vault import list_raw_files, list_wiki_pages

_STUDIO_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>__SITE_TITLE__</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,500;0,6..72,600;1,6..72,400&family=Noto+Serif+SC:wght@500;600&display=swap" rel="stylesheet" />
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" />
<style>
  :root, [data-theme="light"] {
    --bg: #FAF8F4;
    --bg-subtle: #F3EFE8;
    --bg-hover: #ECE7DD;
    --surface: #FFFFFF;
    --surface-raised: #FFFFFF;
    --border: #E5DFD3;
    --border-subtle: #EFEAE0;
    --ink: #1C1917;
    --ink-secondary: #44403C;
    --ink-muted: #78716C;
    --ink-faint: #A8A29E;
    --accent: #B85A3A;
    --accent-hover: #9E492C;
    --accent-soft: rgba(184, 90, 58, 0.10);
    --sage: #2D6A54;
    --sage-soft: rgba(45, 106, 84, 0.10);
    --ochre: #9A6700;
    --ochre-soft: rgba(154, 103, 0, 0.10);
    --plum: #6E5678;
    --plum-soft: rgba(110, 86, 120, 0.11);
    --rust: #B42318;
    --rust-soft: rgba(180, 35, 24, 0.10);
    --code-bg: #F4F1EA;
    --shadow-sm: 0 1px 2px rgba(28, 25, 23, 0.04);
    --shadow-md: 0 8px 28px rgba(28, 25, 23, 0.08), 0 2px 6px rgba(28, 25, 23, 0.04);
    --shadow-lg: 0 20px 48px rgba(28, 25, 23, 0.14), 0 4px 12px rgba(28, 25, 23, 0.06);
    --masthead-bg: rgba(250, 248, 244, 0.86);
  }

  [data-theme="dark"] {
    --bg: #141312;
    --bg-subtle: #1A1917;
    --bg-hover: #24221F;
    --surface: #1E1C1A;
    --surface-raised: #252320;
    --border: #2E2B27;
    --border-subtle: #25221F;
    --ink: #ECE8E1;
    --ink-secondary: #C5BFB5;
    --ink-muted: #8E877D;
    --ink-faint: #635D55;
    --accent: #D97757;
    --accent-hover: #E58C6F;
    --accent-soft: rgba(217, 119, 87, 0.14);
    --sage: #56A88A;
    --sage-soft: rgba(86, 168, 138, 0.14);
    --ochre: #DDA03A;
    --ochre-soft: rgba(221, 160, 58, 0.14);
    --plum: #B097BE;
    --plum-soft: rgba(176, 151, 190, 0.15);
    --rust: #E05A4E;
    --rust-soft: rgba(224, 90, 78, 0.15);
    --code-bg: #191816;
    --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.25);
    --shadow-md: 0 10px 30px rgba(0, 0, 0, 0.42);
    --shadow-lg: 0 24px 56px rgba(0, 0, 0, 0.58);
    --masthead-bg: rgba(20, 19, 18, 0.86);
  }

  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; height: 100%; }
  body {
    background: var(--bg);
    color: var(--ink);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", sans-serif;
    font-size: 14.5px;
    line-height: 1.65;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }

  .serif {
    font-family: "Newsreader", "Noto Serif SC", "Source Serif 4", "Songti SC", Georgia, serif;
  }
  .mono {
    font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-variant-numeric: tabular-nums;
  }

  /* Masthead */
  .masthead {
    position: sticky;
    top: 0;
    z-index: 40;
    height: 52px;
    padding: 0 20px;
    background: var(--masthead-bg);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    cursor: pointer;
    user-select: none;
  }
  .brand-mark {
    width: 24px;
    height: 24px;
    border-radius: 6px;
    background: var(--accent);
    color: #FAF8F4;
    display: grid;
    place-items: center;
    font-family: "Newsreader", Georgia, serif;
    font-weight: 600;
    font-size: 14px;
    letter-spacing: -0.03em;
  }
  .brand-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-weight: 600;
    font-size: 16.5px;
    letter-spacing: -0.01em;
    color: var(--ink);
  }
  .brand-meta {
    font-size: 11.5px;
    color: var(--ink-muted);
    padding-left: 8px;
    border-left: 1px solid var(--border);
  }

  .nav-tabs {
    display: inline-flex;
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 3px;
    gap: 2px;
  }
  .nav-tab {
    border: none;
    background: transparent;
    color: var(--ink-muted);
    font-size: 12.5px;
    font-weight: 500;
    padding: 4px 13px;
    border-radius: 6px;
    cursor: pointer;
    transition: all 0.14s ease;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .nav-tab:hover { color: var(--ink); }
  .nav-tab.active {
    background: var(--surface);
    color: var(--ink);
    box-shadow: var(--shadow-sm);
  }
  .nav-count {
    font-size: 10.5px;
    color: var(--ink-muted);
    font-family: "JetBrains Mono", monospace;
  }

  .masthead-actions {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .search-trigger {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    color: var(--ink-muted);
    padding: 5px 10px 5px 12px;
    border-radius: 8px;
    font-size: 12.5px;
    cursor: pointer;
    transition: border-color 0.14s, color 0.14s;
  }
  .search-trigger:hover { border-color: var(--ink-faint); color: var(--ink); }
  .kbd {
    font-family: "JetBrains Mono", monospace;
    font-size: 10.5px;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--ink-muted);
  }
  .icon-btn {
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    color: var(--ink-secondary);
    width: 32px;
    height: 32px;
    border-radius: 8px;
    cursor: pointer;
    display: grid;
    place-items: center;
    font-size: 14px;
    transition: all 0.14s;
  }
  .icon-btn:hover { border-color: var(--ink-faint); color: var(--ink); }

  /* Views */
  .view-section { display: none; }
  .view-section.active { display: block; }

  /* 3-Column Knowledge Layout */
  .wiki-layout {
    display: grid;
    grid-template-columns: 276px minmax(0, 1fr) 276px;
    min-height: calc(100vh - 52px);
  }
  @media (max-width: 1240px) {
    .wiki-layout { grid-template-columns: 256px minmax(0, 1fr); }
    .right-rail { display: none; }
  }
  @media (max-width: 860px) {
    .wiki-layout { grid-template-columns: 1fr; }
    .left-rail { display: none; }
  }

  /* Left Navigation Rail */
  .left-rail {
    background: var(--bg-subtle);
    border-right: 1px solid var(--border);
    padding: 16px 12px 32px;
    position: sticky;
    top: 52px;
    height: calc(100vh - 52px);
    overflow-y: auto;
  }
  .rail-filter {
    width: 100%;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--ink);
    padding: 6px 10px;
    border-radius: 7px;
    font-size: 12.5px;
    margin-bottom: 14px;
    outline: none;
  }
  .rail-filter:focus { border-color: var(--accent); }
  .tree-group { margin-bottom: 14px; }
  .tree-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 4px 8px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
    cursor: pointer;
    user-select: none;
  }
  .tree-header:hover { color: var(--ink); }
  .tree-subhead {
    padding: 6px 8px 3px 12px;
    font-size: 11px;
    font-weight: 600;
    color: var(--ink-muted);
    display: flex;
    justify-content: space-between;
    cursor: pointer;
  }
  .tree-items { margin-top: 2px; }
  .tree-group.collapsed .tree-items { display: none; }
  .tree-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 5px 8px 5px 12px;
    border-radius: 6px;
    font-size: 13px;
    color: var(--ink-secondary);
    cursor: pointer;
    text-decoration: none;
    line-height: 1.38;
    margin-bottom: 1px;
  }
  .tree-item:hover { background: var(--bg-hover); color: var(--ink); }
  .tree-item.active {
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 500;
  }
  .tree-item-title {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tree-item.superseded .tree-item-title {
    text-decoration: line-through;
    opacity: 0.72;
  }
  .mini-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    flex-shrink: 0;
  }

  /* Center Editorial Reading Sheet */
  .center-sheet {
    padding: 40px 48px 96px;
    min-width: 0;
  }
  @media (max-width: 720px) { .center-sheet { padding: 24px 18px 72px; } }
  .article-wrap {
    max-width: 74ch;
    margin: 0 auto;
  }
  .eyebrow {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    margin-bottom: 12px;
    font-size: 12px;
    color: var(--ink-muted);
  }
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border-radius: 99px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.03em;
    text-transform: uppercase;
  }
  .badge-paper { background: var(--accent-soft); color: var(--accent); }
  .badge-concept { background: var(--sage-soft); color: var(--sage); }
  .badge-synthesis { background: var(--ochre-soft); color: var(--ochre); }
  .badge-project { background: var(--bg-subtle); color: var(--ink-secondary); border: 1px solid var(--border); }
  .badge-active { background: var(--sage-soft); color: var(--sage); }
  .badge-superseded { background: var(--plum-soft); color: var(--plum); }
  .badge-draft { background: var(--bg-subtle); color: var(--ink-muted); }

  .article-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 32px;
    font-weight: 600;
    line-height: 1.24;
    letter-spacing: -0.02em;
    margin: 0 0 14px;
    color: var(--ink);
  }
  .article-dek {
    font-size: 16px;
    line-height: 1.62;
    color: var(--ink-muted);
    margin: 0 0 18px;
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
  }
  .meta-ribbon {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 14px;
    padding: 12px 0;
    border-top: 1px solid var(--border-subtle);
    border-bottom: 1px solid var(--border);
    margin-bottom: 28px;
    font-size: 12px;
    color: var(--ink-muted);
  }
  .tag-chip {
    background: var(--bg-subtle);
    border: 1px solid var(--border-subtle);
    padding: 1px 8px;
    border-radius: 5px;
    color: var(--ink-secondary);
    font-size: 11.5px;
  }

  .superseded-banner {
    background: var(--plum-soft);
    border: 1px solid rgba(110, 86, 120, 0.28);
    border-left: 3px solid var(--plum);
    padding: 12px 16px;
    border-radius: 8px;
    margin-bottom: 24px;
    font-size: 13.5px;
    color: var(--ink);
  }

  /* Rich Editorial Prose */
  .prose {
    font-size: 15.5px;
    line-height: 1.78;
    color: var(--ink);
  }
  .prose h1 {
    display: none; /* Avoid duplicating page title when body repeats # Title */
  }
  .prose h2 {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 22px;
    font-weight: 600;
    letter-spacing: -0.015em;
    margin: 36px 0 14px;
    padding-top: 18px;
    border-top: 1px solid var(--border-subtle);
    color: var(--ink);
  }
  .prose h2:first-child { border-top: none; padding-top: 0; margin-top: 8px; }
  .prose h3 {
    font-size: 16.5px;
    font-weight: 600;
    margin: 24px 0 10px;
    color: var(--ink);
  }
  .prose h4 { font-size: 14.5px; font-weight: 600; margin: 18px 0 8px; }
  .prose p { margin: 0 0 16px; }
  .prose ul, .prose ol { margin: 0 0 16px; padding-left: 22px; }
  .prose li { margin-bottom: 6px; }
  .prose li > ul, .prose li > ol { margin-top: 6px; margin-bottom: 6px; }
  .prose strong { font-weight: 600; color: var(--ink); }
  .prose hr { border: none; border-top: 1px solid var(--border); margin: 28px 0; }
  .prose a {
    color: var(--accent);
    text-decoration: none;
    border-bottom: 1px solid rgba(184, 90, 58, 0.35);
    transition: border-color 0.14s, background 0.14s;
  }
  .prose a:hover { border-bottom-color: var(--accent); background: var(--accent-soft); }
  .prose a.wikilink {
    color: var(--accent);
    border-bottom: 1px dashed var(--accent);
    padding: 0 2px;
    border-radius: 3px;
    font-weight: 500;
  }
  .prose .wikilink.broken {
    color: var(--ink-muted);
    border-bottom: 1px dashed var(--ink-faint);
    padding: 0 2px;
    border-radius: 3px;
    cursor: help;
  }
  .prose code {
    font-family: "JetBrains Mono", monospace;
    font-size: 0.86em;
    background: var(--code-bg);
    border: 1px solid var(--border-subtle);
    padding: 1px 5px;
    border-radius: 4px;
  }
  .prose pre {
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 14px 16px;
    overflow-x: auto;
    margin: 0 0 18px;
    line-height: 1.55;
  }
  .prose pre code { background: none; border: none; padding: 0; font-size: 13px; }
  .prose blockquote {
    margin: 0 0 18px;
    padding: 10px 16px;
    border-left: 3px solid var(--accent);
    background: var(--bg-subtle);
    border-radius: 0 8px 8px 0;
    color: var(--ink-secondary);
  }
  .prose blockquote p:last-child { margin-bottom: 0; }
  .callout {
    margin: 0 0 18px;
    padding: 12px 16px;
    border-radius: 8px;
    border: 1px solid var(--border);
    border-left-width: 3px;
    background: var(--bg-subtle);
  }
  .callout-title { font-weight: 600; font-size: 13px; margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.03em; }
  .callout-warning { border-left-color: var(--plum); background: var(--plum-soft); }
  .callout-warning .callout-title { color: var(--plum); }
  .callout-note, .callout-info { border-left-color: var(--sage); background: var(--sage-soft); }
  .callout-note .callout-title, .callout-info .callout-title { color: var(--sage); }

  .prose table {
    width: 100%;
    border-collapse: collapse;
    margin: 0 0 22px;
    font-size: 13.5px;
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
  }
  .prose th, .prose td {
    padding: 9px 12px;
    border-bottom: 1px solid var(--border-subtle);
    text-align: left;
    vertical-align: top;
  }
  .prose th {
    background: var(--bg-subtle);
    font-weight: 600;
    font-size: 12px;
    color: var(--ink-secondary);
    border-bottom: 1px solid var(--border);
  }
  .prose tr:last-child td { border-bottom: none; }
  .prose tbody tr:hover { background: var(--bg-subtle); }
  .mermaid-box {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 18px;
    margin: 0 0 22px;
    overflow-x: auto;
    text-align: center;
  }

  /* Colophon Trace Plaque */
  .trace-colophon {
    margin-top: 44px;
    padding: 14px 18px;
    border-radius: 10px;
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    font-size: 12.5px;
    color: var(--ink-muted);
  }
  .colophon-btn {
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--accent);
    padding: 5px 11px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition: all 0.14s;
  }
  .colophon-btn:hover { border-color: var(--accent); background: var(--accent-soft); }

  /* Right Context Rail */
  .right-rail {
    border-left: 1px solid var(--border);
    padding: 20px 16px 40px;
    position: sticky;
    top: 52px;
    height: calc(100vh - 52px);
    overflow-y: auto;
    background: var(--bg);
  }
  .rail-card {
    margin-bottom: 22px;
  }
  .rail-title {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
    margin-bottom: 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .graph-box {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
    position: relative;
    height: 210px;
  }
  .graph-box canvas { width: 100%; height: 100%; display: block; cursor: grab; }
  .toc-list { list-style: none; padding: 0; margin: 0; font-size: 12.5px; }
  .toc-list li { margin-bottom: 5px; }
  .toc-list li.toc-h3 { padding-left: 12px; font-size: 12px; }
  .toc-list a { color: var(--ink-muted); text-decoration: none; display: block; line-height: 1.35; }
  .toc-list a:hover { color: var(--accent); }

  .backlink-card {
    padding: 8px 10px;
    border-radius: 7px;
    background: var(--surface);
    border: 1px solid var(--border-subtle);
    margin-bottom: 6px;
    cursor: pointer;
    transition: border-color 0.14s;
  }
  .backlink-card:hover { border-color: var(--accent); }
  .backlink-title { font-size: 12.5px; font-weight: 500; color: var(--ink); margin-bottom: 2px; }
  .backlink-sub { font-size: 11.5px; color: var(--ink-muted); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }

  /* Chronicle & Atlas Views */
  .container-wide { max-width: 1280px; margin: 0 auto; padding: 32px 28px 80px; }
  .section-hero { margin-bottom: 28px; padding-bottom: 18px; border-bottom: 1px solid var(--border); }
  .section-hero h1 {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 28px;
    margin: 0 0 6px;
    font-weight: 600;
  }
  .section-hero p { margin: 0; color: var(--ink-muted); font-size: 14.5px; }

  .chronicle-phase {
    position: relative;
    padding: 0 0 28px 28px;
    border-left: 2px solid var(--border);
    margin-left: 10px;
  }
  .chronicle-phase::before {
    content: "";
    position: absolute;
    left: -7px;
    top: 4px;
    width: 12px;
    height: 12px;
    border-radius: 50%;
    background: var(--surface);
    border: 2.5px solid var(--accent);
  }
  .phase-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 18px 20px;
    box-shadow: var(--shadow-sm);
  }
  .phase-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    margin-bottom: 8px;
  }
  .phase-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 19px;
    font-weight: 600;
    color: var(--ink);
    cursor: pointer;
  }
  .phase-title:hover { color: var(--accent); }
  .phase-children {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
    gap: 10px;
    margin-top: 14px;
  }
  .child-pill-card {
    padding: 10px 12px;
    border-radius: 8px;
    background: var(--bg-subtle);
    border: 1px solid var(--border-subtle);
    cursor: pointer;
    transition: border-color 0.14s, transform 0.14s;
  }
  .child-pill-card:hover { border-color: var(--accent); transform: translateY(-1px); }

  /* Full Atlas View */
  .atlas-wrap {
    height: calc(100vh - 52px);
    position: relative;
    background: var(--bg);
  }
  .atlas-wrap canvas { width: 100%; height: 100%; display: block; cursor: grab; }
  .atlas-legend {
    position: absolute;
    top: 16px;
    left: 20px;
    background: var(--masthead-bg);
    backdrop-filter: blur(10px);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 16px;
    font-size: 12px;
    box-shadow: var(--shadow-sm);
  }
  .legend-row { display: flex; align-items: center; gap: 8px; margin-top: 6px; color: var(--ink-secondary); }

  /* Traces Observatory View */
  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
    margin-bottom: 22px;
    box-shadow: var(--shadow-sm);
  }
  .kpi-cell {
    padding: 18px 20px;
    border-right: 1px solid var(--border-subtle);
  }
  .kpi-cell:last-child { border-right: none; }
  .kpi-label { font-size: 11.5px; color: var(--ink-muted); text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 6px; }
  .kpi-val {
    font-family: "Newsreader", Georgia, serif;
    font-size: 28px;
    font-weight: 600;
    color: var(--ink);
    line-height: 1.1;
    font-variant-numeric: tabular-nums;
  }
  .kpi-sub { font-size: 12px; color: var(--ink-muted); margin-top: 6px; }
  .cache-bar { height: 5px; background: var(--bg-subtle); border-radius: 99px; overflow: hidden; margin-top: 8px; }
  .cache-fill { height: 100%; background: var(--sage); border-radius: 99px; }

  .trace-toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    margin-bottom: 14px;
  }
  .filter-pills {
    display: inline-flex;
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 3px;
    gap: 2px;
  }
  .filter-pill {
    border: none;
    background: transparent;
    color: var(--ink-muted);
    padding: 4px 11px;
    border-radius: 6px;
    font-size: 12.5px;
    cursor: pointer;
  }
  .filter-pill.active { background: var(--surface); color: var(--ink); font-weight: 500; box-shadow: var(--shadow-sm); }
  .clean-input, .clean-select {
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--ink);
    padding: 6px 11px;
    border-radius: 8px;
    font-size: 12.5px;
    outline: none;
  }
  .clean-input:focus { border-color: var(--accent); }

  .trace-table-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
    box-shadow: var(--shadow-sm);
  }
  .trace-table { width: 100%; border-collapse: collapse; font-size: 13px; }
  .trace-table th {
    background: var(--bg-subtle);
    color: var(--ink-muted);
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    padding: 10px 14px;
    text-align: left;
    border-bottom: 1px solid var(--border);
  }
  .trace-table td {
    padding: 11px 14px;
    border-bottom: 1px solid var(--border-subtle);
    vertical-align: middle;
  }
  .trace-table tbody tr { cursor: pointer; transition: background 0.12s; }
  .trace-table tbody tr:hover { background: var(--bg-subtle); }
  .trace-table tbody tr.selected { background: var(--accent-soft); }
  .trace-child td:first-child { padding-left: 28px; position: relative; }
  .trace-child td:first-child::before {
    content: "↳";
    position: absolute;
    left: 13px;
    color: var(--ink-faint);
  }
  .status-dot {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    font-weight: 500;
  }
  .dot-ok { color: var(--sage); }
  .dot-retry { color: var(--ochre); }
  .dot-error { color: var(--rust); }
  .lat-track { width: 64px; height: 5px; background: var(--bg-subtle); border-radius: 3px; display: inline-block; vertical-align: middle; margin-right: 8px; overflow: hidden; }
  .lat-fill { height: 100%; background: var(--accent); border-radius: 3px; }

  /* Full-Height Slide-Over Inspector Drawer */
  .drawer-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(15, 14, 13, 0.32);
    z-index: 60;
    display: none;
  }
  .drawer-backdrop.open { display: block; }
  .drawer {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    width: min(980px, 92vw);
    background: var(--surface);
    border-left: 1px solid var(--border);
    box-shadow: var(--shadow-lg);
    z-index: 70;
    display: flex;
    flex-direction: column;
    transform: translateX(100%);
    transition: transform 0.22s cubic-bezier(0.16, 1, 0.3, 1);
  }
  .drawer.open { transform: translateX(0); }
  .drawer-head {
    padding: 16px 22px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-subtle);
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }
  .drawer-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 19px;
    font-weight: 600;
    margin: 0 0 6px;
  }
  .drawer-pills { display: flex; flex-wrap: wrap; gap: 6px; font-size: 11.5px; color: var(--ink-muted); }
  .drawer-pills span {
    background: var(--surface);
    border: 1px solid var(--border);
    padding: 2px 8px;
    border-radius: 5px;
  }
  .output-links {
    padding: 10px 22px;
    border-bottom: 1px solid var(--border-subtle);
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    font-size: 12px;
    background: var(--surface);
  }
  .out-chip {
    background: var(--sage-soft);
    color: var(--sage);
    padding: 2px 9px;
    border-radius: 6px;
    cursor: pointer;
    font-weight: 500;
    border: 1px solid transparent;
  }
  .out-chip:hover { border-color: var(--sage); }

  .drawer-body {
    flex: 1;
    display: grid;
    grid-template-columns: 1fr 1fr;
    min-height: 0;
  }
  @media (max-width: 820px) { .drawer-body { grid-template-columns: 1fr; } }
  .drawer-pane {
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-right: 1px solid var(--border);
  }
  .drawer-pane:last-child { border-right: none; }
  .pane-toolbar {
    padding: 8px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-subtle);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
  }
  .seg-btn {
    border: 1px solid transparent;
    background: transparent;
    color: var(--ink-muted);
    font-size: 12px;
    padding: 3px 9px;
    border-radius: 5px;
    cursor: pointer;
  }
  .seg-btn.active {
    background: var(--surface);
    color: var(--ink);
    border-color: var(--border);
    font-weight: 500;
  }
  .pane-scroll {
    flex: 1;
    overflow: auto;
    padding: 16px 18px;
    font-size: 13px;
    line-height: 1.62;
  }
  .raw-pre {
    margin: 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: "JetBrains Mono", monospace;
    font-size: 12.2px;
    line-height: 1.58;
    color: var(--ink);
  }
  .json-key { color: var(--accent); }
  .json-str { color: var(--sage); }
  .json-num { color: var(--ochre); }
  .json-bool { color: var(--plum); }

  /* Hover Wikilink Popover */
  .hover-popover {
    position: fixed;
    z-index: 80;
    width: 340px;
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
    box-shadow: var(--shadow-lg);
    pointer-events: none;
    display: none;
  }
  .hover-popover.show { display: block; }
  .pop-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 16px;
    font-weight: 600;
    margin: 6px 0 6px;
    color: var(--ink);
  }
  .pop-sum { font-size: 12.5px; color: var(--ink-secondary); line-height: 1.52; }

  /* Command Palette Modal (Ctrl+K) */
  .cmd-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(15, 14, 13, 0.42);
    backdrop-filter: blur(3px);
    z-index: 90;
    display: none;
    align-items: flex-start;
    justify-content: center;
    padding-top: 11vh;
  }
  .cmd-backdrop.open { display: flex; }
  .cmd-modal {
    width: min(640px, 92vw);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    box-shadow: var(--shadow-lg);
    overflow: hidden;
  }
  .cmd-input {
    width: 100%;
    border: none;
    border-bottom: 1px solid var(--border);
    background: transparent;
    color: var(--ink);
    padding: 15px 18px;
    font-size: 15px;
    outline: none;
  }
  .cmd-results { max-height: 400px; overflow-y: auto; padding: 6px; }
  .cmd-item {
    padding: 9px 12px;
    border-radius: 8px;
    cursor: pointer;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  .cmd-item:hover, .cmd-item.selected { background: var(--bg-subtle); }
  .cmd-item-title { font-size: 13.5px; font-weight: 500; color: var(--ink); }
  .cmd-item-sub { font-size: 12px; color: var(--ink-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 460px; }

  /* Radar & Inbox Review Workbench */
  .radar-top-row {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
    flex-wrap: wrap;
    margin-bottom: 18px;
  }
  .radar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .studio-btn {
    padding: 7px 13px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--ink);
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
    transition: all 0.14s;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .studio-btn:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); background: var(--bg-subtle); }
  .studio-btn.primary { background: var(--accent); border-color: var(--accent); color: #FAF8F4; }
  .studio-btn.primary:hover:not(:disabled) { filter: brightness(0.95); color: #FAF8F4; }
  .studio-btn:disabled { opacity: 0.48; cursor: not-allowed; }
  .mode-pill {
    font-size: 11px;
    padding: 4px 10px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--bg-subtle);
    color: var(--ink-muted);
  }
  .mode-pill.live { border-color: var(--sage); background: var(--sage-soft); color: var(--sage); font-weight: 500; }
  .radar-banner {
    display: none;
    margin-bottom: 16px;
    padding: 12px 16px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 13px;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .radar-banner.show { display: flex; }
  .radar-banner.running { border-color: var(--accent); background: var(--accent-soft); }
  .radar-banner.done { border-color: var(--sage); background: var(--sage-soft); }
  .radar-banner.error { border-color: var(--rust); background: var(--rust-soft); }
  .inbox-composer {
    display: none;
    margin-bottom: 18px;
    padding: 16px 18px;
    border-radius: 12px;
    border: 1px solid var(--border);
    background: var(--surface);
    box-shadow: var(--shadow-sm);
  }
  .inbox-composer.open { display: block; }
  .inbox-textarea {
    width: 100%;
    min-height: 92px;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--ink);
    font-family: inherit;
    font-size: 13px;
    line-height: 1.55;
    resize: vertical;
    outline: none;
  }
  .inbox-textarea:focus { border-color: var(--accent); }
  .radar-list { display: flex; flex-direction: column; gap: 12px; }
  .radar-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 18px;
    display: flex;
    gap: 14px;
    align-items: flex-start;
    transition: border-color 0.14s, box-shadow 0.14s;
  }
  .radar-card:hover { border-color: var(--ink-faint); box-shadow: var(--shadow-sm); }
  .radar-card.selected { border-color: var(--accent); background: var(--bg-subtle); }
  .radar-card.ingested { border-left: 3px solid var(--sage); }
  .radar-card.dismissed { opacity: 0.58; }
  .radar-check { margin-top: 4px; width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; flex-shrink: 0; }
  .radar-card-body { flex: 1; min-width: 0; }
  .radar-card-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
  .radar-score {
    font-family: "JetBrains Mono", monospace;
    font-size: 11.5px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 6px;
    background: var(--bg-subtle);
    color: var(--ink-secondary);
  }
  .radar-score.high { background: var(--accent-soft); color: var(--accent); }
  .radar-score.mid { background: var(--sage-soft); color: var(--sage); }
  .radar-cat {
    font-size: 11px;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--bg-subtle);
    color: var(--ink-secondary);
    border: 1px solid var(--border-subtle);
  }
  .radar-cat.sig-high { background: var(--ochre-soft); color: var(--ochre); border-color: transparent; font-weight: 500; }
  .radar-cat.origin-gdocs, .radar-cat.origin-inbox, .radar-cat.origin-chat {
    background: var(--plum-soft);
    color: var(--plum);
    border-color: transparent;
    font-weight: 500;
  }
  .radar-title {
    display: block;
    font-size: 15.5px;
    font-weight: 600;
    color: var(--ink);
    text-decoration: none;
    line-height: 1.4;
    margin-bottom: 6px;
  }
  .radar-title:hover { color: var(--accent); }
  .radar-summary { font-size: 13.5px; color: var(--ink-secondary); margin: 0 0 6px; line-height: 1.6; }
  .radar-why {
    font-size: 12.5px;
    color: var(--ink-muted);
    background: var(--bg);
    border-left: 2px solid var(--border);
    padding: 5px 10px;
    border-radius: 0 6px 6px 0;
    margin: 6px 0 8px;
  }
  .radar-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-top: 8px; }
  .radar-meta { font-size: 12px; color: var(--ink-muted); display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .radar-rel-pill {
    font-size: 11.5px;
    color: var(--accent);
    background: var(--accent-soft);
    padding: 2px 8px;
    border-radius: 999px;
    text-decoration: none;
    cursor: pointer;
  }
  .radar-rel-pill:hover { filter: brightness(0.95); }
  .radar-empty {
    padding: 48px 24px;
    text-align: center;
    background: var(--surface);
    border: 1px dashed var(--border);
    border-radius: 12px;
    color: var(--ink-muted);
  }
</style>
</head>
<body>

<header class="masthead">
  <div class="brand" id="brand-home">
    <div class="brand-mark">W</div>
    <span class="brand-title" id="brand-name">Research Wiki</span>
    <span class="brand-meta" id="brand-stats"></span>
  </div>

  <nav class="nav-tabs" id="main-tabs">
    <button class="nav-tab active" data-view="wiki">Knowledge <span class="nav-count" id="cnt-wiki"></span></button>
    <button class="nav-tab" data-view="radar" id="tab-radar">Radar <span class="nav-count" id="cnt-radar"></span></button>
    <button class="nav-tab" data-view="chronicle" id="tab-chronicle">Chronicle <span class="nav-count" id="cnt-chronicle"></span></button>
    <button class="nav-tab" data-view="atlas">Atlas</button>
    <button class="nav-tab" data-view="traces">Traces <span class="nav-count" id="cnt-traces"></span></button>
  </nav>

  <div class="masthead-actions">
    <button class="search-trigger" id="open-cmd">
      <span>搜索笔记、决策与概念…</span>
      <span class="kbd">Ctrl K</span>
    </button>
    <button class="icon-btn" id="theme-toggle" title="切换纸墨亮色 / 曜石暗色">☾</button>
  </div>
</header>

<!-- VIEW 1: 3-Column Editorial Knowledge Studio -->
<section class="view-section active" id="view-wiki">
  <div class="wiki-layout">
    <aside class="left-rail">
      <input type="search" class="rail-filter" id="rail-filter" placeholder="筛选目录…" />
      <div id="nav-tree"></div>
    </aside>

    <main class="center-sheet">
      <article class="article-wrap" id="article-wrap"></article>
    </main>

    <aside class="right-rail">
      <div class="rail-card">
        <div class="rail-title">
          <span>Local Graph</span>
          <a href="#" id="jump-atlas" style="color:var(--accent);text-decoration:none;font-size:11px;text-transform:none;">全屏星图 →</a>
        </div>
        <div class="graph-box"><canvas id="local-graph"></canvas></div>
      </div>

      <div class="rail-card" id="toc-card">
        <div class="rail-title"><span>On This Page</span></div>
        <ul class="toc-list" id="toc-list"></ul>
      </div>

      <div class="rail-card" id="backlinks-card">
        <div class="rail-title"><span>Referenced By</span><span id="backlinks-cnt"></span></div>
        <div id="backlinks-list"></div>
      </div>
    </aside>
  </div>
</section>

<!-- VIEW 2: Project Evolution Chronicle -->
<section class="view-section" id="view-chronicle">
  <div class="container-wide">
    <div class="section-hero">
      <h1 id="chronicle-title">Project Evolution Chronicle</h1>
      <p id="chronicle-sub">按时间轴完整复盘阶段里程碑、当前生效决策（Active）与已被推翻的历史方案（Superseded）。</p>
    </div>
    <div id="chronicle-body"></div>
  </div>
</section>

<!-- VIEW 3: Full Interactive Knowledge Atlas -->
<section class="view-section" id="view-atlas">
  <div class="atlas-wrap">
    <canvas id="atlas-canvas"></canvas>
    <div class="atlas-legend">
      <strong style="font-size:12.5px;">Knowledge Topology</strong>
      <div class="legend-row"><span class="mini-dot" style="background:#B85A3A"></span> Paper / Source</div>
      <div class="legend-row"><span class="mini-dot" style="background:#2D6A54"></span> Concept</div>
      <div class="legend-row"><span class="mini-dot" style="background:#44403C"></span> Project Active</div>
      <div class="legend-row"><span class="mini-dot" style="background:#9A6700"></span> Synthesis</div>
      <div class="legend-row"><span class="mini-dot" style="background:#8E7599"></span> Superseded Decision</div>
      <div style="margin-top:8px;color:var(--ink-muted);font-size:11px;">滚轮缩放 · 拖拽平移 · 点击节点阅读</div>
    </div>
  </div>
</section>

<!-- VIEW 4: Editorial DeepSeek Trace Observatory -->
<section class="view-section" id="view-traces">
  <div class="container-wide">
    <div class="section-hero">
      <h1>LLM Trace Observatory</h1>
      <p>全链路记录每次编译、规划与检索路由的 Token 账本、DeepSeek KV-Cache 命中率与原始上下文。</p>
    </div>

    <div class="kpi-strip" id="trace-kpis"></div>

    <div class="trace-toolbar">
      <div class="filter-pills" id="trace-op-pills">
        <button class="filter-pill active" data-op="">All</button>
        <button class="filter-pill" data-op="ingest">ingest</button>
        <button class="filter-pill" data-op="query">query</button>
        <button class="filter-pill" data-op="project-plan">project-plan</button>
        <button class="filter-pill" data-op="project-compile">project-compile</button>
        <button class="filter-pill" data-op="radar">radar</button>
        <button class="filter-pill" data-op="inbox">inbox</button>
        <button class="filter-pill" data-op="lint">lint</button>
      </div>
      <select class="clean-select" id="trace-status-sel">
        <option value="">Status: All</option>
        <option value="ok">ok</option>
        <option value="retry">retry</option>
        <option value="error">error</option>
      </select>
      <input type="search" class="clean-input" id="trace-search" placeholder="筛选 target / model / span_id / 产出页面…" style="flex:1;min-width:240px;" />
    </div>

    <div class="trace-table-card">
      <table class="trace-table">
        <thead>
          <tr>
            <th>Timestamp</th>
            <th>Operation</th>
            <th>Target</th>
            <th>Model</th>
            <th>Status</th>
            <th>Latency</th>
            <th>Tokens · Cache</th>
            <th>Cost</th>
          </tr>
        </thead>
        <tbody id="trace-tbody"></tbody>
      </table>
    </div>
  </div>
</section>

<!-- VIEW 5: Daily Radar & Inbox Review Workbench -->
<section class="view-section" id="view-radar">
  <div class="container-wide">
    <div class="radar-top-row">
      <div class="section-hero" style="margin-bottom:0;">
        <h1>Daily Radar &amp; Inbox</h1>
        <p>工业界 AI Infra · Agentic RL · 技术工程与 AI 动态每日候选池，以及 Google 文档 / 随手投喂的一手溯源审核台。</p>
      </div>
      <div class="radar-actions">
        <span class="mode-pill" id="radar-mode-pill">静态只读（运行 wiki site serve 开启网页编译）</span>
        <button class="studio-btn" id="btn-radar-fetch" disabled>↻ 抓取今日雷达</button>
        <button class="studio-btn" id="btn-pull-wechat" disabled>↓ 同步微信</button>
        <button class="studio-btn" id="btn-pull-gdoc" disabled>↓ 同步 Google 文档</button>
        <button class="studio-btn" id="btn-toggle-inbox" disabled>＋ 投喂链接 / 文章</button>
        <button class="studio-btn primary" id="btn-radar-promote" disabled>编译选中项 (0)</button>
        <button class="studio-btn" id="btn-radar-dismiss" disabled>忽略选中</button>
      </div>
    </div>

    <div class="radar-banner" id="radar-job-banner">
      <div id="radar-job-text"></div>
      <div id="radar-job-links" style="display:flex;gap:8px;flex-wrap:wrap;"></div>
    </div>

    <div class="inbox-composer" id="inbox-composer">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:10px;">
        <strong style="font-size:13.5px;">随手投喂（支持任意链接、公众号正文摘录或截图识别文本，自动溯源一手论文 / GitHub）</strong>
        <button class="studio-btn" id="btn-close-inbox" style="padding:3px 9px;">收起</button>
      </div>
      <input type="text" class="clean-input" id="inbox-title-input" placeholder="可选标题提示（留空自动识别）…" style="width:100%;margin-bottom:8px;" />
      <textarea class="inbox-textarea" id="inbox-text-input" placeholder="粘贴文章链接、公众号片段、论文标题/arXiv 号或随手笔记…"></textarea>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;gap:12px;flex-wrap:wrap;">
        <label style="font-size:12.5px;color:var(--ink-secondary);display:flex;align-items:center;gap:6px;cursor:pointer;">
          <input type="checkbox" id="inbox-compile-now" /> 溯源后直接编译入正式 Wiki（不勾则先加入候选池）
        </label>
        <button class="studio-btn primary" id="btn-inbox-submit">提交溯源</button>
      </div>
    </div>

    <div class="trace-toolbar">
      <div class="filter-pills" id="radar-cat-pills">
        <button class="filter-pill active" data-cat="all">All</button>
        <button class="filter-pill" data-cat="ai_infra">AI Infra</button>
        <button class="filter-pill" data-cat="agentic_rl">Agentic RL</button>
        <button class="filter-pill" data-cat="tech_blog">Tech Blog</button>
        <button class="filter-pill" data-cat="industry_news">Industry News</button>
        <button class="filter-pill" data-cat="paper">Paper</button>
        <button class="filter-pill" data-cat="inbox">Inbox / GDocs</button>
      </div>
      <select class="clean-select" id="radar-date-sel">
        <option value="all">Date: All Recent</option>
      </select>
      <select class="clean-select" id="radar-status-sel">
        <option value="pending">Status: Pending</option>
        <option value="all">Status: All</option>
        <option value="ingested">Status: Ingested</option>
        <option value="dismissed">Status: Dismissed</option>
        <option value="error">Status: Error</option>
      </select>
      <input type="search" class="clean-input" id="radar-search" placeholder="搜索标题、摘要、标签或来源…" style="flex:1;min-width:200px;" />
      <button class="studio-btn" id="btn-radar-sel-all" style="padding:5px 10px;">全选当前</button>
    </div>

    <div class="radar-list" id="radar-list"></div>
  </div>
</section>

<!-- Slide-Over Trace Inspector Drawer -->
<div class="drawer-backdrop" id="drawer-backdrop"></div>
<aside class="drawer" id="trace-drawer">
  <div class="drawer-head">
    <div>
      <h2 class="drawer-title" id="dr-title">Span Inspector</h2>
      <div class="drawer-pills" id="dr-pills"></div>
    </div>
    <button class="icon-btn" id="dr-close" title="关闭 (Esc)">✕</button>
  </div>
  <div class="output-links" id="dr-outputs"></div>
  <div class="drawer-body">
    <div class="drawer-pane">
      <div class="pane-toolbar">
        <div>
          <button class="seg-btn active" data-left="user">User Prompt</button>
          <button class="seg-btn" data-left="system">System Prompt</button>
        </div>
        <div>
          <button class="seg-btn" id="toggle-left-render">Rendered</button>
          <button class="seg-btn" id="copy-left">Copy</button>
        </div>
      </div>
      <div class="pane-scroll" id="dr-left"></div>
    </div>
    <div class="drawer-pane">
      <div class="pane-toolbar">
        <div>
          <button class="seg-btn active" data-right="response">Response</button>
          <button class="seg-btn" data-right="reasoning">Reasoning</button>
          <button class="seg-btn" data-right="error">Error</button>
        </div>
        <div>
          <button class="seg-btn active" id="toggle-right-pretty">Formatted</button>
          <button class="seg-btn" id="copy-right">Copy</button>
        </div>
      </div>
      <div class="pane-scroll" id="dr-right"></div>
    </div>
  </div>
</aside>

<!-- Hover Wikilink Popover -->
<div class="hover-popover" id="hover-popover"></div>

<!-- Ctrl+K Command Palette -->
<div class="cmd-backdrop" id="cmd-backdrop">
  <div class="cmd-modal">
    <input type="text" class="cmd-input" id="cmd-input" placeholder="输入关键词搜索标题、摘要、标签或正文… (↑↓ 选择，Enter 跳转)" />
    <div class="cmd-results" id="cmd-results"></div>
  </div>
</div>

<script src="wiki-data.js"></script>
<script src="https://cdn.jsdelivr.net/npm/marked@14.1.3/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11.4.0/dist/mermaid.min.js"></script>
<script>
(() => {
  const DATA = window.__WIKI_STUDIO_DATA__ || { pages: [], graph: { nodes: [], edges: [] }, spans: [], radar: [] };
  const PAGES = DATA.pages || [];
  const SPANS = DATA.spans || [];
  let RADAR_ITEMS = DATA.radar || [];
  const PAGE_MAP = new Map(PAGES.map(p => [p.slug.toLowerCase(), p]));
  // Also index by title
  PAGES.forEach(p => {
    const t = (p.title || "").trim().toLowerCase();
    if (t && !PAGE_MAP.has(t)) PAGE_MAP.set(t, p);
  });

  // Theme setup
  const savedTheme = localStorage.getItem("llm_wiki_theme") || "light";
  document.documentElement.setAttribute("data-theme", savedTheme);
  const updateThemeBtn = () => {
    const cur = document.documentElement.getAttribute("data-theme");
    document.getElementById("theme-toggle").textContent = cur === "dark" ? "☀" : "☾";
  };
  updateThemeBtn();

  // Masthead stats
  document.getElementById("brand-name").textContent = DATA.vault_name || "Research Wiki";
  document.getElementById("brand-stats").textContent = `${PAGES.length} pages · ${DATA.raw_count || 0} raw sources`;
  document.getElementById("cnt-wiki").textContent = PAGES.length;
  document.getElementById("cnt-traces").textContent = SPANS.length;
  const updateRadarBadge = () => {
    const pendingCnt = RADAR_ITEMS.filter(x => x.status === "pending").length;
    document.getElementById("cnt-radar").textContent = pendingCnt || RADAR_ITEMS.length;
  };
  updateRadarBadge();

  const projectPages = PAGES.filter(p => p.type === "project");
  if (projectPages.length === 0) {
    document.getElementById("tab-chronicle").style.display = "none";
  } else {
    const phaseCnt = projectPages.filter(p => p.project_role === "phase").length;
    document.getElementById("cnt-chronicle").textContent = phaseCnt || projectPages.length;
  }

  let currentView = "wiki";
  let currentSlug = "";
  let railFilterText = "";

  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const fmtNum = n => Number(n || 0).toLocaleString();
  const fmtPct = r => (Number(r || 0) * 100).toFixed(1) + "%";
  const fmtCost = c => "¥" + Number(c || 0).toFixed(4);

  function resolveSlug(target) {
    if (!target) return null;
    const clean = target.replace(/\\$/g, "").split("#")[0].split("/").pop().replace(/\.md$/i, "").trim().toLowerCase();
    return PAGE_MAP.get(clean) || null;
  }

  // Transform Obsidian wikilinks + protect math/code before Markdown parsing
  function renderMarkdownHtml(md) {
    const fences = [];
    const icodes = [];
    const maths = [];

    // 1. Protect fenced code blocks
    let text = (md || "").replace(/```[\s\S]*?```/g, m => {
      fences.push(m);
      return `\x00FENCE_${fences.length - 1}\x00`;
    });

    // 2. Protect inline code spans
    text = text.replace(/`[^`\n]+`/g, m => {
      icodes.push(m);
      return `\x00ICODE_${icodes.length - 1}\x00`;
    });

    // 3. Protect display math $$...$$ and inline math $...$ from Markdown underscore/backslash mangling
    text = text.replace(/\$\$([\s\S]+?)\$\$/g, (raw, tex) => {
      maths.push({ raw, tex: tex.trim(), display: true });
      return `%%WIKIMATH${maths.length - 1}%%`;
    });
    text = text.replace(/\$(?!\s)([^\$\n]+?)(?<!\s)\$/g, (raw, tex) => {
      if (/^\d+(?:[.,]\d+)?$/.test(tex)) return raw;
      maths.push({ raw, tex, display: false });
      return `%%WIKIMATH${maths.length - 1}%%`;
    });

    // 4. Replace [[target|alias]] or [[target\|alias]] or [[target]]
    text = text.replace(/\[\[([^\[\]]+)\]\]/g, (_, inner) => {
      const normalized = inner.replace(/\\\|/g, "|");
      const parts = normalized.split("|");
      const rawTarget = parts[0].trim();
      const label = (parts[1] || rawTarget.split("/").pop()).trim();
      const found = resolveSlug(rawTarget);
      if (found) {
        return `<a href="#/page/${encodeURIComponent(found.slug)}" class="wikilink" data-slug="${esc(found.slug)}">${esc(label)}</a>`;
      }
      return `<span class="wikilink broken" title="未找到页面: ${esc(rawTarget)}">${esc(label)}</span>`;
    });

    // 5. Restore inline code & fenced code blocks for Marked
    text = text.replace(/\x00ICODE_(\d+)\x00/g, (_, idx) => icodes[Number(idx)]);
    text = text.replace(/\x00FENCE_(\d+)\x00/g, (_, idx) => fences[Number(idx)]);

    let html = "";
    if (window.marked) {
      window.marked.setOptions({ gfm: true, breaks: false });
      html = window.marked.parse(text);
    } else {
      html = "<div class='raw-pre'>" + esc(text) + "</div>";
    }

    // 6. Render protected math expressions via KaTeX (or graceful escaped text offline)
    html = html.replace(/%%WIKIMATH(\d+)%%/g, (_, idx) => {
      const m = maths[Number(idx)];
      if (!m) return "";
      if (window.katex) {
        try {
          return window.katex.renderToString(m.tex, { displayMode: m.display, throwOnError: false });
        } catch (_) {}
      }
      return `<code class="mono">${esc(m.raw)}</code>`;
    });

    // 7. Upgrade Obsidian blockquotes starting with [!WARNING] / [!NOTE] into styled Callouts
    html = html.replace(
      /<blockquote>\s*<p>\[!(WARNING|NOTE|TIP|IMPORTANT|CAUTION)\][ \t]*([^\n]*?)(?:\n([\s\S]*?))?<\/p>([\s\S]*?)<\/blockquote>/gi,
      (_, kind, titleLine, firstBody, moreBlocks) => {
        const k = (kind.toLowerCase() === "warning" || kind.toLowerCase() === "caution") ? "warning" : "note";
        const heading = (titleLine || "").trim() || kind;
        const bodyHtml = (firstBody ? `<p>${firstBody.trim()}</p>` : "") + (moreBlocks || "");
        return `<div class="callout callout-${k}"><div class="callout-title">${heading}</div>${bodyHtml}</div>`;
      }
    );
    return html;
  }

  async function enhanceArticleDom(container) {
    // 1. Convert ```mermaid code blocks into rendered diagrams
    const mermaidBlocks = container.querySelectorAll("pre > code.language-mermaid");
    if (mermaidBlocks.length && window.mermaid) {
      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      window.mermaid.initialize({
        startOnLoad: false,
        theme: isDark ? "dark" : "neutral",
        fontFamily: "Inter, PingFang SC, sans-serif",
      });
      let idx = 0;
      for (const codeEl of mermaidBlocks) {
        const pre = codeEl.parentElement;
        const box = document.createElement("div");
        box.className = "mermaid-box";
        const graphDef = codeEl.textContent;
        try {
          const { svg } = await window.mermaid.render(`mmd_${Date.now()}_${idx++}`, graphDef);
          box.innerHTML = svg;
          pre.replaceWith(box);
        } catch (_) {}
      }
    }

    // 2. Render LaTeX math via KaTeX
    if (window.renderMathInElement) {
      try {
        window.renderMathInElement(container, {
          delimiters: [
            { left: "$$", right: "$$", display: true },
            { left: "$", right: "$", display: false },
            { left: "\\[", right: "\\]", display: true },
            { left: "\\(", right: "\\)", display: false },
          ],
          throwOnError: false,
        });
      } catch (_) {}
    }

    // 3. Bind internal wikilinks & hover popovers
    bindWikilinks(container);
  }

  // Hover Popover
  const popEl = document.getElementById("hover-popover");
  function bindWikilinks(root) {
    root.querySelectorAll("a.wikilink[data-slug]").forEach(a => {
      a.addEventListener("click", e => {
        e.preventDefault();
        popEl.classList.remove("show");
        navigateToPage(a.dataset.slug);
      });
      a.addEventListener("mouseenter", e => {
        const p = resolveSlug(a.dataset.slug);
        if (!p) return;
        const st = p.status === "superseded" ? `<span class="badge badge-superseded">superseded</span>` : "";
        popEl.innerHTML = `
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="badge badge-${esc(p.type)}">${esc(p.project_role || p.type)}</span>${st}
          </div>
          <div class="pop-title">${esc(p.title)}</div>
          <div class="pop-sum">${esc(p.summary || p.body.slice(0, 140) + "…")}</div>
        `;
        const rect = a.getBoundingClientRect();
        const left = Math.min(window.innerWidth - 360, Math.max(12, rect.left));
        const top = rect.bottom + 8 + 180 > window.innerHeight ? Math.max(12, rect.top - 150) : rect.bottom + 8;
        popEl.style.left = left + "px";
        popEl.style.top = top + "px";
        popEl.classList.add("show");
      });
      a.addEventListener("mouseleave", () => popEl.classList.remove("show"));
    });
  }

  // Build Left Sidebar Tree
  function renderNavTree() {
    const kw = railFilterText.trim().toLowerCase();
    const matchPage = p => !kw || p.title.toLowerCase().includes(kw) || p.slug.toLowerCase().includes(kw) || (p.tags || []).some(t => t.toLowerCase().includes(kw));

    const projects = new Map();
    const papers = [];
    const concepts = [];
    const syntheses = [];
    const sources = [];

    PAGES.filter(matchPage).forEach(p => {
      if (p.type === "project") {
        const pName = p.project || "project";
        if (!projects.has(pName)) projects.set(pName, []);
        projects.get(pName).push(p);
      } else if (p.type === "paper") papers.push(p);
      else if (p.type === "concept") concepts.push(p);
      else if (p.type === "synthesis") syntheses.push(p);
      else sources.push(p);
    });

    const itemHtml = p => {
      const isAct = p.slug === currentSlug ? "active" : "";
      const isSup = p.status === "superseded" ? "superseded" : "";
      let shortTitle = p.title || p.slug;
      if (p.type === "project" && p.project) {
        const projPattern = p.project
          .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
          .replace(/[-_\s]+/g, "[-_\\s]*");
        shortTitle = shortTitle.replace(new RegExp(`^${projPattern}\\s*[:：].*?—\\s*`, "i"), "");
      }
      return `<div class="tree-item ${isAct} ${isSup}" data-slug="${esc(p.slug)}" title="${esc(p.title)}">
        <span class="tree-item-title">${esc(shortTitle)}</span>
      </div>`;
    };

    let html = "";
    for (const [projName, list] of projects.entries()) {
      const entries = list.filter(p => p.project_role === "overview" || p.project_role === "timeline");
      const phases = list.filter(p => p.project_role === "phase").sort((a, b) => a.slug.localeCompare(b.slug));
      const decs = list.filter(p => p.project_role === "decision");
      const exps = list.filter(p => p.project_role === "experiment");
      const knownRoles = new Set(["overview", "timeline", "phase", "decision", "experiment"]);
      const others = list.filter(p => !knownRoles.has(p.project_role));

      html += `<div class="tree-group">
        <div class="tree-header"><span>Project · ${esc(projName)}</span><span>${list.length}</span></div>
        <div class="tree-items">
          ${entries.map(itemHtml).join("")}
          ${phases.length ? `<div class="tree-subhead"><span>Phases</span><span>${phases.length}</span></div>${phases.map(itemHtml).join("")}` : ""}
          ${decs.length ? `<div class="tree-subhead"><span>Decisions (ADR)</span><span>${decs.length}</span></div>${decs.map(itemHtml).join("")}` : ""}
          ${exps.length ? `<div class="tree-subhead"><span>Experiments</span><span>${exps.length}</span></div>${exps.map(itemHtml).join("")}` : ""}
          ${others.length ? `<div class="tree-subhead"><span>Notes</span><span>${others.length}</span></div>${others.map(itemHtml).join("")}` : ""}
        </div>
      </div>`;
    }

    const sections = [
      ["Papers", papers],
      ["Concepts", concepts],
      ["Synthesis", syntheses],
      ["Sources", sources],
    ];
    for (const [label, arr] of sections) {
      if (!arr.length) continue;
      html += `<div class="tree-group">
        <div class="tree-header"><span>${label}</span><span>${arr.length}</span></div>
        <div class="tree-items">${arr.map(itemHtml).join("")}</div>
      </div>`;
    }

    const treeEl = document.getElementById("nav-tree");
    treeEl.innerHTML = html || `<div style="padding:12px;color:var(--ink-muted);font-size:12.5px;">无匹配页面</div>`;
    treeEl.querySelectorAll(".tree-header").forEach(h => {
      h.addEventListener("click", () => h.parentElement.classList.toggle("collapsed"));
    });
    treeEl.querySelectorAll(".tree-item[data-slug]").forEach(el => {
      el.addEventListener("click", () => navigateToPage(el.dataset.slug));
    });
  }

  // Render Center Article + Right Context Rail
  async function renderArticle(slug) {
    const page = resolveSlug(slug) || PAGES[0];
    if (!page) {
      document.getElementById("article-wrap").innerHTML = `<p style="color:var(--ink-muted)">知识库暂无编译页面。</p>`;
      return;
    }
    currentSlug = page.slug;
    renderNavTree();

    const statusBadge = page.status === "superseded"
      ? `<span class="badge badge-superseded">Superseded</span>`
      : (page.status === "active" || page.status === "verified"
          ? `<span class="badge badge-active">${esc(page.status)}</span>`
          : `<span class="badge badge-draft">${esc(page.status)}</span>`);

    const roleLabel = page.project ? `${page.project} · ${page.project_role || "note"}` : page.type;
    let supBanner = "";
    const bodyHasSupCallout = /\[!WARNING\][^\n]*(?:Superseded|已被替代)/i.test(page.body || "");
    if (page.status === "superseded" && page.superseded_by && !bodyHasSupCallout) {
      const rep = resolveSlug(page.superseded_by);
      const linkHtml = rep
        ? `<a href="#/page/${encodeURIComponent(rep.slug)}" class="wikilink" data-slug="${esc(rep.slug)}">${esc(rep.title)}</a>`
        : `<code>${esc(page.superseded_by)}</code>`;
      supBanner = `<div class="superseded-banner"><strong>历史方案（已被推翻/替代）</strong> — 该决策已被 ${linkHtml} 取代，保留用于演进溯源。</div>`;
    }

    const metaBits = [];
    if (page.year) metaBits.push(`<span>Year: <strong>${esc(page.year)}</strong></span>`);
    if (page.authors && page.authors.length) metaBits.push(`<span>Authors: ${esc(page.authors.slice(0, 4).join(", "))}${page.authors.length > 4 ? " et al." : ""}</span>`);
    metaBits.push(`<span class="mono">Updated ${esc(page.updated)}</span>`);
    if (page.sources && page.sources.length) {
      metaBits.push(`<span class="mono" title="${esc(page.sources.join(', '))}">Source: ${esc(page.sources[0].split('/').pop())}</span>`);
    }
    const tagsHtml = (page.tags || []).map(t => `<span class="tag-chip">#${esc(t)}</span>`).join(" ");

    let colophonHtml = "";
    if (page.compiled_by) {
      const cb = page.compiled_by;
      colophonHtml = `
        <div class="trace-colophon">
          <div>
            <span>Compiled by <strong class="mono">${esc(cb.model)}</strong></span> ·
            <span class="mono">${fmtNum(cb.total_tokens)} tok (${fmtPct(cb.cache_hit_rate)} KV-Cache)</span> ·
            <span class="mono">${fmtCost(cb.est_cost_cny)}</span>
          </div>
          <button class="colophon-btn" data-span="${esc(cb.span_id)}">Inspect Trace (${esc(cb.span_id.slice(0, 9))}) →</button>
        </div>
      `;
    }

    const wrap = document.getElementById("article-wrap");
    wrap.innerHTML = `
      <div class="eyebrow">
        <span class="badge badge-${esc(page.type)}">${esc(roleLabel)}</span>
        ${statusBadge}
        <span class="mono" style="font-size:11.5px;">${esc(page.rel_path)}</span>
      </div>
      <h1 class="article-title">${esc(page.title)}</h1>
      ${page.summary ? `<p class="article-dek">${esc(page.summary)}</p>` : ""}
      <div class="meta-ribbon">
        ${metaBits.join("<span>·</span>")}
        ${tagsHtml ? `<div style="width:100%;display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;">${tagsHtml}</div>` : ""}
      </div>
      ${supBanner}
      <div class="prose" id="article-prose">${renderMarkdownHtml(page.body)}</div>
      ${colophonHtml}
    `;

    await enhanceArticleDom(wrap);
    const traceBtn = wrap.querySelector(".colophon-btn[data-span]");
    if (traceBtn) {
      traceBtn.addEventListener("click", () => openTraceDrawer(traceBtn.dataset.span));
    }

    // Build TOC
    const headings = wrap.querySelectorAll("#article-prose h2, #article-prose h3");
    const tocEl = document.getElementById("toc-list");
    const tocCard = document.getElementById("toc-card");
    if (!headings.length) {
      tocCard.style.display = "none";
    } else {
      tocCard.style.display = "block";
      tocEl.innerHTML = Array.from(headings).map((h, i) => {
        const hid = `sec_${i}`;
        h.id = hid;
        const cls = h.tagName === "H3" ? "toc-h3" : "toc-h2";
        return `<li class="${cls}"><a href="#${hid}" data-hid="${hid}">${esc(h.textContent)}</a></li>`;
      }).join("");
      tocEl.querySelectorAll("a[data-hid]").forEach(a => {
        a.addEventListener("click", e => {
          e.preventDefault();
          document.getElementById(a.dataset.hid)?.scrollIntoView({ behavior: "smooth", block: "start" });
        });
      });
    }

    // Build Backlinks
    const backlinks = (page.backlinks || []).map(s => resolveSlug(s)).filter(Boolean);
    document.getElementById("backlinks-cnt").textContent = backlinks.length;
    const blEl = document.getElementById("backlinks-list");
    if (!backlinks.length) {
      blEl.innerHTML = `<div style="font-size:12px;color:var(--ink-faint);">暂无反向引用</div>`;
    } else {
      blEl.innerHTML = backlinks.slice(0, 18).map(bp => `
        <div class="backlink-card" data-slug="${esc(bp.slug)}">
          <div class="backlink-title">${esc(bp.title)}</div>
          <div class="backlink-sub">${esc(bp.summary || bp.rel_path)}</div>
        </div>
      `).join("");
      blEl.querySelectorAll(".backlink-card[data-slug]").forEach(c => {
        c.addEventListener("click", () => navigateToPage(c.dataset.slug));
      });
    }

    // Draw Local 1-Hop Canvas Graph
    drawLocalGraph(page);
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function nodeColor(p) {
    if (p.status === "superseded") return "#8E7599";
    if (p.type === "paper" || p.type === "source") return "#B85A3A";
    if (p.type === "concept") return "#2D6A54";
    if (p.type === "synthesis") return "#9A6700";
    return "#57534E";
  }

  // Smooth interactive 1-hop Local Graph
  let localAnimId = 0;
  function drawLocalGraph(centerPage) {
    cancelAnimationFrame(localAnimId);
    const canvas = document.getElementById("local-graph");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    if (rect.width < 20) return;
    const dpr = window.devicePixelRatio || 1;
    const W = rect.width;
    const H = rect.height;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);

    const neighborSlugs = Array.from(new Set([...(centerPage.outlinks || []), ...(centerPage.backlinks || [])]))
      .filter(s => s !== centerPage.slug)
      .slice(0, 18);

    const nodes = [{ slug: centerPage.slug, page: centerPage, x: W / 2, y: H / 2, vx: 0, vy: 0, center: true }];
    neighborSlugs.forEach((s, idx) => {
      const p = resolveSlug(s);
      if (!p) return;
      const angle = (2 * Math.PI * idx) / Math.max(1, neighborSlugs.length);
      const r = Math.min(W, H) * 0.34;
      nodes.push({
        slug: p.slug,
        page: p,
        x: W / 2 + r * Math.cos(angle),
        y: H / 2 + r * Math.sin(angle),
        vx: 0,
        vy: 0,
        center: false,
      });
    });

    const nodeSet = new Map(nodes.map(n => [n.slug, n]));
    const edges = [];
    nodes.forEach(n => {
      (n.page.outlinks || []).forEach(t => {
        if (nodeSet.has(t) && n.slug !== t) edges.push([n, nodeSet.get(t)]);
      });
    });

    let hoverNode = null;
    canvas.onmousemove = e => {
      const r = canvas.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top;
      hoverNode = nodes.find(n => Math.hypot(n.x - mx, n.y - my) < (n.center ? 11 : 8)) || null;
      canvas.style.cursor = hoverNode ? "pointer" : "default";
    };
    canvas.onclick = () => { if (hoverNode && !hoverNode.center) navigateToPage(hoverNode.slug); };

    let ticks = 0;
    function step() {
      ticks++;
      if (ticks < 90) {
        for (let i = 0; i < nodes.length; i++) {
          for (let j = i + 1; j < nodes.length; j++) {
            const a = nodes[i], b = nodes[j];
            let dx = b.x - a.x, dy = b.y - a.y;
            let d2 = dx * dx + dy * dy + 1;
            let f = 260 / d2;
            a.vx -= dx * f; a.vy -= dy * f;
            b.vx += dx * f; b.vy += dy * f;
          }
        }
        edges.forEach(([a, b]) => {
          const dx = b.x - a.x, dy = b.y - a.y;
          const dist = Math.hypot(dx, dy) || 1;
          const force = (dist - 66) * 0.025;
          const fx = (dx / dist) * force, fy = (dy / dist) * force;
          a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
        });
        nodes.forEach(n => {
          if (n.center) { n.x = W / 2; n.y = H / 2; return; }
          n.vx = (n.vx + (W / 2 - n.x) * 0.005) * 0.78;
          n.vy = (n.vy + (H / 2 - n.y) * 0.005) * 0.78;
          n.x = Math.max(20, Math.min(W - 20, n.x + n.vx));
          n.y = Math.max(18, Math.min(H - 18, n.y + n.vy));
        });
      }

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      ctx.clearRect(0, 0, W, H);
      ctx.strokeStyle = isDark ? "rgba(255,255,255,0.13)" : "rgba(28,25,23,0.13)";
      ctx.lineWidth = 1;
      edges.forEach(([a, b]) => {
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      });

      nodes.forEach(n => {
        ctx.beginPath();
        const rad = n.center ? 7.5 : (hoverNode === n ? 6.5 : 4.8);
        ctx.arc(n.x, n.y, rad, 0, Math.PI * 2);
        ctx.fillStyle = n.center ? "#B85A3A" : nodeColor(n.page);
        ctx.fill();
        if (n.center || hoverNode === n) {
          ctx.lineWidth = 2;
          ctx.strokeStyle = isDark ? "#ECE8E1" : "#FFFFFF";
          ctx.stroke();
        }
      });

      const labelTarget = hoverNode || nodes[0];
      if (labelTarget) {
        const txt = labelTarget.page.title.slice(0, 26);
        ctx.font = "500 11px Inter, PingFang SC, sans-serif";
        ctx.fillStyle = isDark ? "#ECE8E1" : "#1C1917";
        ctx.textAlign = "center";
        ctx.fillText(txt, W / 2, H - 8);
      }

      if (ticks < 100 || hoverNode) localAnimId = requestAnimationFrame(step);
    }
    step();
  }

  // Full Interactive Atlas
  let atlasAnimId = 0;
  function initFullAtlas() {
    cancelAnimationFrame(atlasAnimId);
    const canvas = document.getElementById("atlas-canvas");
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const W = rect.width, H = rect.height;
    canvas.width = W * dpr; canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");

    const nodes = PAGES.map((p, i) => {
      const angle = i * 2.39996;
      const r = 26 * Math.sqrt(i + 1);
      const deg = (p.outlinks?.length || 0) + (p.backlinks?.length || 0);
      return { slug: p.slug, page: p, x: W / 2 + r * Math.cos(angle), y: H / 2 + r * Math.sin(angle), vx: 0, vy: 0, deg };
    });
    const nmap = new Map(nodes.map(n => [n.slug, n]));
    const edges = [];
    PAGES.forEach(p => {
      (p.outlinks || []).forEach(t => {
        if (nmap.has(p.slug) && nmap.has(t) && p.slug !== t) edges.push([nmap.get(p.slug), nmap.get(t)]);
      });
    });

    let camX = 0, camY = 0, scale = 1.0;
    let dragging = false, lastX = 0, lastY = 0, moved = false;
    let hovered = null;

    const toWorld = (sx, sy) => [(sx - W / 2) / scale + W / 2 - camX, (sy - H / 2) / scale + H / 2 - camY];

    canvas.onwheel = e => {
      e.preventDefault();
      scale = Math.max(0.35, Math.min(3.2, scale * (e.deltaY < 0 ? 1.12 : 0.89)));
    };
    canvas.onmousedown = e => { dragging = true; moved = false; lastX = e.clientX; lastY = e.clientY; canvas.style.cursor = "grabbing"; };
    window.onmouseup = () => { dragging = false; canvas.style.cursor = hovered ? "pointer" : "grab"; };
    canvas.onmousemove = e => {
      const r = canvas.getBoundingClientRect();
      if (dragging) {
        const dx = (e.clientX - lastX) / scale, dy = (e.clientY - lastY) / scale;
        if (Math.hypot(e.clientX - lastX, e.clientY - lastY) > 3) moved = true;
        camX += dx; camY += dy; lastX = e.clientX; lastY = e.clientY;
        return;
      }
      const [wx, wy] = toWorld(e.clientX - r.left, e.clientY - r.top);
      hovered = nodes.find(n => Math.hypot(n.x - wx, n.y - wy) < Math.max(7, 4 + Math.sqrt(n.deg) * 1.4)) || null;
      canvas.style.cursor = hovered ? "pointer" : "grab";
    };
    canvas.onclick = () => {
      if (!moved && hovered) {
        switchView("wiki");
        navigateToPage(hovered.slug);
      }
    };

    let simStep = 0;
    function frame() {
      if (currentView !== "atlas") return;
      simStep++;
      if (simStep < 220) {
        for (let i = 0; i < nodes.length; i++) {
          for (let j = i + 1; j < nodes.length; j++) {
            const a = nodes[i], b = nodes[j];
            const dx = b.x - a.x, dy = b.y - a.y;
            const d2 = dx * dx + dy * dy + 4;
            if (d2 > 90000) continue;
            const f = 520 / d2;
            a.vx -= dx * f; a.vy -= dy * f; b.vx += dx * f; b.vy += dy * f;
          }
        }
        edges.forEach(([a, b]) => {
          const dx = b.x - a.x, dy = b.y - a.y;
          const d = Math.hypot(dx, dy) || 1;
          const f = (d - 95) * 0.014;
          a.vx += (dx / d) * f; a.vy += (dy / d) * f;
          b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
        });
        nodes.forEach(n => {
          n.vx = (n.vx + (W / 2 - n.x) * 0.0022) * 0.82;
          n.vy = (n.vy + (H / 2 - n.y) * 0.0022) * 0.82;
          n.x += n.vx; n.y += n.vy;
        });
      }

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      ctx.translate(W / 2, H / 2);
      ctx.scale(scale, scale);
      ctx.translate(-W / 2 + camX, -H / 2 + camY);

      const neighborSet = new Set();
      if (hovered) {
        neighborSet.add(hovered.slug);
        edges.forEach(([a, b]) => {
          if (a === hovered) neighborSet.add(b.slug);
          if (b === hovered) neighborSet.add(a.slug);
        });
      }

      edges.forEach(([a, b]) => {
        const activeEdge = hovered && (a === hovered || b === hovered);
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.lineWidth = activeEdge ? 1.6 : 0.8;
        ctx.strokeStyle = activeEdge
          ? "#B85A3A"
          : (hovered ? (isDark ? "rgba(255,255,255,0.04)" : "rgba(28,25,23,0.04)") : (isDark ? "rgba(255,255,255,0.11)" : "rgba(28,25,23,0.11)"));
        ctx.stroke();
      });

      nodes.forEach(n => {
        const dimmed = hovered && !neighborSet.has(n.slug);
        const r = Math.min(13, 4.2 + Math.sqrt(n.deg) * 1.25);
        ctx.globalAlpha = dimmed ? 0.18 : 1.0;
        ctx.beginPath();
        ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
        ctx.fillStyle = nodeColor(n.page);
        ctx.fill();
        if (hovered === n || n.page.project_role === "overview") {
          ctx.lineWidth = 2;
          ctx.strokeStyle = isDark ? "#ECE8E1" : "#1C1917";
          ctx.stroke();
        }
        if (hovered === n || (!hovered && (n.deg >= 7 || n.page.type === "paper" || n.page.project_role === "overview")) || (hovered && neighborSet.has(n.slug))) {
          ctx.font = hovered === n ? "600 12px Inter, PingFang SC, sans-serif" : "400 10.5px Inter, PingFang SC, sans-serif";
          ctx.fillStyle = isDark ? "#ECE8E1" : "#1C1917";
          ctx.fillText(n.page.title.slice(0, 26), n.x + r + 5, n.y + 3.5);
        }
      });
      ctx.globalAlpha = 1.0;
      ctx.restore();
      atlasAnimId = requestAnimationFrame(frame);
    }
    frame();
  }

  // Chronicle View
  function renderChronicle() {
    const phases = PAGES.filter(p => p.type === "project" && p.project_role === "phase").sort((a, b) => a.slug.localeCompare(b.slug));
    const decs = PAGES.filter(p => p.type === "project" && p.project_role === "decision");
    const exps = PAGES.filter(p => p.type === "project" && p.project_role === "experiment");
    const overview = PAGES.find(p => p.type === "project" && p.project_role === "overview");
    if (overview) document.getElementById("chronicle-title").textContent = overview.title;

    const body = document.getElementById("chronicle-body");
    if (!phases.length) {
      body.innerHTML = `<p style="color:var(--ink-muted)">当前知识库暂无项目演进阶段。</p>`;
      return;
    }

    body.innerHTML = phases.map(ph => {
      const outSet = new Set(ph.outlinks || []);
      const phDecs = decs.filter(d => outSet.has(d.slug) || (d.outlinks || []).includes(ph.slug));
      const phExps = exps.filter(e => outSet.has(e.slug) || (e.outlinks || []).includes(ph.slug));
      return `
        <div class="chronicle-phase">
          <div class="phase-card">
            <div class="phase-head">
              <div class="phase-title" data-slug="${esc(ph.slug)}">${esc(ph.title)}</div>
              <span class="mono" style="font-size:12px;color:var(--ink-muted);">${esc(ph.slug)}</span>
            </div>
            <div style="color:var(--ink-secondary);font-size:14px;">${esc(ph.summary)}</div>
            ${(phDecs.length || phExps.length) ? `
              <div class="phase-children">
                ${phDecs.map(d => `
                  <div class="child-pill-card" data-slug="${esc(d.slug)}">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                      <span class="badge ${d.status === 'superseded' ? 'badge-superseded' : 'badge-active'}">${d.status === 'superseded' ? 'Superseded ADR' : 'Active ADR'}</span>
                    </div>
                    <div style="font-weight:600;font-size:13px;${d.status === 'superseded' ? 'text-decoration:line-through;opacity:0.78;' : ''}">${esc(d.title)}</div>
                    <div style="font-size:12px;color:var(--ink-muted);margin-top:3px;">${esc((d.summary || '').slice(0, 72))}</div>
                  </div>
                `).join("")}
                ${phExps.map(ex => `
                  <div class="child-pill-card" data-slug="${esc(ex.slug)}">
                    <div style="margin-bottom:4px;"><span class="badge badge-synthesis">Experiment</span></div>
                    <div style="font-weight:600;font-size:13px;">${esc(ex.title)}</div>
                    <div style="font-size:12px;color:var(--ink-muted);margin-top:3px;">${esc((ex.summary || '').slice(0, 72))}</div>
                  </div>
                `).join("")}
              </div>
            ` : ""}
          </div>
        </div>
      `;
    }).join("");

    body.querySelectorAll("[data-slug]").forEach(el => {
      el.addEventListener("click", () => {
        switchView("wiki");
        navigateToPage(el.dataset.slug);
      });
    });
  }

  // Traces Observatory & Slide-Over Drawer
  let traceOp = "", traceStatus = "", traceKw = "";
  let activeSpan = null, leftTab = "user", rightTab = "response", leftRendered = false, rightPretty = true;

  function renderTraces() {
    const filtered = SPANS.filter(s => {
      if (traceOp && s.op !== traceOp) return false;
      if (traceStatus && s.status !== traceStatus) return false;
      if (traceKw) {
        const hay = [s.span_id, s.trace_id, s.op, s.stage, s.target, s.model, (s.output_pages || []).join(" ")].join(" ").toLowerCase();
        if (!hay.includes(traceKw)) return false;
      }
      return true;
    });

    const total = filtered.length;
    const ok = filtered.filter(s => s.status === "ok").length;
    const retry = filtered.filter(s => s.status === "retry").length;
    const err = filtered.filter(s => s.status === "error").length;
    const totTok = filtered.reduce((a, s) => a + (s.total_tokens || 0), 0);
    const inTok = filtered.reduce((a, s) => a + (s.prompt_tokens || 0), 0);
    const hitTok = filtered.reduce((a, s) => a + (s.cache_hit_tokens || 0), 0);
    const outTok = filtered.reduce((a, s) => a + (s.completion_tokens || 0), 0);
    const hitRate = inTok > 0 ? hitTok / inTok : 0;
    const avgLat = total > 0 ? Math.round(filtered.reduce((a, s) => a + (s.latency_ms || 0), 0) / total) : 0;
    const cost = filtered.reduce((a, s) => a + (s.est_cost_cny || 0), 0);

    document.getElementById("trace-kpis").innerHTML = `
      <div class="kpi-cell">
        <div class="kpi-label">LLM Calls</div>
        <div class="kpi-val">${fmtNum(total)}</div>
        <div class="kpi-sub">${ok} ok · ${retry} retry · ${err} error</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Token Volume</div>
        <div class="kpi-val">${fmtNum(totTok)}</div>
        <div class="kpi-sub">in ${fmtNum(inTok)} · out ${fmtNum(outTok)}</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">DeepSeek KV-Cache Hit</div>
        <div class="kpi-val" style="color:var(--sage)">${fmtPct(hitRate)}</div>
        <div class="kpi-sub">cached ${fmtNum(hitTok)} tok</div>
        <div class="cache-bar"><div class="cache-fill" style="width:${Math.min(100, hitRate * 100).toFixed(1)}%"></div></div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Mean Latency</div>
        <div class="kpi-val">${(avgLat / 1000).toFixed(2)}s</div>
        <div class="kpi-sub">${fmtNum(avgLat)} ms / request</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Total Expenditure</div>
        <div class="kpi-val" style="color:var(--accent)">${fmtCost(cost)}</div>
        <div class="kpi-sub">CNY (cache-aware billing)</div>
      </div>
    `;

    // Detect multi-span traces for waterfall indentation
    const seenTraceFirst = new Set();
    const maxLat = Math.max(1, ...filtered.map(s => s.latency_ms || 0));
    const tbody = document.getElementById("trace-tbody");
    tbody.innerHTML = filtered.map(s => {
      const isChild = seenTraceFirst.has(s.trace_id);
      seenTraceFirst.add(s.trace_id);
      const stCls = s.status === "ok" ? "dot-ok" : (s.status === "retry" ? "dot-retry" : "dot-error");
      const att = s.attempt > 1 ? ` #${s.attempt}` : "";
      const latPct = Math.max(4, Math.round(((s.latency_ms || 0) / maxLat) * 100));
      const ts = (s.timestamp || "").replace("T", " ").slice(0, 19);
      const sel = activeSpan && activeSpan.span_id === s.span_id ? "selected" : "";
      return `
        <tr class="${isChild ? 'trace-child' : ''} ${sel}" data-span="${esc(s.span_id)}">
          <td class="mono" style="font-size:12px;color:var(--ink-muted);white-space:nowrap;">${esc(ts)}</td>
          <td style="white-space:nowrap;"><span class="badge badge-project">${esc(s.op)}</span> <span class="mono" style="font-size:11.5px;color:var(--ink-muted);">${esc(s.stage)}</span></td>
          <td style="max-width:300px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${esc(s.target)}">${esc(s.target || "—")}</td>
          <td class="mono" style="font-size:12px;">${esc(s.model)}</td>
          <td><span class="status-dot ${stCls}">● ${esc(s.status)}${att}</span></td>
          <td class="mono" style="font-size:12px;white-space:nowrap;"><span class="lat-track"><span class="lat-fill" style="width:${latPct}%"></span></span>${(s.latency_ms / 1000).toFixed(2)}s</td>
          <td class="mono" style="font-size:12px;white-space:nowrap;">${fmtNum(s.total_tokens)} <span style="color:var(--sage)">(${fmtPct(s.cache_hit_rate)})</span></td>
          <td class="mono" style="font-size:12px;">${fmtCost(s.est_cost_cny)}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="8" style="text-align:center;padding:36px;color:var(--ink-muted);">无匹配的调用记录</td></tr>`;

    tbody.querySelectorAll("tr[data-span]").forEach(tr => {
      tr.addEventListener("click", () => openTraceDrawer(tr.dataset.span));
    });
  }

  function syntaxHighlightJson(raw) {
    let pretty = raw;
    try { pretty = JSON.stringify(JSON.parse(raw), null, 2); } catch (_) { return null; }
    const escaped = esc(pretty);
    return escaped.replace(/("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g, match => {
      let cls = "json-num";
      if (/^"/.test(match)) cls = /:$/.test(match) ? "json-key" : "json-str";
      else if (/true|false|null/.test(match)) cls = "json-bool";
      return `<span class="${cls}">${match}</span>`;
    });
  }

  function openTraceDrawer(spanId) {
    const sp = SPANS.find(s => s.span_id === spanId);
    if (!sp) return;
    activeSpan = sp;
    if (currentView === "traces") renderTraces();

    document.getElementById("dr-title").textContent = `${sp.op} / ${sp.stage} — ${sp.target || sp.span_id}`;
    document.getElementById("dr-pills").innerHTML = `
      <span class="mono">trace: ${esc(sp.trace_id)}</span>
      <span class="mono">span: ${esc(sp.span_id)}</span>
      <span class="mono">${esc(sp.provider)}/${esc(sp.model)}</span>
      <span class="mono">${(sp.latency_ms / 1000).toFixed(2)}s</span>
      <span class="mono">hit ${fmtNum(sp.cache_hit_tokens)} / miss ${fmtNum(sp.cache_miss_tokens)} / out ${fmtNum(sp.completion_tokens)}</span>
      <span class="mono" style="color:var(--accent)">${fmtCost(sp.est_cost_cny)}</span>
    `;

    const outs = sp.output_pages || [];
    const outEl = document.getElementById("dr-outputs");
    if (!outs.length) {
      outEl.style.display = "none";
    } else {
      outEl.style.display = "flex";
      outEl.innerHTML = `<span style="color:var(--ink-muted)">Generated Wiki Pages:</span>` + outs.map(op => {
        const stem = op.split("/").pop().replace(/\.md$/i, "");
        return `<span class="out-chip" data-slug="${esc(stem)}">→ ${esc(op)}</span>`;
      }).join("");
      outEl.querySelectorAll(".out-chip[data-slug]").forEach(ch => {
        ch.addEventListener("click", () => {
          closeTraceDrawer();
          switchView("wiki");
          navigateToPage(ch.dataset.slug);
        });
      });
    }

    renderDrawerPanes();
    document.getElementById("drawer-backdrop").classList.add("open");
    document.getElementById("trace-drawer").classList.add("open");
  }

  function renderDrawerPanes() {
    if (!activeSpan) return;
    const blob = activeSpan._blob || {};
    const leftRaw = leftTab === "user" ? (blob.user_prompt || "(No user prompt saved)") : (blob.system_prompt || "(No system prompt saved)");
    const leftEl = document.getElementById("dr-left");
    if (leftRendered) {
      leftEl.innerHTML = `<div class="prose" style="font-size:13.5px">${renderMarkdownHtml(leftRaw)}</div>`;
      bindWikilinks(leftEl);
    } else {
      leftEl.innerHTML = `<pre class="raw-pre">${esc(leftRaw)}</pre>`;
    }

    let rightRaw = "";
    if (rightTab === "response") rightRaw = blob.raw_response || "(Empty response)";
    else if (rightTab === "reasoning") rightRaw = blob.reasoning_content || "(No reasoning_content on this call)";
    else rightRaw = blob.error_traceback || activeSpan.error || "(No error)";

    const rightEl = document.getElementById("dr-right");
    if (rightPretty && rightTab === "response") {
      const highlighted = syntaxHighlightJson(rightRaw);
      if (highlighted) {
        rightEl.innerHTML = `<pre class="raw-pre">${highlighted}</pre>`;
      } else {
        rightEl.innerHTML = `<div class="prose" style="font-size:13.5px">${renderMarkdownHtml(rightRaw)}</div>`;
        bindWikilinks(rightEl);
      }
    } else {
      rightEl.innerHTML = `<pre class="raw-pre">${esc(rightRaw)}</pre>`;
    }

    document.querySelectorAll("[data-left]").forEach(b => b.classList.toggle("active", b.dataset.left === leftTab));
    document.querySelectorAll("[data-right]").forEach(b => b.classList.toggle("active", b.dataset.right === rightTab));
    document.getElementById("toggle-left-render").classList.toggle("active", leftRendered);
    document.getElementById("toggle-right-pretty").classList.toggle("active", rightPretty);
  }

  function closeTraceDrawer() {
    document.getElementById("drawer-backdrop").classList.remove("open");
    document.getElementById("trace-drawer").classList.remove("open");
  }

  // Radar & Inbox Review Workbench
  let radarCat = "all";
  let radarDate = "all";
  let radarStatus = "pending";
  let radarKw = "";
  let interactiveMode = false;
  let hasGdocsInbox = false;
  let hasWechatSession = false;
  let wechatListening = false;
  let radarPollTimer = null;
  let wechatLiveRefreshTimer = null;
  const radarSelected = new Set();

  const RADAR_CAT_LABELS = {
    ai_infra: "AI Infra",
    agentic_rl: "Agentic RL",
    tech_blog: "Tech Blog",
    industry_news: "Industry News",
    paper: "Paper",
    inbox: "Inbox",
  };

  function populateRadarDates() {
    const sel = document.getElementById("radar-date-sel");
    const prev = sel.value || "all";
    const dates = [...new Set(RADAR_ITEMS.map(x => x.date).filter(Boolean))].sort().reverse();
    sel.innerHTML = `<option value="all">Date: All Recent (${dates.length}d)</option>` +
      dates.map(d => `<option value="${esc(d)}">${esc(d)}</option>`).join("");
    sel.value = dates.includes(prev) ? prev : "all";
    radarDate = sel.value;
  }

  function filteredRadarItems() {
    return RADAR_ITEMS.filter(it => {
      if (radarDate !== "all" && it.date !== radarDate) return false;
      if (radarStatus !== "all" && it.status !== radarStatus) return false;
      if (radarCat === "inbox") {
        if (!["inbox", "gdocs", "chat"].includes(it.origin) && it.category !== "inbox") return false;
      } else if (radarCat !== "all" && it.category !== radarCat) {
        return false;
      }
      if (radarKw) {
        const hay = [it.title, it.summary_zh, it.why_it_matters, it.source_name, (it.tags || []).join(" "), it.url, it.primary_url].join(" ").toLowerCase();
        if (!hay.includes(radarKw)) return false;
      }
      return true;
    });
  }

  function updateRadarActionButtons() {
    const cnt = radarSelected.size;
    const promoteBtn = document.getElementById("btn-radar-promote");
    const dismissBtn = document.getElementById("btn-radar-dismiss");
    const fetchBtn = document.getElementById("btn-radar-fetch");
    const wechatBtn = document.getElementById("btn-pull-wechat");
    const gdocBtn = document.getElementById("btn-pull-gdoc");
    const inboxBtn = document.getElementById("btn-toggle-inbox");
    promoteBtn.textContent = `编译选中项 (${cnt})`;
    fetchBtn.disabled = !interactiveMode;
    wechatBtn.disabled = !interactiveMode || !hasWechatSession;
    if (wechatListening) {
      wechatBtn.textContent = "● 微信实时监听中";
      wechatBtn.style.borderColor = "var(--sage)";
      wechatBtn.style.color = "var(--sage)";
      wechatBtn.title = "微信 ClawBot 正在后台实时长轮询，手机转发后几秒内自动出现";
    } else {
      wechatBtn.textContent = "↓ 同步微信";
      wechatBtn.title = hasWechatSession ? "拉取微信 ClawBot 未读转发与截图" : "请先运行 uv run wiki wechat login 扫码绑定";
    }
    gdocBtn.disabled = !interactiveMode;
    inboxBtn.disabled = !interactiveMode;
    promoteBtn.disabled = !interactiveMode || cnt === 0;
    dismissBtn.disabled = !interactiveMode || cnt === 0;
  }

  function renderRadar() {
    populateRadarDates();
    updateRadarBadge();
    updateRadarActionButtons();

    const listEl = document.getElementById("radar-list");
    const rows = filteredRadarItems();
    if (!rows.length) {
      listEl.innerHTML = `<div class="radar-empty">
        <div style="font-size:15px;font-weight:500;color:var(--ink);margin-bottom:6px;">当前筛选下暂无候选条目</div>
        <div style="font-size:12.5px;">点击右上角 <strong>抓取今日雷达</strong>，或在终端运行 <code>uv run wiki radar fetch</code> / <code>wiki inbox add</code>。</div>
      </div>`;
      return;
    }

    listEl.innerHTML = rows.map(it => {
      const checked = radarSelected.has(it.id);
      const scoreVal = Number(it.score || 0);
      const scoreCls = scoreVal >= 8.0 ? "high" : (scoreVal >= 6.5 ? "mid" : "");
      const scoreTxt = scoreVal > 0 ? scoreVal.toFixed(1) : "NEW";
      const targetUrl = it.primary_url || it.url || "";
      const hasResolvedPrimary = it.primary_url && it.url && it.primary_url !== it.url;
      const sigBadge = it.industry_signal === "high"
        ? `<span class="radar-cat sig-high">工业界强信号</span>`
        : (it.industry_signal === "low" ? `<span class="radar-cat">偏学术</span>` : "");
      const originBadge = it.origin && it.origin !== "radar"
        ? `<span class="radar-cat origin-${esc(it.origin)}">${esc(it.origin === "gdocs" ? "Google Docs" : it.origin.toUpperCase())}</span>`
        : "";
      const relPills = (it.related_slugs || []).map(s => {
        const found = resolveSlug(s);
        return `<a class="radar-rel-pill" data-slug="${esc(found ? found.slug : s)}">[[${esc(found ? found.title : s)}]]</a>`;
      }).join("");
      const statusControls = it.status === "ingested" && it.ingested_slug
        ? `<button class="studio-btn" data-open-slug="${esc(it.ingested_slug)}" style="border-color:var(--sage);color:var(--sage);">打开 Wiki 页 →</button>`
        : (it.status === "dismissed" && interactiveMode
            ? `<button class="studio-btn" data-restore-id="${esc(it.id)}">恢复待审</button>`
            : (interactiveMode
                ? `<button class="studio-btn" data-promote-one="${esc(it.id)}">单独编译</button>`
                : ""));

      return `<div class="radar-card ${checked ? "selected" : ""} ${esc(it.status)}" data-id="${esc(it.id)}">
        <input type="checkbox" class="radar-check" data-check-id="${esc(it.id)}" ${checked ? "checked" : ""} ${it.status === "ingested" ? "disabled" : ""} />
        <div class="radar-card-body">
          <div class="radar-card-head">
            <span class="radar-score ${scoreCls}">${scoreTxt}</span>
            <span class="radar-cat">${esc(RADAR_CAT_LABELS[it.category] || it.category)}</span>
            ${sigBadge}
            ${originBadge}
            <span class="mono" style="font-size:11px;color:var(--ink-faint);">${esc(it.id)}</span>
            ${it.status === "ingested" ? `<span class="radar-cat" style="background:var(--sage-soft);color:var(--sage);border-color:transparent;">✓ 已入库</span>` : ""}
            ${it.status === "error" ? `<span class="radar-cat" style="background:var(--rust-soft);color:var(--rust);border-color:transparent;">出错: ${esc(it.error_msg || "")}</span>` : ""}
          </div>
          ${targetUrl
            ? `<a class="radar-title" href="${esc(targetUrl)}" target="_blank" rel="noopener">${esc(it.title)}</a>`
            : `<div class="radar-title">${esc(it.title)}</div>`}
          ${it.summary_zh ? `<p class="radar-summary">${esc(it.summary_zh)}</p>` : (it.raw_snippet ? `<p class="radar-summary" style="color:var(--ink-muted);">${esc(it.raw_snippet.slice(0, 220))}</p>` : "")}
          ${it.why_it_matters ? `<div class="radar-why">工程/行业价值：${esc(it.why_it_matters)}</div>` : ""}
          ${hasResolvedPrimary ? `<div style="font-size:12px;color:var(--sage);margin-bottom:6px;">一手溯源：<a href="${esc(it.primary_url)}" target="_blank" rel="noopener" style="color:var(--sage);">${esc(it.primary_url)}</a> <span style="color:var(--ink-faint);">（原入口：${esc(it.url)}）</span></div>` : ""}
          <div class="radar-footer">
            <div class="radar-meta">
              <span>${esc(it.source_name || it.origin)}</span>
              <span>${esc(it.published || it.date)}</span>
              ${(it.tags || []).slice(0, 4).map(t => `<span class="tag">#${esc(t)}</span>`).join("")}
              ${relPills}
            </div>
            <div style="display:flex;gap:6px;align-items:center;">${statusControls}</div>
          </div>
        </div>
      </div>`;
    }).join("");

    listEl.querySelectorAll("[data-check-id]").forEach(cb => {
      cb.addEventListener("change", () => {
        if (cb.checked) radarSelected.add(cb.dataset.checkId);
        else radarSelected.delete(cb.dataset.checkId);
        cb.closest(".radar-card")?.classList.toggle("selected", cb.checked);
        updateRadarActionButtons();
      });
    });
    listEl.querySelectorAll(".radar-rel-pill[data-slug]").forEach(el => {
      el.addEventListener("click", e => { e.preventDefault(); navigateToPage(el.dataset.slug); });
    });
    listEl.querySelectorAll("[data-open-slug]").forEach(btn => {
      btn.addEventListener("click", () => navigateToPage(btn.dataset.openSlug));
    });
    listEl.querySelectorAll("[data-promote-one]").forEach(btn => {
      btn.addEventListener("click", () => triggerRadarPromote([btn.dataset.promoteOne]));
    });
    listEl.querySelectorAll("[data-restore-id]").forEach(btn => {
      btn.addEventListener("click", () => triggerRadarRestore([btn.dataset.restoreId]));
    });
  }

  function showRadarBanner(job) {
    const banner = document.getElementById("radar-job-banner");
    const txt = document.getElementById("radar-job-text");
    const links = document.getElementById("radar-job-links");
    if (!job || job.status === "idle") {
      banner.className = "radar-banner";
      return;
    }
    banner.className = `radar-banner show ${job.status}`;
    const prog = job.total > 0 && job.status === "running" ? ` (${job.current}/${job.total})` : "";
    txt.textContent = `${job.message || job.status}${prog}`;
    const okResults = (job.results || []).filter(r => r.ok && r.slug);
    links.innerHTML = okResults.map(r =>
      `<a class="studio-btn" href="#/page/${encodeURIComponent(r.slug)}" style="text-decoration:none;">查看 ${esc(r.slug)} →</a>`
    ).join("") + (job.status === "done"
      ? `<button class="studio-btn primary" id="btn-banner-reload">刷新页面加载最新 Wiki</button>`
      : "");
    const reloadBtn = document.getElementById("btn-banner-reload");
    if (reloadBtn) {
      reloadBtn.addEventListener("click", () => {
        location.hash = "#/radar";
        location.reload();
      });
    }
  }

  async function refreshRadarFromApi() {
    if (!interactiveMode) return;
    try {
      const r = await fetch("/api/radar", { cache: "no-store" });
      if (!r.ok) return;
      const data = await r.json();
      if (Array.isArray(data.items)) {
        RADAR_ITEMS = data.items;
        renderRadar();
      }
      if (data.job) showRadarBanner(data.job);
    } catch (_) {}
  }

  function startJobPolling() {
    if (radarPollTimer) clearInterval(radarPollTimer);
    radarPollTimer = setInterval(async () => {
      try {
        const r = await fetch("/api/job", { cache: "no-store" });
        if (!r.ok) return;
        const data = await r.json();
        showRadarBanner(data.job);
        if (data.job && data.job.status !== "running") {
          clearInterval(radarPollTimer);
          radarPollTimer = null;
          radarSelected.clear();
          await refreshRadarFromApi();
        }
      } catch (_) {}
    }, 1400);
  }

  async function triggerRadarFetch() {
    const r = await fetch("/api/radar/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ use_llm: true }),
    });
    const data = await r.json();
    if (data.job) showRadarBanner(data.job);
    if (r.ok) startJobPolling();
  }

  async function triggerRadarPromote(ids) {
    if (!ids.length) return;
    const r = await fetch("/api/radar/promote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    const data = await r.json();
    if (data.job) showRadarBanner(data.job);
    if (r.ok) startJobPolling();
  }

  async function triggerRadarDismiss(ids) {
    if (!ids.length) return;
    const r = await fetch("/api/radar/dismiss", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    if (r.ok) {
      ids.forEach(id => radarSelected.delete(id));
      await refreshRadarFromApi();
    }
  }

  async function triggerRadarRestore(ids) {
    const r = await fetch("/api/radar/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    if (r.ok) await refreshRadarFromApi();
  }

  async function triggerInboxSubmit() {
    const text = document.getElementById("inbox-text-input").value.trim();
    const title = document.getElementById("inbox-title-input").value.trim();
    const compileNow = document.getElementById("inbox-compile-now").checked;
    if (!text) return;
    const r = await fetch("/api/inbox/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, title, compile_now: compileNow }),
    });
    const data = await r.json();
    if (data.job) showRadarBanner(data.job);
    if (r.ok) {
      document.getElementById("inbox-text-input").value = "";
      document.getElementById("inbox-title-input").value = "";
      document.getElementById("inbox-composer").classList.remove("open");
      startJobPolling();
    }
  }

  async function triggerPullWechat() {
    const r = await fetch("/api/inbox/pull-wechat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await r.json();
    if (data.job) showRadarBanner(data.job);
    if (data.already_listening) {
      await refreshRadarFromApi();
      return;
    }
    if (r.ok) startJobPolling();
  }

  async function triggerPullGdoc() {
    let docUrl = "";
    if (!hasGdocsInbox) {
      const entered = window.prompt("粘贴你的 Google 文档收件箱链接（首次配置后会自动保存到本地 radar.toml）：", "");
      if (!entered || !entered.trim()) return;
      docUrl = entered.trim();
    }
    const r = await fetch("/api/inbox/pull-gdoc", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ doc_url: docUrl }),
    });
    const data = await r.json();
    if (data.job) showRadarBanner(data.job);
    if (r.ok) {
      if (docUrl) hasGdocsInbox = true;
      startJobPolling();
    }
  }

  async function probeInteractiveServer() {
    if (!location.protocol.startsWith("http")) return;
    try {
      const r = await fetch("/api/health", { cache: "no-store" });
      if (!r.ok) return;
      const data = await r.json();
      if (data && data.interactive) {
        interactiveMode = true;
        hasGdocsInbox = Boolean(data.has_gdocs_inbox);
        hasWechatSession = Boolean(data.has_wechat_session);
        wechatListening = Boolean(data.wechat_listening);
        const pill = document.getElementById("radar-mode-pill");
        pill.textContent = wechatListening ? "● 本地交互 + 微信实时监听" : "● 本地交互已就绪";
        pill.classList.add("live");
        updateRadarActionButtons();
        if (wechatListening && !wechatLiveRefreshTimer) {
          wechatLiveRefreshTimer = setInterval(() => {
            if (currentView === "radar" && !radarPollTimer) refreshRadarFromApi();
          }, 8000);
        }
        if (data.job && data.job.status === "running") {
          showRadarBanner(data.job);
          startJobPolling();
        }
        if (currentView === "radar") renderRadar();
      }
    } catch (_) {}
  }

  // Navigation & View Switching
  function switchView(view) {
    currentView = view;
    document.querySelectorAll("#main-tabs .nav-tab").forEach(b => b.classList.toggle("active", b.dataset.view === view));
    document.querySelectorAll(".view-section").forEach(s => s.classList.toggle("active", s.id === `view-${view}`));
    if (view === "radar") renderRadar();
    else if (view === "chronicle") renderChronicle();
    else if (view === "atlas") initFullAtlas();
    else if (view === "traces") renderTraces();
    else if (view === "wiki" && currentSlug) renderArticle(currentSlug);
  }

  function navigateToPage(slug) {
    const p = resolveSlug(slug);
    if (!p) return;
    if (currentView !== "wiki") switchView("wiki");
    history.replaceState(null, "", `#/page/${encodeURIComponent(p.slug)}`);
    renderArticle(p.slug);
  }

  // Command Palette (Ctrl+K)
  let cmdIndex = 0;
  let cmdMatches = [];
  const cmdBackdrop = document.getElementById("cmd-backdrop");
  const cmdInput = document.getElementById("cmd-input");
  const cmdResults = document.getElementById("cmd-results");

  function openCmd() {
    cmdBackdrop.classList.add("open");
    cmdInput.value = "";
    updateCmdResults();
    setTimeout(() => cmdInput.focus(), 10);
  }
  function closeCmd() { cmdBackdrop.classList.remove("open"); }

  function updateCmdResults() {
    const q = cmdInput.value.trim().toLowerCase();
    if (!q) {
      cmdMatches = PAGES.slice(0, 20);
    } else {
      const scored = [];
      for (const p of PAGES) {
        let sc = 0;
        if (p.title.toLowerCase().includes(q)) sc += 10;
        if (p.slug.toLowerCase().includes(q)) sc += 8;
        if ((p.summary || "").toLowerCase().includes(q)) sc += 5;
        if ((p.tags || []).some(t => t.toLowerCase().includes(q))) sc += 4;
        if (p.body.toLowerCase().includes(q)) sc += 2;
        if (sc > 0) scored.push([sc, p]);
      }
      scored.sort((a, b) => b[0] - a[0]);
      cmdMatches = scored.slice(0, 25).map(x => x[1]);
    }
    cmdIndex = 0;
    renderCmdList();
  }

  function renderCmdList() {
    cmdResults.innerHTML = cmdMatches.map((p, idx) => `
      <div class="cmd-item ${idx === cmdIndex ? 'selected' : ''}" data-slug="${esc(p.slug)}">
        <div style="min-width:0;">
          <div class="cmd-item-title">${esc(p.title)}</div>
          <div class="cmd-item-sub">${esc(p.summary || p.rel_path)}</div>
        </div>
        <span class="badge badge-${esc(p.type)}">${esc(p.project_role || p.type)}</span>
      </div>
    `).join("") || `<div style="padding:18px;text-align:center;color:var(--ink-muted);">未找到相关页面</div>`;

    cmdResults.querySelectorAll(".cmd-item[data-slug]").forEach(el => {
      el.addEventListener("click", () => { closeCmd(); navigateToPage(el.dataset.slug); });
    });
  }

  // Event Bindings
  document.querySelectorAll("#main-tabs .nav-tab").forEach(btn => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document.getElementById("brand-home").addEventListener("click", () => switchView("wiki"));
  document.getElementById("jump-atlas").addEventListener("click", e => { e.preventDefault(); switchView("atlas"); });

  document.getElementById("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("llm_wiki_theme", next);
    updateThemeBtn();
    if (currentView === "wiki" && currentSlug) renderArticle(currentSlug);
  });

  document.getElementById("rail-filter").addEventListener("input", e => {
    railFilterText = e.target.value;
    renderNavTree();
  });

  document.querySelectorAll("#trace-op-pills .filter-pill").forEach(b => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#trace-op-pills .filter-pill").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      traceOp = b.dataset.op || "";
      renderTraces();
    });
  });
  document.getElementById("trace-status-sel").addEventListener("change", e => { traceStatus = e.target.value; renderTraces(); });
  document.getElementById("trace-search").addEventListener("input", e => { traceKw = e.target.value.trim().toLowerCase(); renderTraces(); });

  // Radar & Inbox bindings
  document.querySelectorAll("#radar-cat-pills .filter-pill").forEach(b => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#radar-cat-pills .filter-pill").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      radarCat = b.dataset.cat || "all";
      renderRadar();
    });
  });
  document.getElementById("radar-date-sel").addEventListener("change", e => { radarDate = e.target.value; renderRadar(); });
  document.getElementById("radar-status-sel").addEventListener("change", e => { radarStatus = e.target.value; renderRadar(); });
  document.getElementById("radar-search").addEventListener("input", e => { radarKw = e.target.value.trim().toLowerCase(); renderRadar(); });
  document.getElementById("btn-radar-sel-all").addEventListener("click", () => {
    const visible = filteredRadarItems().filter(x => x.status !== "ingested");
    const allSel = visible.length > 0 && visible.every(x => radarSelected.has(x.id));
    visible.forEach(x => allSel ? radarSelected.delete(x.id) : radarSelected.add(x.id));
    renderRadar();
  });
  document.getElementById("btn-radar-fetch").addEventListener("click", triggerRadarFetch);
  document.getElementById("btn-pull-wechat").addEventListener("click", triggerPullWechat);
  document.getElementById("btn-pull-gdoc").addEventListener("click", triggerPullGdoc);
  document.getElementById("btn-radar-promote").addEventListener("click", () => triggerRadarPromote([...radarSelected]));
  document.getElementById("btn-radar-dismiss").addEventListener("click", () => triggerRadarDismiss([...radarSelected]));
  document.getElementById("btn-toggle-inbox").addEventListener("click", () => {
    document.getElementById("inbox-composer").classList.toggle("open");
  });
  document.getElementById("btn-close-inbox").addEventListener("click", () => {
    document.getElementById("inbox-composer").classList.remove("open");
  });
  document.getElementById("btn-inbox-submit").addEventListener("click", triggerInboxSubmit);

  document.getElementById("dr-close").addEventListener("click", closeTraceDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeTraceDrawer);
  document.querySelectorAll("[data-left]").forEach(b => b.addEventListener("click", () => { leftTab = b.dataset.left; renderDrawerPanes(); }));
  document.querySelectorAll("[data-right]").forEach(b => b.addEventListener("click", () => { rightTab = b.dataset.right; renderDrawerPanes(); }));
  document.getElementById("toggle-left-render").addEventListener("click", () => { leftRendered = !leftRendered; renderDrawerPanes(); });
  document.getElementById("toggle-right-pretty").addEventListener("click", () => { rightPretty = !rightPretty; renderDrawerPanes(); });
  document.getElementById("copy-left").addEventListener("click", () => navigator.clipboard?.writeText(document.getElementById("dr-left").innerText));
  document.getElementById("copy-right").addEventListener("click", () => navigator.clipboard?.writeText(document.getElementById("dr-right").innerText));

  document.getElementById("open-cmd").addEventListener("click", openCmd);
  cmdBackdrop.addEventListener("click", e => { if (e.target === cmdBackdrop) closeCmd(); });
  cmdInput.addEventListener("input", updateCmdResults);
  cmdInput.addEventListener("keydown", e => {
    if (e.key === "ArrowDown") { e.preventDefault(); cmdIndex = Math.min(cmdMatches.length - 1, cmdIndex + 1); renderCmdList(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); cmdIndex = Math.max(0, cmdIndex - 1); renderCmdList(); }
    else if (e.key === "Enter" && cmdMatches[cmdIndex]) { closeCmd(); navigateToPage(cmdMatches[cmdIndex].slug); }
    else if (e.key === "Escape") closeCmd();
  });

  window.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      cmdBackdrop.classList.contains("open") ? closeCmd() : openCmd();
    } else if (e.key === "Escape") {
      closeCmd();
      closeTraceDrawer();
    }
  });

  // Initial Boot: honor URL hash `#/page/<slug>` or `#/traces` or pick best landing page
  const hash = location.hash || "";
  const defaultLanding =
    PAGES.find(p => p.project_role === "overview") ||
    PAGES.find(p => p.type === "paper") ||
    PAGES[0];

  if (hash.startsWith("#/radar")) {
    if (defaultLanding) currentSlug = defaultLanding.slug;
    renderNavTree();
    switchView("radar");
  } else if (hash.startsWith("#/traces")) {
    if (defaultLanding) currentSlug = defaultLanding.slug;
    renderNavTree();
    switchView("traces");
  } else if (hash.startsWith("#/page/")) {
    const targetSlug = decodeURIComponent(hash.slice("#/page/".length));
    renderArticle(targetSlug);
  } else if (defaultLanding) {
    renderArticle(defaultLanding.slug);
  } else {
    renderNavTree();
  }
  probeInteractiveServer();
})();
</script>
</body>
</html>
"""


def build_editorial_site(
    vault_path: Path,
    *,
    out_dir: Path | None = None,
    trace_limit: int = 120,
    default_view: str = "wiki",
) -> tuple[Path, int, int]:
    """Compile the vault's Markdown pages, link graph, and traces into an Editorial Research Studio site.

    Returns (index_html_path, page_count, trace_count).
    """
    vault = vault_path.expanduser().resolve()
    cfg = load_config(vault)
    store = WikiStore(vault)
    store.rebuild()

    pages = list_wiki_pages(vault)
    raw_files = list_raw_files(vault)

    trace_store = TraceStore(vault, cfg.trace)
    spans = trace_store.list_spans(limit=trace_limit) if trace_limit > 0 else []

    # Map rel_path -> most recent trace span that produced it
    compiled_by_map: dict[str, dict[str, Any]] = {}
    enriched_spans: list[dict[str, Any]] = []
    for sp in spans:
        sp_dict = sp.model_dump(mode="json")
        sp_dict["_blob"] = trace_store.load_blob(sp) or {}
        enriched_spans.append(sp_dict)
        for out_rel in sp.output_pages:
            norm = out_rel.replace("\\", "/")
            if norm not in compiled_by_map:
                compiled_by_map[norm] = {
                    "span_id": sp.span_id,
                    "trace_id": sp.trace_id,
                    "model": sp.model,
                    "timestamp": sp.timestamp,
                    "total_tokens": sp.total_tokens,
                    "cache_hit_rate": sp.cache_hit_rate,
                    "est_cost_cny": sp.est_cost_cny,
                }

    serialized_pages: list[dict[str, Any]] = []
    for p in pages:
        fm = p.frontmatter
        outlinks = store.get_outlinks(p.slug)
        backlinks = store.get_backlinks(p.slug)
        serialized_pages.append(
            {
                "slug": p.slug,
                "rel_path": p.rel_path,
                "type": fm.type,
                "status": fm.status,
                "title": fm.title,
                "summary": fm.summary,
                "created": fm.created,
                "updated": fm.updated,
                "tags": fm.tags,
                "sources": fm.sources,
                "authors": fm.authors,
                "year": fm.year,
                "project": fm.project,
                "project_role": fm.project_role,
                "supersedes": fm.supersedes,
                "superseded_by": fm.superseded_by,
                "body": p.body,
                "outlinks": outlinks,
                "backlinks": backlinks,
                "compiled_by": compiled_by_map.get(p.rel_path),
            }
        )

    radar_items = [
        it.model_dump(mode="json")
        for it in RadarStore(vault).list_items(days=21, status="all")
    ]

    payload = {
        "vault_name": cfg.vault.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "raw_count": len(raw_files),
        "pages": serialized_pages,
        "spans": enriched_spans,
        "radar": radar_items,
    }

    target_dir = out_dir.expanduser().resolve() if out_dir else (vault / ".wiki" / "site")
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    (target_dir / "wiki-data.js").write_text(
        f"window.__WIKI_STUDIO_DATA__ = {safe_json};\n",
        encoding="utf-8",
    )

    rendered_html = _STUDIO_HTML.replace("__SITE_TITLE__", html.escape(cfg.vault.name))
    if default_view == "traces":
        rendered_html = rendered_html.replace(
            'const hash = location.hash || "";',
            'const hash = location.hash || "#/traces";',
        )
    elif default_view == "radar":
        rendered_html = rendered_html.replace(
            'const hash = location.hash || "";',
            'const hash = location.hash || "#/radar";',
        )

    index_html = target_dir / "index.html"
    index_html.write_text(rendered_html, encoding="utf-8")
    return index_html, len(serialized_pages), len(enriched_spans)
