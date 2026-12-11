"""Lightweight local-only interactive HTTP server for Editorial Research Studio."""

from __future__ import annotations

import http.server
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from llm_wiki.config import load_config
from llm_wiki.inbox import promote_radar_items, pull_gdocs_inbox, stage_inbox_item
from llm_wiki.radar import RadarStore, fetch_daily_radar, load_radar_config
from llm_wiki.wechat import listen_wechat_forever, load_wechat_session, sync_wechat_messages

_MAX_BODY_BYTES = 2 * 1024 * 1024
_ALLOWED_ORIGINS_HOSTS = {"127.0.0.1", "localhost", "::1"}


class StudioJobState:
    """Thread-safe tracker for serialized background fetch/compile jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.status: str = "idle"  # idle | running | done | error
        self.kind: str = ""
        self.message: str = ""
        self.current: int = 0
        self.total: int = 0
        self.results: list[dict[str, Any]] = []
        self.updated_at: str = ""

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "kind": self.kind,
                "message": self.message,
                "current": self.current,
                "total": self.total,
                "results": list(self.results),
                "updated_at": self.updated_at,
            }

    def try_start(self, kind: str, message: str, total: int = 0) -> bool:
        with self._lock:
            if self.status == "running":
                return False
            self.status = "running"
            self.kind = kind
            self.message = message
            self.current = 0
            self.total = total
            self.results = []
            self.updated_at = datetime.now().strftime("%H:%M:%S")
            return True

    def update(self, current: int, total: int, message: str) -> None:
        with self._lock:
            self.current = current
            self.total = total
            self.message = message
            self.updated_at = datetime.now().strftime("%H:%M:%S")

    def finish(self, message: str, results: list[dict[str, Any]] | None = None, *, error: bool = False) -> None:
        with self._lock:
            self.status = "error" if error else "done"
            self.message = message
            if results is not None:
                self.results = results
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

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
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
                ids = [str(x) for x in (body.get("ids") or []) if str(x).strip()]
                if not ids:
                    self._send_json(400, {"ok": False, "error": "No item IDs provided"})
                    return
                if not job_state.try_start("promote", f"准备编译 {len(ids)} 条选中内容…", total=len(ids)):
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
                        )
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

            self._send_json(404, {"ok": False, "error": "Unknown API endpoint"})

    httpd = http.server.ThreadingHTTPServer((host, port), StudioRequestHandler)
    orig_close = httpd.server_close

    def _close_with_stop() -> None:
        stop_event.set()
        orig_close()

    httpd.server_close = _close_with_stop  # type: ignore[method-assign]
    return httpd
