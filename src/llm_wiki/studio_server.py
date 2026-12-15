"""Lightweight local-only interactive HTTP server for Editorial Research Studio."""

from __future__ import annotations

import http.server
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from llm_wiki.agent_qa import answer_query_agentic
from llm_wiki.concepts import archive_or_merge_concept, author_concept_page
from llm_wiki.config import load_config
from llm_wiki.git_sync import sync_vault_git, watch_vault_git_sync
from llm_wiki.inbox import promote_radar_items, pull_gdocs_inbox, stage_inbox_item
from llm_wiki.query import answer_query, save_query_answer
from llm_wiki.radar import RadarStore, fetch_daily_radar, load_radar_config
from llm_wiki.wechat import listen_wechat_forever, load_wechat_session, sync_wechat_messages

_MAX_BODY_BYTES = 2 * 1024 * 1024
_ALLOWED_ORIGINS_HOSTS = {"127.0.0.1", "localhost", "::1"}


_STAGE_STEP_MAP: dict[str, int] = {
    "queued": 0,
    "fetching": 1,
    "preparing": 2,
    "compiling": 3,
    "indexing": 4,
    "done": 4,
    "error": 4,
}


class StudioJobState:
    """Thread-safe tracker for serialized background fetch/compile jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.status: str = "idle"  # idle | running | done | error
        self.kind: str = ""
        self.message: str = ""
        self.current: int = 0
        self.total: int = 0
        self.stage: str = "idle"
        self.step_index: int = 0
        self.step_total: int = 0
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.item_ids: list[str] = []
        self.item_states: dict[str, dict[str, Any]] = {}
        self.results: list[dict[str, Any]] = []
        self.updated_at: str = ""

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = 0.0
            if self.started_at > 0:
                end_ts = time.time() if self.status == "running" else (self.finished_at or time.time())
                elapsed = max(0.0, round(end_ts - self.started_at, 1))
            return {
                "status": self.status,
                "kind": self.kind,
                "message": self.message,
                "current": self.current,
                "total": self.total,
                "stage": self.stage,
                "step_index": self.step_index,
                "step_total": self.step_total,
                "started_at": self.started_at,
                "elapsed_sec": elapsed,
                "item_ids": list(self.item_ids),
                "item_states": {k: dict(v) for k, v in self.item_states.items()},
                "results": list(self.results),
                "updated_at": self.updated_at,
            }

    def try_start(
        self,
        kind: str,
        message: str,
        total: int = 0,
        *,
        item_ids: list[str] | None = None,
        item_titles: dict[str, str] | None = None,
        step_total: int = 0,
        stage: str = "queued",
    ) -> bool:
        with self._lock:
            if self.status == "running":
                return False
            ids = list(dict.fromkeys(item_ids or []))
            titles = item_titles or {}
            self.status = "running"
            self.kind = kind
            self.message = message
            self.current = 0
            self.total = total
            self.stage = stage
            self.step_index = _STAGE_STEP_MAP.get(stage, 0)
            self.step_total = step_total
            self.started_at = time.time()
            self.finished_at = 0.0
            self.item_ids = ids
            self.item_states = {
                iid: {
                    "id": iid,
                    "title": titles.get(iid, iid),
                    "stage": "queued",
                    "step_index": 0,
                    "step_total": step_total or 4,
                    "message": "排队中…",
                    "slug": "",
                    "error": "",
                }
                for iid in ids
            }
            self.results = []
            self.updated_at = datetime.now().strftime("%H:%M:%S")
            return True

    def update(
        self,
        current: int,
        total: int,
        message: str,
        *,
        stage: str | None = None,
    ) -> None:
        with self._lock:
            self.current = current
            self.total = total
            self.message = message
            if stage:
                self.stage = stage
                self.step_index = _STAGE_STEP_MAP.get(stage, self.step_index)
            self.updated_at = datetime.now().strftime("%H:%M:%S")

    def update_item(self, item_id: str, stage: str, message: str) -> None:
        with self._lock:
            step_idx = _STAGE_STEP_MAP.get(stage, self.step_index)
            entry = self.item_states.get(item_id)
            if entry is None:
                entry = {
                    "id": item_id,
                    "title": item_id,
                    "stage": stage,
                    "step_index": step_idx,
                    "step_total": self.step_total or 4,
                    "message": message,
                    "slug": "",
                    "error": "",
                }
                self.item_states[item_id] = entry
            else:
                entry["stage"] = stage
                entry["step_index"] = step_idx
                entry["message"] = message
                if stage == "error":
                    entry["error"] = message
            self.stage = stage
            self.step_index = step_idx
            self.message = message
            self.updated_at = datetime.now().strftime("%H:%M:%S")

    def mark_non_error_stage(self, item_ids: list[str], stage: str, message: str) -> None:
        with self._lock:
            step_idx = _STAGE_STEP_MAP.get(stage, self.step_index)
            for iid in item_ids:
                entry = self.item_states.get(iid)
                if entry and entry.get("stage") != "error":
                    entry["stage"] = stage
                    entry["step_index"] = step_idx
                    entry["message"] = message
            self.stage = stage
            self.step_index = step_idx
            self.message = message
            self.updated_at = datetime.now().strftime("%H:%M:%S")

    def finish(self, message: str, results: list[dict[str, Any]] | None = None, *, error: bool = False) -> None:
        with self._lock:
            self.status = "error" if error else "done"
            self.stage = "error" if error else "done"
            if self.step_total:
                self.step_index = self.step_total
            self.message = message
            self.finished_at = time.time()
            if results is not None:
                self.results = results
                for r in results:
                    rid = str(r.get("id") or "")
                    if rid and rid in self.item_states:
                        self.item_states[rid]["stage"] = "done" if r.get("ok") else "error"
                        self.item_states[rid]["step_index"] = self.item_states[rid].get("step_total") or 4
                        self.item_states[rid]["slug"] = str(r.get("slug") or "")
                        self.item_states[rid]["error"] = str(r.get("error") or "")
                        self.item_states[rid]["message"] = "已编译入库" if r.get("ok") else str(r.get("error") or "编译失败")
            self.updated_at = datetime.now().strftime("%H:%M:%S")


def create_studio_server(
    vault_path: Path,
    site_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    trace_limit: int = 120,
    wechat_listen: bool = False,
) -> http.server.ThreadingHTTPServer:
    """Create a local-only HTTP server serving static Studio files plus /api/radar/* endpoints."""
    from llm_wiki.site_builder import build_editorial_site

    vault = vault_path.expanduser().resolve()
    sdir = site_dir.expanduser().resolve()
    job_state = StudioJobState()
    build_lock = threading.Lock()
    stop_event = threading.Event()
    wechat_listener_active = False

    def _rebuild_site() -> None:
        with build_lock:
            build_editorial_site(vault, out_dir=sdir, trace_limit=trace_limit)

    def _auto_push_vault_async() -> None:
        try:
            cfg = load_config(vault)
            if not (cfg.git_sync.enabled and cfg.git_sync.auto_push and (vault / ".git").exists()):
                return
        except Exception:
            return

        def _bg_push() -> None:
            try:
                cfg_now = load_config(vault)
                if cfg_now.git_sync.enabled and cfg_now.git_sync.auto_push:
                    sync_vault_git(vault, cfg_now, pull=False, push=True, scan_drops=False)
            except Exception:
                pass

        threading.Thread(target=_bg_push, daemon=True, name="vault-git-autopush").start()

    git_sync_watcher_active = False
    try:
        init_cfg = load_config(vault)
        if init_cfg.git_sync.enabled and (vault / ".git").exists():
            git_sync_watcher_active = True

            def _on_bg_git_synced(res: Any) -> None:
                if res.ok and (res.pulled_commits > 0 or res.drops_added > 0):
                    _rebuild_site()
                    job_state.finish(res.message)

            threading.Thread(
                target=watch_vault_git_sync,
                args=(vault, lambda: load_config(vault)),
                kwargs={"stop_event": stop_event, "on_synced": _on_bg_git_synced},
                daemon=True,
                name="vault-git-sync-watcher",
            ).start()
    except Exception:
        pass

    if wechat_listen and load_wechat_session(vault) is not None:
        wechat_listener_active = True

        def _bg_wechat_listener() -> None:
            try:
                cfg = load_config(vault)
                listen_wechat_forever(
                    vault,
                    cfg,
                    auto_compile=False,
                    stop_event=stop_event,
                    on_item_processed=lambda it, ok: (
                        _rebuild_site(),
                        job_state.finish(
                            f"微信实时同步：{it.title}" + ("（已自动编译）" if ok else "（已入 Radar 待审）"),
                            results=[{"id": it.id, "title": it.title, "ok": True, "slug": it.ingested_slug}],
                        ),
                    ),
                )
            except Exception:
                pass

        threading.Thread(target=_bg_wechat_listener, daemon=True, name="wechat-clawbot-listener").start()

    class StudioRequestHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(sdir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep terminal output quiet unless debugging
            return

        def _is_origin_allowed(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urlparse(origin)
            return (parsed.hostname or "").lower() in _ALLOWED_ORIGINS_HOSTS

        def end_headers(self) -> None:
            # Prevent browser from caching stale index.html or wiki-data.js after live compiles
            self.send_header("Cache-Control", "no-store, must-revalidate")
            super().end_headers()

        def _send_sse_event(self, event_name: str, payload: dict[str, Any]) -> None:
            raw = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
            self.wfile.write(raw)
            self.wfile.flush()

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length > _MAX_BODY_BYTES:
                raise ValueError("Payload too large")
            if length <= 0:
                return {}
            body = self.rfile.read(length)
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/health":
                cfg = load_config(vault)
                rcfg = load_radar_config(vault)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "interactive": True,
                        "vault_name": cfg.vault.name,
                        "has_gdocs_inbox": bool(rcfg.gdocs_inbox_id.strip()),
                        "has_wechat_session": load_wechat_session(vault) is not None,
                        "wechat_listening": wechat_listener_active,
                        "git_sync_enabled": bool(cfg.git_sync.enabled and (vault / ".git").exists()),
                        "git_sync_watching": git_sync_watcher_active,
                        "job": job_state.snapshot(),
                    },
                )
                return
            if parsed.path == "/api/job":
                self._send_json(200, {"ok": True, "job": job_state.snapshot()})
                return
            if parsed.path == "/api/radar":
                store = RadarStore(vault)
                items = [it.model_dump(mode="json") for it in store.list_items(days=21, status="all")]
                self._send_json(200, {"ok": True, "items": items, "job": job_state.snapshot()})
                return
            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            if not self._is_origin_allowed():
                self._send_json(403, {"ok": False, "error": "Origin not allowed"})
                return

            parsed = urlparse(self.path)
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/radar/dismiss":
                ids = [str(x) for x in (body.get("ids") or []) if str(x).strip()]
                store = RadarStore(vault)
                updated = 0
                for iid in ids:
                    found = store.find_item(iid)
                    if found:
                        d_date, item = found
                        item.status = "dismissed"
                        store.update_item(d_date, item)
                        updated += 1
                _rebuild_site()
                self._send_json(200, {"ok": True, "updated": updated})
                return

            if parsed.path == "/api/radar/restore":
                ids = [str(x) for x in (body.get("ids") or []) if str(x).strip()]
                store = RadarStore(vault)
                updated = 0
                for iid in ids:
                    found = store.find_item(iid)
                    if found:
                        d_date, item = found
                        if item.status != "ingested":
                            item.status = "pending"
                            store.update_item(d_date, item)
                            updated += 1
                _rebuild_site()
                self._send_json(200, {"ok": True, "updated": updated})
                return

            if parsed.path == "/api/radar/fetch":
                if not job_state.try_start("fetch", "正在抓取各信源并由 LLM 评估排序…"):
                    self._send_json(409, {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()})
                    return
                use_llm = bool(body.get("use_llm", True))

                def _run_fetch() -> None:
                    try:
                        cfg = load_config(vault)
                        res = fetch_daily_radar(vault, cfg, use_llm=use_llm)
                        _rebuild_site()
                        ok_src = sum(1 for s in res.source_stats if s.ok)
                        job_state.finish(
                            f"抓取完成：新增 {len(res.new_items)} 条候选（成功信源 {ok_src}/{len(res.source_stats)}）"
                        )
                    except Exception as exc:
                        job_state.finish(f"抓取失败：{exc}", error=True)

                threading.Thread(target=_run_fetch, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/radar/promote":
                ids = list(dict.fromkeys(str(x).strip() for x in (body.get("ids") or []) if str(x).strip()))
                if not ids:
                    self._send_json(400, {"ok": False, "error": "No item IDs provided"})
                    return
                rstore = RadarStore(vault)
                item_titles: dict[str, str] = {}
                for iid in ids:
                    found = rstore.find_item(iid)
                    if found:
                        item_titles[iid] = found[1].title
                first_title = item_titles.get(ids[0], ids[0])
                start_msg = (
                    f"准备编译：{first_title[:48]}"
                    if len(ids) == 1
                    else f"准备批量编译 {len(ids)} 条选中内容…"
                )
                if not job_state.try_start(
                    "promote",
                    start_msg,
                    total=len(ids),
                    item_ids=ids,
                    item_titles=item_titles,
                    step_total=4,
                    stage="fetching",
                ):
                    self._send_json(409, {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()})
                    return

                def _run_promote() -> None:
                    try:
                        cfg = load_config(vault)
                        outcomes = promote_radar_items(
                            vault,
                            cfg,
                            ids,
                            progress_cb=lambda cur, tot, msg: job_state.update(cur, tot, msg),
                            item_stage_cb=lambda iid, stg, msg: job_state.update_item(iid, stg, msg),
                        )
                        job_state.mark_non_error_stage(ids, "indexing", "正在同步站点数据与搜索索引…")
                        _rebuild_site()
                        ok_cnt = sum(1 for o in outcomes if o.ok)
                        fail_cnt = len(outcomes) - ok_cnt
                        results_json = [
                            {
                                "id": o.item_id,
                                "title": o.title,
                                "ok": o.ok,
                                "slug": o.ingested_slug,
                                "error": o.error,
                            }
                            for o in outcomes
                        ]
                        msg = f"编译完成：成功 {ok_cnt} 条" + (f"，失败 {fail_cnt} 条" if fail_cnt else "")
                        job_state.finish(msg, results=results_json, error=(ok_cnt == 0 and fail_cnt > 0))
                        if ok_cnt > 0:
                            _auto_push_vault_async()
                    except Exception as exc:
                        job_state.finish(f"编译出错：{exc}", error=True)

                threading.Thread(target=_run_promote, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/inbox/add":
                text = str(body.get("text") or body.get("url") or "").strip()
                title = str(body.get("title") or "").strip()
                compile_now = bool(body.get("compile_now", False))
                if not text:
                    self._send_json(400, {"ok": False, "error": "Empty text/URL"})
                    return
                if not job_state.try_start("inbox", "正在溯源一手源头并入队…", total=1):
                    self._send_json(409, {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()})
                    return

                def _run_inbox() -> None:
                    try:
                        cfg = load_config(vault)
                        item, outcome = stage_inbox_item(
                            vault,
                            cfg,
                            text_or_url=text,
                            title=title,
                            origin="inbox",
                            compile_now=compile_now,
                        )
                        _rebuild_site()
                        if compile_now and outcome and outcome.ok:
                            job_state.finish(
                                f"已溯源并编译入库：{item.title}",
                                results=[{"id": item.id, "title": item.title, "ok": True, "slug": outcome.ingested_slug}],
                            )
                        else:
                            job_state.finish(
                                f"已溯源加入候选池：{item.title}",
                                results=[{"id": item.id, "title": item.title, "ok": True, "slug": item.ingested_slug}],
                            )
                    except Exception as exc:
                        job_state.finish(f"投喂处理失败：{exc}", error=True)

                threading.Thread(target=_run_inbox, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/inbox/pull-gdoc":
                doc_url = str(body.get("doc_url") or body.get("doc_id") or "").strip()
                compile_now = bool(body.get("compile_now", False))
                if not job_state.try_start("gdocs", "正在拉取 Google 文档收件箱并溯源一手链接…", total=1):
                    self._send_json(
                        409,
                        {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()},
                    )
                    return

                def _run_pull_gdoc() -> None:
                    try:
                        cfg = load_config(vault)
                        _, added, skipped = pull_gdocs_inbox(
                            vault,
                            cfg,
                            doc_url_or_id=doc_url,
                            save_to_config=bool(doc_url),
                            compile_now=compile_now,
                        )
                        _rebuild_site()
                        job_state.finish(
                            f"Google 文档同步完成：新增 {len(added)} 条待审（跳过已同步 {skipped} 条）",
                            results=[
                                {"id": it.id, "title": it.title, "ok": True, "slug": it.ingested_slug}
                                for it in added
                            ],
                        )
                    except Exception as exc:
                        job_state.finish(f"Google 文档同步失败：{exc}", error=True)

                threading.Thread(target=_run_pull_gdoc, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/inbox/pull-wechat":
                if wechat_listener_active:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "already_listening": True,
                            "job": {
                                **job_state.snapshot(),
                                "status": "done",
                                "message": "微信实时监听运行中：手机转发后几秒内自动同步并回复，无需手动拉取。",
                            },
                        },
                    )
                    return
                compile_now = bool(body.get("compile_now", False))
                if not job_state.try_start("wechat", "正在拉取微信 ClawBot 转发消息（含截图 deepseek-flash 识图）…", total=1):
                    self._send_json(
                        409,
                        {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()},
                    )
                    return

                def _run_pull_wechat() -> None:
                    try:
                        cfg = load_config(vault)
                        w_sum = sync_wechat_messages(vault, cfg, auto_compile=compile_now, send_reply=True)
                        _rebuild_site()
                        msg = f"微信同步完成：新增 {len(w_sum.queued_items)} 条待审（跳过重复 {w_sum.skipped_duplicates} 条）"
                        if w_sum.errors:
                            msg += f"，{len(w_sum.errors)} 条出错"
                        job_state.finish(
                            msg,
                            results=[
                                {"id": it.id, "title": it.title, "ok": True, "slug": it.ingested_slug}
                                for it in w_sum.queued_items
                            ],
                            error=bool(w_sum.errors and not w_sum.queued_items),
                        )
                    except Exception as exc:
                        job_state.finish(f"微信同步失败：{exc}", error=True)

                threading.Thread(target=_run_pull_wechat, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/concept/author":
                topic = str(body.get("topic") or body.get("title") or "").strip()
                slug_arg = str(body.get("slug") or "").strip() or None
                domain_arg = str(body.get("domain") or "").strip() or None
                notes_arg = str(body.get("notes") or "").strip()
                if not topic and not slug_arg:
                    self._send_json(400, {"ok": False, "error": "Missing concept topic or slug"})
                    return
                label = topic or slug_arg or "concept"
                if not job_state.try_start("concept", f"正在精写概念百科：{label}…", total=1):
                    self._send_json(
                        409,
                        {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()},
                    )
                    return

                def _run_concept_author() -> None:
                    try:
                        cfg = load_config(vault)
                        res = author_concept_page(
                            vault,
                            cfg,
                            topic or (slug_arg or ""),
                            slug=slug_arg,
                            domain=domain_arg,
                            notes=notes_arg,
                        )
                        _rebuild_site()
                        verb = "百科重写完成" if res.rewritten else "概念百科已生成"
                        job_state.finish(
                            f"{verb}：{res.title}",
                            results=[{"id": res.slug, "title": res.title, "ok": True, "slug": res.slug}],
                        )
                        _auto_push_vault_async()
                    except Exception as exc:
                        job_state.finish(f"概念生成失败：{exc}", error=True)

                threading.Thread(target=_run_concept_author, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            if parsed.path == "/api/ask":
                question = str(body.get("question") or "").strip()
                if not question:
                    self._send_json(400, {"ok": False, "error": "Empty question"})
                    return
                mode_arg = str(body.get("mode") or "").strip().lower()
                if mode_arg not in {"agent", "fast"}:
                    mode_arg = "fast" if body.get("fast") is True else "agent"
                domain_arg = str(body.get("domain") or "").strip() or None
                focus_slug = str(body.get("focus_slug") or "").strip() or None
                raw_history = body.get("history")
                history = [m for m in raw_history if isinstance(m, dict)] if isinstance(raw_history, list) else None

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store, must-revalidate")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()

                t0 = time.perf_counter()
                try:
                    cfg = load_config(vault)

                    def _on_retrieved(pages: list[Any], route_mode: str, intent: str) -> None:
                        self._send_sse_event(
                            "retrieved",
                            {
                                "route_mode": route_mode,
                                "intent": intent,
                                "retrieval_ms": int((time.perf_counter() - t0) * 1000),
                                "pages": [
                                    {
                                        "slug": p.slug,
                                        "title": p.frontmatter.title,
                                        "type": p.frontmatter.type,
                                        "domain": p.frontmatter.domain or "general",
                                        "status": p.frontmatter.status,
                                    }
                                    for p in pages
                                ],
                            },
                        )

                    def _on_step(step_info: dict[str, Any]) -> None:
                        self._send_sse_event("step", step_info)

                    def _on_chunk(delta: str) -> None:
                        if delta:
                            self._send_sse_event("chunk", {"delta": delta})

                    if mode_arg == "agent":
                        qres = answer_query_agentic(
                            vault,
                            cfg,
                            question,
                            domain=domain_arg,
                            focus_slug=focus_slug,
                            history=history,
                            on_step=_on_step,
                            on_retrieved=_on_retrieved,
                            on_chunk=_on_chunk,
                        )
                    else:
                        qres = answer_query(
                            vault,
                            cfg,
                            question,
                            fast=True,
                            stream=True,
                            domain=domain_arg,
                            focus_slug=focus_slug,
                            history=history,
                            on_retrieved=_on_retrieved,
                            on_chunk=_on_chunk,
                        )

                    self._send_sse_event(
                        "done",
                        {
                            "answer": qres.answer,
                            "route_mode": qres.route_mode,
                            "intent": qres.intent,
                            "latency_ms": int((time.perf_counter() - t0) * 1000),
                            "est_cost_cny": qres.est_cost_cny,
                            "trace_id": qres.trace_id,
                            "usage": {
                                "prompt_tokens": qres.usage.prompt_tokens,
                                "cache_hit_tokens": qres.usage.cache_hit_tokens,
                                "completion_tokens": qres.usage.completion_tokens,
                                "total_tokens": qres.usage.total_tokens,
                            },
                            "pages": [
                                {
                                    "slug": p.slug,
                                    "title": p.frontmatter.title,
                                    "type": p.frontmatter.type,
                                    "domain": p.frontmatter.domain or "general",
                                    "status": p.frontmatter.status,
                                }
                                for p in qres.pages_used
                            ],
                        },
                    )
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    try:
                        self._send_sse_event("error", {"error": str(exc)})
                    except Exception:
                        pass
                return

            if parsed.path == "/api/ask/save":
                question = str(body.get("question") or "").strip()
                answer = str(body.get("answer") or "").strip()
                page_slugs = [str(x).strip() for x in (body.get("page_slugs") or []) if str(x).strip()]
                domain_arg = str(body.get("domain") or "").strip() or None
                trace_id = str(body.get("trace_id") or "").strip()
                if not question or not answer:
                    self._send_json(400, {"ok": False, "error": "Missing question or answer"})
                    return
                try:
                    cfg = load_config(vault)
                    slug, rel_path = save_query_answer(
                        vault,
                        cfg,
                        question,
                        answer,
                        page_slugs,
                        domain=domain_arg,
                        trace_id=trace_id,
                    )
                    _rebuild_site()
                    _auto_push_vault_async()
                    self._send_json(200, {"ok": True, "slug": slug, "rel_path": rel_path})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/concept/archive":
                slug_arg = str(body.get("slug") or "").strip()
                merge_into = str(body.get("merge_into") or "").strip() or None
                if not slug_arg:
                    self._send_json(400, {"ok": False, "error": "Missing concept slug"})
                    return
                try:
                    res = archive_or_merge_concept(vault, slug_arg, merge_into=merge_into)
                    _rebuild_site()
                    _auto_push_vault_async()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "removed_slug": res.removed_slug,
                            "merged_into": res.merged_into,
                            "rewritten_count": len(res.rewritten_files),
                        },
                    )
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/sync/git":
                if not job_state.try_start("git_sync", "正在与私有 GitHub 双向同步（拉取 inbox/drops 并推送最新 Wiki）…", total=1):
                    self._send_json(
                        409,
                        {"ok": False, "error": "Another task is already running", "job": job_state.snapshot()},
                    )
                    return

                def _run_git_sync() -> None:
                    try:
                        cfg_now = load_config(vault)
                        res = sync_vault_git(vault, cfg_now, pull=True, push=True, scan_drops=True)
                        if res.ok:
                            if res.pulled_commits > 0 or res.drops_added > 0:
                                _rebuild_site()
                            job_state.finish(res.message)
                        else:
                            job_state.finish(f"GitHub 同步失败：{res.error}", error=True)
                    except Exception as exc:
                        job_state.finish(f"GitHub 同步出错：{exc}", error=True)

                threading.Thread(target=_run_git_sync, daemon=True).start()
                self._send_json(202, {"ok": True, "job": job_state.snapshot()})
                return

            self._send_json(404, {"ok": False, "error": "Unknown API endpoint"})

    httpd = http.server.ThreadingHTTPServer((host, port), StudioRequestHandler)
    orig_close = httpd.server_close

    def _close_with_stop() -> None:
        stop_event.set()
        orig_close()

    httpd.server_close = _close_with_stop  # type: ignore[method-assign]
    return httpd
