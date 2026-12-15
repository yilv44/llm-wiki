"""Bidirectional private GitHub sync for mobile AI assistants (e.g. Meta Muse GitHub Connector)."""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from llm_wiki.config import WikiConfig, save_config
from llm_wiki.inbox import scan_inbox_drops
from llm_wiki.store import WikiStore

_VAULT_LOCKS: dict[Path, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

_FORBIDDEN_STAGE_PATTERNS = (
    ".env",
    ".wiki/",
    "radar.toml",
    ".key",
    ".pem",
    "wechat_session.json",
)

_MANDATORY_GITIGNORE_LINES = [
    "# Disposable derived index, credentials & secrets (NEVER sync)",
    ".wiki/",
    ".env",
    ".env.*",
    "radar.toml",
    "*.key",
    "*.pem",
    "",
    "# Obsidian workspace noise",
    ".obsidian/workspace.json",
    ".obsidian/workspace-mobile.json",
    ".obsidian/cache",
    "",
    "# OS noise",
    ".DS_Store",
    "Thumbs.db",
]


def _get_vault_lock(vault: Path) -> threading.Lock:
    key = vault.resolve()
    with _LOCKS_GUARD:
        lock = _VAULT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _VAULT_LOCKS[key] = lock
        return lock


@dataclass
class GitSyncResult:
    ok: bool = True
    skipped: bool = False
    message: str = ""
    pulled_commits: int = 0
    pushed_commits: int = 0
    drops_added: int = 0
    drops_skipped: int = 0
    changed_files: list[str] = field(default_factory=list)
    error: str = ""


def _run_git(vault: Path, args: list[str], *, timeout: float = 45.0) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(vault),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        check=False,
    )


def _is_forbidden_staged_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip().lower()
    base = Path(norm).name
    if base == ".env" or base.startswith(".env."):
        return True
    if base in {"radar.toml", "wechat_session.json"}:
        return True
    if norm.startswith(".wiki/") or "/.wiki/" in norm:
        return True
    if base.endswith((".key", ".pem")):
        return True
    return False


def ensure_vault_gitignore(vault_path: Path, *, include_raw: bool = False) -> Path:
    """Ensure the vault's .gitignore strictly protects secrets, caches, and heavy raw/ archives."""
    vault = vault_path.expanduser().resolve()
    gi_path = vault / ".gitignore"
    existing_lines = gi_path.read_text(encoding="utf-8", errors="replace").splitlines() if gi_path.is_file() else []
    existing_set = {ln.strip() for ln in existing_lines}

    additions: list[str] = []
    for line in _MANDATORY_GITIGNORE_LINES:
        if not line or line.startswith("#"):
            continue
        if line not in existing_set:
            additions.append(line)

    if not include_raw and "raw/" not in existing_set:
        additions.append("raw/")

    if not gi_path.is_file():
        content = "\n".join(_MANDATORY_GITIGNORE_LINES) + ("\n\n# Exclude heavy raw/ source archives by default\nraw/\n" if not include_raw else "\n")
        gi_path.write_text(content, encoding="utf-8")
    elif additions:
        tail = "\n".join(["", "# Managed by llm-wiki git sync (secrets & heavy archives)"] + additions) + "\n"
        gi_path.write_text("\n".join(existing_lines).rstrip() + "\n" + tail, encoding="utf-8")
    return gi_path


def write_muse_sync_readme(vault_path: Path, vault_name: str = "Personal LLM Wiki") -> Path:
    """Write a concise repository README.md guiding GitHub-connected mobile AI assistants (e.g. Meta Muse)."""
    vault = vault_path.expanduser().resolve()
    readme_path = vault / "README.md"
    drops_keep = vault / "inbox" / "drops" / ".gitkeep"
    drops_keep.parent.mkdir(parents=True, exist_ok=True)
    if not drops_keep.exists():
        drops_keep.write_text("", encoding="utf-8")

    content = f"""# {vault_name}

This private repository mirrors a local-first **LLM Wiki** knowledge base for seamless access from mobile AI assistants (such as **Meta Muse** via the GitHub Connector) and desktop Obsidian.

## How AI Assistants Should Read This Wiki

1. **Start with `wiki/index.md`**: Read the structured catalog first to find exact file paths across Papers (`wiki/papers/`), Articles (`wiki/sources/`), Concepts (`wiki/concepts/`), Syntheses (`wiki/synthesis/`), and Projects (`wiki/projects/`).
2. **Check `wiki/log.md` and `inbox/digests/` for recent updates**: The bottom of `wiki/log.md` records newly compiled pages and milestones, while `inbox/digests/` lists daily Radar & Inbox candidate digests.
3. **Read only relevant pages**: Open the 2–5 specific `.md` files needed for the user's question rather than scanning the entire repository.
4. **Respect page status**: Distinguish `active`/`verified` conclusions from `superseded` historical decisions (which point to their replacement via `superseded_by`).
5. **Cite pages clearly**: Reference pages with Obsidian wikilinks like `[[slug|Title]]`.

## How to Save New Items Back to This Wiki (Mobile Capture)

To send a new link, paper, article excerpt, or research note from mobile AI back to the user's PC:
1. Create a new Markdown file at **`inbox/drops/YYYY-MM-DD-<short-slug>.md`** (never overwrite existing files).
2. Include:
   - A clear `# Title`
   - Any primary source URL (arXiv, GitHub repo, or technical blog link)
   - Key excerpts, discussion conclusions, or user notes.
3. The user's PC automatically pulls `inbox/drops/` every ~2 minutes, resolves primary sources, stages or compiles them into `wiki/`, and pushes the updated wiki back to this repository.
"""
    readme_path.write_text(content, encoding="utf-8")
    return readme_path


def setup_vault_git_sync(
    vault_path: Path,
    config: WikiConfig,
    *,
    remote_url: str | None = None,
    remote_name: str = "origin",
    branch: str = "main",
    poll_interval_seconds: int = 120,
    auto_compile_drops: bool = False,
    include_raw: bool = False,
    enable: bool | None = None,
) -> dict[str, Any]:
    """Initialize local git repo in vault, harden .gitignore, write Muse README, and persist [git_sync] config."""
    vault = vault_path.expanduser().resolve()
    ensure_vault_gitignore(vault, include_raw=include_raw)
    readme_path = write_muse_sync_readme(vault, config.vault.name)

    if not (vault / ".git").exists():
        res_init = _run_git(vault, ["init", "-b", branch])
        if res_init.returncode != 0:
            # Older git fallback
            _run_git(vault, ["init"])
            _run_git(vault, ["checkout", "-B", branch])

    # Ensure remote URL if provided
    if remote_url and remote_url.strip():
        clean_url = remote_url.strip()
        check_rem = _run_git(vault, ["remote", "get-url", remote_name])
        if check_rem.returncode == 0:
            _run_git(vault, ["remote", "set-url", remote_name, clean_url])
        else:
            _run_git(vault, ["remote", "add", remote_name, clean_url])

    # Check current remote URL for reporting & default enable state
    rem_res = _run_git(vault, ["remote", "get-url", remote_name])
    active_remote = rem_res.stdout.strip() if rem_res.returncode == 0 else ""
    effective_enable = bool(active_remote) if enable is None else enable

    config.git_sync.enabled = effective_enable
    config.git_sync.remote = remote_name
    config.git_sync.branch = branch
    config.git_sync.poll_interval_seconds = poll_interval_seconds
    config.git_sync.auto_compile_drops = auto_compile_drops
    config.git_sync.include_raw = include_raw
    save_config(vault, config)

    return {
        "vault": str(vault),
        "branch": branch,
        "remote": remote_name,
        "remote_url": active_remote,
        "enabled": effective_enable,
        "include_raw": include_raw,
        "readme_path": str(readme_path),
    }


def get_vault_git_status(vault_path: Path, config: WikiConfig) -> dict[str, Any]:
    """Inspect vault git sync readiness, remote, dirty file count, and secret protection."""
    vault = vault_path.expanduser().resolve()
    is_git = (vault / ".git").exists()
    remote = config.git_sync.remote
    branch = config.git_sync.branch
    info: dict[str, Any] = {
        "enabled": config.git_sync.enabled,
        "is_git_repo": is_git,
        "remote": remote,
        "branch": branch,
        "remote_url": "",
        "dirty_files": 0,
        "poll_interval_seconds": config.git_sync.poll_interval_seconds,
        "auto_compile_drops": config.git_sync.auto_compile_drops,
        "include_raw": config.git_sync.include_raw,
    }
    if not is_git:
        return info

    rem = _run_git(vault, ["remote", "get-url", remote])
    if rem.returncode == 0:
        info["remote_url"] = rem.stdout.strip()
    st = _run_git(vault, ["status", "--porcelain"])
    if st.returncode == 0:
        lines = [ln for ln in st.stdout.splitlines() if ln.strip()]
        info["dirty_files"] = len(lines)
    return info


def _commit_local_changes(vault: Path, prefix: str) -> list[str]:
    """Stage safe vault files and commit locally. Returns list of committed paths (empty if clean)."""
    add_res = _run_git(vault, ["add", "-A"])
    if add_res.returncode != 0:
        raise RuntimeError(f"git add failed: {add_res.stderr.strip()}")

    staged = _run_git(vault, ["diff", "--cached", "--name-only"])
    files = [ln.strip() for ln in staged.stdout.splitlines() if ln.strip()]
    if not files:
        return []

    # Hard safety guardrail: never commit secrets/caches even if .gitignore was manually edited
    forbidden = [f for f in files if _is_forbidden_staged_path(f)]
    if forbidden:
        _run_git(vault, ["reset", "HEAD", "--", *forbidden])
        files = [f for f in files if f not in forbidden]
        if not files:
            return []

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    msg = f"{prefix}: {ts} ({len(files)} file{'s' if len(files) != 1 else ''})"
    c_res = _run_git(vault, ["commit", "-m", msg])
    if c_res.returncode != 0:
        stderr = c_res.stderr.strip() or c_res.stdout.strip()
        if "nothing to commit" in stderr.lower():
            return []
        raise RuntimeError(f"git commit failed: {stderr}")
    return files


def sync_vault_git(
    vault_path: Path,
    config: WikiConfig,
    *,
    pull: bool = True,
    push: bool = True,
    scan_drops: bool = True,
    use_llm_for_drops: bool = True,
) -> GitSyncResult:
    """Run one thread-safe bidirectional Git sync cycle (pull -> scan inbox/drops -> commit & push)."""
    vault = vault_path.expanduser().resolve()
    if not (vault / ".git").exists():
        return GitSyncResult(ok=False, skipped=True, error="Vault is not a git repository yet. Run `wiki sync setup`.")

    remote = config.git_sync.remote
    branch = config.git_sync.branch
    lock = _get_vault_lock(vault)

    with lock:
        ensure_vault_gitignore(vault, include_raw=config.git_sync.include_raw)
        rem_check = _run_git(vault, ["remote", "get-url", remote])
        has_remote = rem_check.returncode == 0 and bool(rem_check.stdout.strip())

        pulled_commits = 0
        pushed_commits = 0
        drops_added = 0
        drops_skipped = 0
        changed_files: list[str] = []

        # 1. Commit any local edits first so pull --rebase stays clean
        try:
            changed_files.extend(_commit_local_changes(vault, config.git_sync.commit_prefix))
        except Exception as exc:
            return GitSyncResult(ok=False, error=str(exc))

        # 2. Fetch & pull remote updates (e.g. mobile Muse commits into inbox/drops/ or wiki/)
        if pull and has_remote:
            f_res = _run_git(vault, ["fetch", remote, branch])
            if f_res.returncode == 0:
                # Check if HEAD exists and count commits behind
                head_ok = _run_git(vault, ["rev-parse", "--verify", "HEAD"]).returncode == 0
                rem_ref = f"{remote}/{branch}"
                rem_ok = _run_git(vault, ["rev-parse", "--verify", rem_ref]).returncode == 0
                if head_ok and rem_ok:
                    cnt_res = _run_git(vault, ["rev-list", f"HEAD..{rem_ref}", "--count"])
                    behind = int(cnt_res.stdout.strip() or "0") if cnt_res.returncode == 0 else 0
                    if behind > 0:
                        p_res = _run_git(vault, ["pull", "--rebase", remote, branch])
                        if p_res.returncode != 0:
                            _run_git(vault, ["rebase", "--abort"])
                            return GitSyncResult(
                                ok=False,
                                error=f"git pull --rebase conflict (aborted safely): {p_res.stderr.strip()[:200]}",
                            )
                        pulled_commits = behind
                        WikiStore(vault).ensure_fresh()
                elif not head_ok and rem_ok:
                    _run_git(vault, ["checkout", "-B", branch, rem_ref])
                    pulled_commits = 1
                    WikiStore(vault).ensure_fresh()
            else:
                # Ignore "couldn't find remote ref" on brand-new empty GitHub repos
                err_txt = (f_res.stderr or "").lower()
                if "couldn't find remote ref" not in err_txt and "remote ref does not exist" not in err_txt:
                    return GitSyncResult(ok=False, error=f"git fetch failed: {f_res.stderr.strip()[:220]}")

        # 3. Scan inbox/drops/ for any new Markdown notes / URL lists dropped by mobile Muse
        if scan_drops:
            try:
                added_items, skipped_cnt = scan_inbox_drops(
                    vault,
                    config,
                    compile_now=config.git_sync.auto_compile_drops,
                    use_llm=use_llm_for_drops,
                )
                drops_added = len(added_items)
                drops_skipped = skipped_cnt
            except Exception as exc:
                return GitSyncResult(
                    ok=False,
                    pulled_commits=pulled_commits,
                    error=f"inbox/drops scan failed: {exc}",
                )

        # 4. Commit any updated digests or newly compiled pages produced by inbox/drops scan
        if drops_added > 0:
            try:
                changed_files.extend(_commit_local_changes(vault, config.git_sync.commit_prefix))
            except Exception as exc:
                return GitSyncResult(ok=False, pulled_commits=pulled_commits, drops_added=drops_added, error=str(exc))

        # 5. Push if local branch is ahead of remote (or remote branch doesn't exist yet)
        if push and has_remote:
            head_ok = _run_git(vault, ["rev-parse", "--verify", "HEAD"]).returncode == 0
            if head_ok:
                rem_ref = f"{remote}/{branch}"
                rem_ok = _run_git(vault, ["rev-parse", "--verify", rem_ref]).returncode == 0
                ahead = 1
                if rem_ok:
                    a_res = _run_git(vault, ["rev-list", f"{rem_ref}..HEAD", "--count"])
                    ahead = int(a_res.stdout.strip() or "0") if a_res.returncode == 0 else 0
                if ahead > 0:
                    push_res = _run_git(vault, ["push", "-u", remote, branch])
                    if push_res.returncode != 0:
                        return GitSyncResult(
                            ok=False,
                            pulled_commits=pulled_commits,
                            drops_added=drops_added,
                            changed_files=changed_files,
                            error=f"git push failed: {push_res.stderr.strip()[:220]}",
                        )
                    pushed_commits = ahead

        parts = []
        if pulled_commits:
            parts.append(f"拉取 {pulled_commits} 次远程提交")
        if drops_added:
            parts.append(f"收取 inbox/drops {drops_added} 条")
        if pushed_commits:
            parts.append(f"推送 {pushed_commits} 次本地更新")
        msg = "GitHub 同步完成：" + ("，".join(parts) if parts else "已是最新状态")
        return GitSyncResult(
            ok=True,
            message=msg,
            pulled_commits=pulled_commits,
            pushed_commits=pushed_commits,
            drops_added=drops_added,
            drops_skipped=drops_skipped,
            changed_files=changed_files,
        )


def watch_vault_git_sync(
    vault_path: Path,
    config_loader: Callable[[], WikiConfig],
    *,
    stop_event: threading.Event,
    on_synced: Callable[[GitSyncResult], None] | None = None,
) -> None:
    """Background polling loop checking remote private GitHub repo every N seconds (0 LLM tokens when idle)."""
    while not stop_event.is_set():
        try:
            cfg = config_loader()
            interval = max(15, int(cfg.git_sync.poll_interval_seconds or 120))
        except Exception:
            interval = 120
        if stop_event.wait(interval):
            break
        try:
            cfg = config_loader()
            if not cfg.git_sync.enabled:
                continue
            res = sync_vault_git(vault_path, cfg, pull=True, push=cfg.git_sync.auto_push, scan_drops=True)
            if on_synced is not None and (res.pulled_commits > 0 or res.drops_added > 0 or res.pushed_commits > 0 or not res.ok):
                on_synced(res)
        except Exception:
            continue
