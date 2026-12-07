"""Read-only Codex CLI and Claude Code session slimmer & SSH importer."""

from __future__ import annotations

import json
import re
import subprocess
import tarfile
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki.vault import slugify

# Self-contained pure-stdlib Python 3 script executed read-only on a remote SSH host
# (or locally) to slim gigabytes of Codex/Claude JSONL rollouts down to a few MB.
REMOTE_SLIM_SCRIPT = r'''
import gzip
import json
import os
import pathlib
import re
import sys
import tarfile
import tempfile

CONFIG = json.loads(sys.argv[1])
OUT_TAR = pathlib.Path(CONFIG["out_tar"])
CWD_FILTERS = [c.lower() for c in CONFIG.get("cwd_filters", []) if c.strip()]
INCLUDE_SUBAGENTS = bool(CONFIG.get("include_subagents", False))
MAX_TURN_CHARS = int(CONFIG.get("max_turn_chars", 3500))
MIN_TURNS = int(CONFIG.get("min_turns", 1))

NOISE_PREFIXES = (
    "<environment_context>",
    "<skills_instructions>",
    "<permissions instructions>",
    "<multi_agent_role>",
    "<INSTRUCTIONS>",
    "# AGENTS.md instructions",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<command-name>",
    "<system-reminder>",
)

CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)


def clean_turn_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    for prefix in NOISE_PREFIXES:
        if text.startswith(prefix):
            return ""
    # Strip inline <environment_context>...</environment_context> blocks if embedded
    text = re.sub(r"<environment_context>.*?</environment_context>", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.DOTALL).strip()
    if not text:
        return ""

    # Fold huge fenced code/log dumps inside turns while keeping small snippets intact
    def _fold_code(m: re.Match) -> str:
        blk = m.group(0)
        if len(blk) <= 1200:
            return blk
        return blk[:500] + f"\n... [code/log block folded: {len(blk)} chars] ...\n" + blk[-300:]

    text = CODE_BLOCK_RE.sub(_fold_code, text)
    if len(text) > MAX_TURN_CHARS:
        head = int(MAX_TURN_CHARS * 0.7)
        tail = MAX_TURN_CHARS - head
        text = text[:head] + f"\n... [{len(text) - MAX_TURN_CHARS} chars omitted] ...\n" + text[-tail:]
    return text.strip()


def match_cwd(cwd: str) -> bool:
    if not CWD_FILTERS:
        return True
    low = (cwd or "").lower()
    return any(tok in low for tok in CWD_FILTERS)


def load_codex_index(home: pathlib.Path) -> dict:
    titles = {}
    for root_name in (".codex", ".codex-share"):
        idx_path = home / root_name / "session_index.jsonl"
        if not idx_path.is_file():
            continue
        with idx_path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                sid = str(obj.get("id") or "").strip()
                tname = str(obj.get("thread_name") or "").strip()
                upd = str(obj.get("updated_at") or "").strip()
                if sid and tname:
                    prev = titles.get(sid)
                    if prev is None or upd >= prev[1]:
                        titles[sid] = (tname, upd)
    return titles


def extract_codex_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("input_text", "output_text", "text"):
                t = item.get("text")
                if isinstance(t, str) and t.strip():
                    parts.append(t.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n\n".join(parts)
    return ""


def parse_codex_file(fpath: pathlib.Path, title_map: dict):
    sid = ""
    cwd = ""
    started_at = ""
    updated_at = ""
    source_origin = "unknown"
    is_subagent = False
    turns = []

    with fpath.open(encoding="utf-8", errors="replace") as fh:
        for line_no, line in enumerate(fh):
            try:
                obj = json.loads(line)
            except Exception:
                continue
            ts = str(obj.get("timestamp") or "")
            if ts:
                if not started_at:
                    started_at = ts
                updated_at = ts

            otype = obj.get("type")
            payload = obj.get("payload")
            if otype == "session_meta" and isinstance(payload, dict):
                sid = str(payload.get("id") or payload.get("session_id") or sid)
                cwd = str(payload.get("cwd") or cwd)
                if payload.get("timestamp"):
                    started_at = str(payload["timestamp"])
                src = payload.get("source")
                if isinstance(src, dict):
                    if "subagent" in src:
                        is_subagent = True
                        source_origin = "subagent"
                    else:
                        source_origin = ",".join(src.keys())
                elif isinstance(src, str):
                    source_origin = src
                    if "subagent" in src.lower():
                        is_subagent = True

                # Fast-path skip if cwd doesn't match or subagent excluded
                if cwd and not match_cwd(cwd):
                    return None, "cwd_skip"
                if is_subagent and not INCLUDE_SUBAGENTS:
                    return None, "subagent_skip"

            elif otype == "response_item" and isinstance(payload, dict) and payload.get("type") == "message":
                role = payload.get("role")
                if role not in ("user", "assistant"):
                    continue
                phase = payload.get("phase")
                raw_txt = extract_codex_content(payload.get("content"))
                cleaned = clean_turn_text(raw_txt)
                if not cleaned:
                    continue
                # Drop tiny repetitive commentary pings ("我先看一下文件") while keeping substantive analysis
                if role == "assistant" and phase == "commentary" and len(cleaned) < 120:
                    continue
                # Deduplicate consecutive identical turns
                if turns and turns[-1]["role"] == role and turns[-1]["text"] == cleaned:
                    continue
                turns.append({"idx": len(turns) + 1, "role": role, "text": cleaned})

    if not match_cwd(cwd):
        return None, "cwd_skip"
    if is_subagent and not INCLUDE_SUBAGENTS:
        return None, "subagent_skip"
    if len(turns) < MIN_TURNS:
        return None, "empty_skip"

    if not sid:
        sid = fpath.stem
    idx_entry = title_map.get(sid)
    title = idx_entry[0] if idx_entry else ""
    if not title:
        for t in turns:
            if t["role"] == "user":
                title = t["text"].splitlines()[0][:80]
                break
    title = title or fpath.stem

    return {
        "session_id": sid,
        "source_tool": "codex",
        "source_origin": source_origin,
        "is_subagent": is_subagent,
        "title": title,
        "cwd": cwd,
        "started_at": started_at[:19],
        "updated_at": (idx_entry[1] if idx_entry and idx_entry[1] else updated_at)[:19],
        "turn_count": len(turns),
        "char_count": sum(len(t["text"]) for t in turns),
        "turns": turns,
    }, "ok"


def parse_claude_file(fpath: pathlib.Path, dir_name: str):
    sid = fpath.stem
    title = ""
    started_at = ""
    updated_at = ""
    turns = []
    cwd = dir_name

    with fpath.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            ts = str(obj.get("timestamp") or "")
            if ts:
                if not started_at:
                    started_at = ts
                updated_at = ts
            if obj.get("cwd"):
                cwd = str(obj["cwd"])
            otype = obj.get("type")
            if otype == "ai-title" and obj.get("aiTitle"):
                title = str(obj["aiTitle"]).strip()
            elif otype in ("user", "assistant"):
                msg = obj.get("message") or {}
                content = msg.get("content")
                parts = []
                if isinstance(content, str):
                    parts.append(content)
                elif isinstance(content, list):
                    for blk in content:
                        if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                            parts.append(str(blk["text"]))
                cleaned = clean_turn_text("\n\n".join(parts))
                if not cleaned:
                    continue
                if turns and turns[-1]["role"] == otype and turns[-1]["text"] == cleaned:
                    continue
                turns.append({"idx": len(turns) + 1, "role": otype, "text": cleaned})

    if len(turns) < MIN_TURNS:
        return None
    if not title:
        for t in turns:
            if t["role"] == "user":
                title = t["text"].splitlines()[0][:80]
                break
    return {
        "session_id": sid,
        "source_tool": "claude",
        "source_origin": "claude-code",
        "is_subagent": False,
        "title": title or fpath.stem,
        "cwd": cwd,
        "started_at": started_at[:19],
        "updated_at": updated_at[:19],
        "turn_count": len(turns),
        "char_count": sum(len(t["text"]) for t in turns),
        "turns": turns,
    }


def main():
    home = pathlib.Path.home()
    title_map = load_codex_index(home)

    scanned_files = 0
    raw_bytes = 0
    skipped_subagents = 0
    skipped_cwd = 0
    skipped_empty = 0
    sessions_by_id = {}

    for root_name in (".codex", ".codex-share"):
        sdir = home / root_name / "sessions"
        if not sdir.is_dir():
            continue
        for fpath in sorted(sdir.rglob("*.jsonl")):
            scanned_files += 1
            fsize = fpath.stat().st_size
            rec, reason = parse_codex_file(fpath, title_map)
            if reason == "subagent_skip":
                skipped_subagents += 1
                raw_bytes += fsize
                continue
            if reason == "cwd_skip":
                skipped_cwd += 1
                continue
            raw_bytes += fsize
            if reason != "ok" or rec is None:
                skipped_empty += 1
                continue
            prev = sessions_by_id.get(rec["session_id"])
            if prev is None or rec["char_count"] > prev["char_count"]:
                sessions_by_id[rec["session_id"]] = rec

    # Scan matching Claude Code project directories & memory/*.md
    claude_memory_files = []
    claude_projects = home / ".claude" / "projects"
    if claude_projects.is_dir():
        for proj_dir in sorted(claude_projects.iterdir()):
            if not proj_dir.is_dir():
                continue
            norm_dir = proj_dir.name.replace("-", "_").lower()
            if CWD_FILTERS and not any(tok.replace("-", "_") in norm_dir for tok in CWD_FILTERS):
                continue
            for jf in sorted(proj_dir.glob("*.jsonl")):
                scanned_files += 1
                raw_bytes += jf.stat().st_size
                rec = parse_claude_file(jf, proj_dir.name)
                if rec is not None:
                    sessions_by_id[rec["session_id"]] = rec
            mem_dir = proj_dir / "memory"
            if mem_dir.is_dir():
                for mf in sorted(mem_dir.glob("*.md")):
                    claude_memory_files.append((proj_dir.name, mf))

    sessions = sorted(sessions_by_id.values(), key=lambda s: (s.get("started_at") or "", s["session_id"]))

    by_month = {}
    by_cwd = {}
    for s in sessions:
        m = (s.get("started_at") or "unknown")[:7]
        by_month[m] = by_month.get(m, 0) + 1
        c = s.get("cwd") or "unknown"
        by_cwd[c] = by_cwd.get(c, 0) + 1

    with tempfile.TemporaryDirectory() as td:
        tdir = pathlib.Path(td)
        jsonl_path = tdir / "sessions-slim.jsonl"
        with jsonl_path.open("w", encoding="utf-8") as fh:
            for s in sessions:
                fh.write(json.dumps(s, ensure_ascii=False) + "\n")
        slim_bytes = jsonl_path.stat().st_size

        mem_out = tdir / "claude-memory"
        mem_out.mkdir(exist_ok=True)
        mem_names = []
        for idx_m, (proj_name, mf) in enumerate(claude_memory_files):
            safe_name = f"{idx_m + 1:02d}-{mf.name}"
            text = mf.read_text(encoding="utf-8", errors="replace")
            header = f"<!-- source_project: {proj_name} | file: {mf.name} -->\n\n"
            (mem_out / safe_name).write_text(header + text, encoding="utf-8")
            mem_names.append(safe_name)

        stats = {
            "scanned_files": scanned_files,
            "skipped_subagents": skipped_subagents,
            "skipped_cwd": skipped_cwd,
            "skipped_empty": skipped_empty,
            "kept_sessions": len(sessions),
            "raw_bytes": raw_bytes,
            "slim_bytes": slim_bytes,
            "claude_memory_files": mem_names,
            "by_month": dict(sorted(by_month.items())),
            "by_cwd": dict(sorted(by_cwd.items(), key=lambda kv: -kv[1])),
        }
        (tdir / "pull-stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

        with tarfile.open(OUT_TAR, "w:gz") as tar:
            tar.add(jsonl_path, arcname="sessions-slim.jsonl")
            tar.add(tdir / "pull-stats.json", arcname="pull-stats.json")
            tar.add(mem_out, arcname="claude-memory")

    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
'''


@dataclass
class SlimSession:
    session_id: str
    source_tool: str
    source_origin: str
    title: str
    cwd: str
    started_at: str
    updated_at: str
    turn_count: int
    char_count: int
    turns: list[dict[str, Any]] = field(default_factory=list)
    is_subagent: bool = False


@dataclass
class PullSummary:
    project_raw_dir: Path
    sessions_file: Path
    claude_memory_dir: Path
    stats: dict[str, Any]


def load_slim_sessions(sessions_jsonl: Path) -> list[SlimSession]:
    """Load slimmed sessions from `raw/projects/<project>/sessions-slim.jsonl`."""
    sessions: list[SlimSession] = []
    if not sessions_jsonl.is_file():
        return sessions
    for line in sessions_jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        sessions.append(
            SlimSession(
                session_id=str(obj.get("session_id") or ""),
                source_tool=str(obj.get("source_tool") or "codex"),
                source_origin=str(obj.get("source_origin") or ""),
                title=str(obj.get("title") or "Untitled"),
                cwd=str(obj.get("cwd") or ""),
                started_at=str(obj.get("started_at") or ""),
                updated_at=str(obj.get("updated_at") or ""),
                turn_count=int(obj.get("turn_count") or len(obj.get("turns") or [])),
                char_count=int(obj.get("char_count") or 0),
                turns=list(obj.get("turns") or []),
                is_subagent=bool(obj.get("is_subagent", False)),
            )
        )
    return sessions


def pull_remote_sessions_ssh(
    *,
    host: str,
    vault_path: Path,
    project_slug: str,
    cwd_filters: list[str] | None = None,
    include_subagents: bool = False,
    max_turn_chars: int = 3500,
) -> PullSummary:
    """Run read-only slimming on a remote SSH host and pull the compact archive into raw/projects/<project>/."""
    safe_proj = slugify(project_slug)
    dest_dir = vault_path.resolve() / "raw" / "projects" / safe_proj
    dest_dir.mkdir(parents=True, exist_ok=True)

    remote_tar = f"/tmp/llm_wiki_slim_{uuid.uuid4().hex[:10]}.tar.gz"
    cfg_payload = json.dumps(
        {
            "out_tar": remote_tar,
            "cwd_filters": cwd_filters or [safe_proj],
            "include_subagents": include_subagents,
            "max_turn_chars": max_turn_chars,
        }
    )

    try:
        # Step 1: Execute read-only slimming script on remote host via stdin
        # Pass config safely as single-quoted JSON argument
        quoted_cfg = cfg_payload.replace("'", "'\"'\"'")
        proc = subprocess.run(
            ["ssh", host, f"python3 - '{quoted_cfg}'"],
            input=REMOTE_SLIM_SCRIPT,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Remote slimming failed on `{host}` (exit {proc.returncode}):\n{proc.stderr.strip()}"
            )

        # Parse JSON summary printed on the last non-empty stdout line
        stdout_lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        stats = json.loads(stdout_lines[-1]) if stdout_lines else {}

        # Step 2: SCP compact archive to local temp file and extract cleanly
        with tempfile.TemporaryDirectory(prefix="llm_wiki_pull_") as td:
            local_tar = Path(td) / "slim.tar.gz"
            scp_proc = subprocess.run(
                ["scp", f"{host}:{remote_tar}", str(local_tar)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if scp_proc.returncode != 0:
                raise RuntimeError(f"SCP failed: {scp_proc.stderr.strip()}")

            with tarfile.open(local_tar, "r:gz") as tar:
                tar.extractall(dest_dir, filter="data")

        return PullSummary(
            project_raw_dir=dest_dir,
            sessions_file=dest_dir / "sessions-slim.jsonl",
            claude_memory_dir=dest_dir / "claude-memory",
            stats=stats,
        )
    finally:
        # Step 3: Always remove temporary archive from remote /tmp
        subprocess.run(
            ["ssh", host, f"rm -f '{remote_tar}'"],
            capture_output=True,
            check=False,
        )
