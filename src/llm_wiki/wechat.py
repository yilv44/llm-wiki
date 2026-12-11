"""Native WeChat ClawBot (official Tencent iLink Bot API) integration for llm-wiki.

Supports:
- One-time QR login (`get_bot_qrcode` + `get_qrcode_status`) with local session stored under `<vault>/.wiki/`.
- Long-polling / single-shot sync (`getupdates`) using `get_updates_buf` cursor so offline messages are never lost.
- CDN media download + AES-128-ECB decryption for forwarded screenshots/images (`novac2c.cdn.weixin.qq.com`).
- Multimodal screenshot analysis via `deepseek-flash` (reusing existing DeepSeek API key) + primary-source resolution.
- Direct WeChat reply confirmations (`sendmessage`) using inbound `context_token`.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx
import segno
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from pydantic import BaseModel, Field

from llm_wiki.config import WikiConfig
from llm_wiki.inbox import stage_inbox_item
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.radar import RadarItem
from llm_wiki.vision import analyze_image_with_vision, detect_image_mime

DEFAULT_ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
CHANNEL_VERSION = "2.4.10"
ILINK_APP_ID = "bot"
ILINK_CLIENT_VERSION = str((2 << 16) | (4 << 8) | 10)  # 0x0002040A = 132106
ILINK_BOT_AGENT = "llm-wiki/0.1.0"

_COMPILE_DIRECTIVE_RE = re.compile(r"(?:#编译|#直接编译|#compile|/compile)\b", re.I)


class WeChatSession(BaseModel):
    bot_token: str
    ilink_bot_id: str = ""
    ilink_user_id: str = ""
    baseurl: str = DEFAULT_ILINK_BASE_URL
    get_updates_buf: str = ""
    allowed_user_ids: list[str] = Field(default_factory=list)
    seen_message_ids: list[str] = Field(default_factory=list)
    updated_at: str = ""


@dataclass
class ParsedWeChatMessage:
    message_id: str
    from_user_id: str
    context_token: str
    text: str = ""
    title_hint: str = ""
    compile_now: bool = False
    image_media: list[dict[str, str]] = field(default_factory=list)
    raw_msg: dict[str, Any] = field(default_factory=dict)


@dataclass
class WeChatSyncSummary:
    fetched_messages: int = 0
    queued_items: list[RadarItem] = field(default_factory=list)
    compiled_count: int = 0
    skipped_duplicates: int = 0
    errors: list[str] = field(default_factory=list)


def session_file_path(vault_path: Path) -> Path:
    return vault_path.expanduser().resolve() / ".wiki" / "wechat_session.json"


def load_wechat_session(vault_path: Path) -> WeChatSession | None:
    p = session_file_path(vault_path)
    if not p.is_file():
        return None
    try:
        return WeChatSession.model_validate_json(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_wechat_session(vault_path: Path, session: WeChatSession) -> Path:
    p = session_file_path(vault_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    session.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # Keep bounded dedup ring buffer
    if len(session.seen_message_ids) > 500:
        session.seen_message_ids = session.seen_message_ids[-500:]
    p.write_text(session.model_dump_json(indent=2), encoding="utf-8")
    return p


def _make_wechat_uin() -> str:
    val = str(random.randint(1, 2**32 - 1))
    return base64.b64encode(val.encode("utf-8")).decode("ascii")


def parse_wechat_aes_key(raw_key: str) -> bytes:
    """Decode WeChat iLink AES-128 key from hex (32 chars), raw base64 (16 bytes), or base64-of-hex."""
    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("Empty AES key")

    # Case 1: 32-char hexadecimal string -> 16 raw bytes
    if len(cleaned) == 32 and re.fullmatch(r"[0-9a-fA-F]{32}", cleaned):
        return bytes.fromhex(cleaned)

    # Case 2: Base64-encoded key
    padded = cleaned + ("=" * ((4 - len(cleaned) % 4) % 4))
    decoded = base64.b64decode(padded)
    if len(decoded) == 16:
        return decoded
    # Case 3: Base64 wrapping a 32-char ASCII hex string
    if len(decoded) == 32:
        try:
            as_text = decoded.decode("ascii")
            if re.fullmatch(r"[0-9a-fA-F]{32}", as_text):
                return bytes.fromhex(as_text)
        except UnicodeDecodeError:
            pass
    raise ValueError(f"Unsupported AES key format (decoded len={len(decoded)})")


def _looks_like_plaintext_image(data: bytes) -> bool:
    return (
        data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


def decrypt_wechat_media(ciphertext: bytes, aes_key_str: str) -> bytes:
    """Decrypt WeChat CDN C2C media bytes using AES-128-ECB + PKCS7 unpadding (or passthrough plaintext)."""
    if not ciphertext:
        return ciphertext
    if _looks_like_plaintext_image(ciphertext) or not aes_key_str.strip():
        return ciphertext

    key = parse_wechat_aes_key(aes_key_str)
    cipher = Cipher(algorithms.AES(key), modes.ECB())
    decryptor = cipher.decryptor()
    padded_plain = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(padded_plain) + unpadder.finalize()
    except ValueError:
        # Some payloads might already be unpadded or valid image header without standard PKCS7
        if _looks_like_plaintext_image(padded_plain):
            return padded_plain
        raise


def build_cdn_download_url(encrypt_query_param: str, cdn_base: str = DEFAULT_CDN_BASE_URL) -> str:
    return f"{cdn_base.rstrip('/')}/download?encrypted_query_param={quote(encrypt_query_param, safe='')}"


def render_qr_login_assets(vault_path: Path, qrcode_url: str) -> tuple[Path, Path]:
    """Generate 100% offline QR PNG and inline-SVG HTML under <vault>/.wiki/ for phone scanning."""
    wiki_meta_dir = vault_path.expanduser().resolve() / ".wiki"
    wiki_meta_dir.mkdir(parents=True, exist_ok=True)
    png_path = wiki_meta_dir / "wechat_qr_login.png"
    html_path = wiki_meta_dir / "wechat_qr_login.html"

    qr = segno.make(qrcode_url, error="m")
    qr.save(str(png_path), scale=10, border=4, dark="#111111", light="#ffffff")
    inline_svg = qr.svg_inline(scale=6, border=3, dark="#111111", light="#ffffff")

    safe_url_html = html.escape(qrcode_url)
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>扫码绑定微信 ClawBot · llm-wiki</title>
<style>
  body {{
    margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: #FAF8F4; color: #1C1917;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", sans-serif;
  }}
  .card {{
    background: #FFFFFF; border: 1px solid #E5DFD3; border-radius: 16px;
    padding: 32px 36px; text-align: center; max-width: 440px;
    box-shadow: 0 12px 32px rgba(28,25,23,0.08);
  }}
  h1 {{ margin: 0 0 8px; font-size: 20px; }}
  p {{ margin: 0 0 20px; color: #57534E; font-size: 13.5px; line-height: 1.6; }}
  #qr-box {{
    display: inline-flex; align-items: center; justify-content: center;
    padding: 14px; background: #fff; border: 1px solid #EFEAE0; border-radius: 12px;
  }}
  #qr-box svg {{ width: 260px; height: 260px; }}
  .url-box {{
    margin-top: 16px; font-size: 11px; color: #78716C; word-break: break-all;
    background: #F4F1EA; padding: 8px 10px; border-radius: 8px;
  }}
</style>
</head>
<body>
<div class="card">
  <h1>绑定微信 ClawBot</h1>
  <p>打开手机微信 <strong>「我 → 设置 → 插件 → 微信 ClawBot → 开始扫一扫」</strong>（或直接微信扫一扫），扫描下方二维码并点击确认：</p>
  <div id="qr-box">{inline_svg}</div>
  <div class="url-box">{safe_url_html}</div>
</div>
</body>
</html>
"""
    html_path.write_text(doc, encoding="utf-8")
    return png_path, html_path


def render_qr_login_html(vault_path: Path, qrcode_url: str) -> Path:
    """Backwards-compatible helper returning the offline HTML QR page path."""
    _, html_path = render_qr_login_assets(vault_path, qrcode_url)
    return html_path


class WeChatILinkClient:
    """Minimal pure-Python client for Tencent's official WeChat iLink Bot API."""

    def __init__(self, base_url: str = DEFAULT_ILINK_BASE_URL, bot_token: str = "") -> None:
        self.base_url = (base_url or DEFAULT_ILINK_BASE_URL).rstrip("/")
        self.bot_token = bot_token

    def _common_headers(self) -> dict[str, str]:
        return {
            "iLink-App-Id": ILINK_APP_ID,
            "iLink-App-ClientVersion": ILINK_CLIENT_VERSION,
        }

    def _auth_headers(self, *, include_token: bool = True) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "X-WECHAT-UIN": _make_wechat_uin(),
            **self._common_headers(),
        }
        if include_token and self.bot_token.strip():
            headers["Authorization"] = f"Bearer {self.bot_token.strip()}"
        return headers

    def _base_info(self) -> dict[str, str]:
        return {
            "channel_version": CHANNEL_VERSION,
            "bot_agent": ILINK_BOT_AGENT,
        }

    def request_login_qr(self, local_tokens: list[str] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.post(
                f"{self.base_url}/ilink/bot/get_bot_qrcode",
                params={"bot_type": "3"},
                headers=self._auth_headers(include_token=False),
                json={"local_token_list": local_tokens or []},
            )
            resp.raise_for_status()
            return resp.json()

    def poll_login_status(
        self,
        qrcode_token: str,
        *,
        verify_code: str = "",
        base_url: str | None = None,
        timeout: float = 40.0,
    ) -> dict[str, Any]:
        target_base = (base_url or self.base_url).rstrip("/")
        params: dict[str, str] = {"qrcode": qrcode_token}
        if verify_code.strip():
            params["verify_code"] = verify_code.strip()
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.get(
                f"{target_base}/ilink/bot/get_qrcode_status",
                params=params,
                headers=self._common_headers(),
            )
            resp.raise_for_status()
            return resp.json()

    def get_updates(self, get_updates_buf: str = "", *, timeout: float = 40.0) -> dict[str, Any]:
        payload = {
            "get_updates_buf": get_updates_buf,
            "base_info": self._base_info(),
        }
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.post(
                f"{self.base_url}/ilink/bot/getupdates",
                headers=self._auth_headers(),
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()

    def send_text(self, to_user_id: str, context_token: str, text: str, *, timeout: float = 15.0) -> dict[str, Any]:
        payload = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                "client_id": f"llmwiki-{uuid.uuid4().hex[:16]}",
                "message_type": 2,
                "message_state": 2,
                "context_token": context_token,
                "item_list": [
                    {
                        "type": 1,
                        "text_item": {"text": text},
                    }
                ],
            },
            "base_info": self._base_info(),
        }
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.post(
                f"{self.base_url}/ilink/bot/sendmessage",
                headers=self._auth_headers(),
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()

    def download_media(self, media_info: dict[str, str], *, timeout: float = 25.0) -> bytes:
        url = (media_info.get("full_url") or "").strip()
        if not url and media_info.get("encrypt_query_param"):
            url = build_cdn_download_url(media_info["encrypt_query_param"])
        if not url:
            raise ValueError("Missing media download URL / encrypt_query_param")
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.get(url)
            resp.raise_for_status()
            raw = resp.content
        return decrypt_wechat_media(raw, media_info.get("aes_key", ""))


def _extract_image_media_from_item(item: dict[str, Any]) -> dict[str, str] | None:
    img = item.get("image_item")
    if not isinstance(img, dict):
        return None
    media = img.get("media") if isinstance(img.get("media"), dict) else {}
    aes_key = str(img.get("aeskey") or media.get("aes_key") or "").strip()
    eqp = str(media.get("encrypt_query_param") or img.get("encrypt_query_param") or "").strip()
    full_url = str(media.get("full_url") or img.get("url") or "").strip()
    if not (eqp or full_url):
        return None
    return {
        "encrypt_query_param": eqp,
        "full_url": full_url,
        "aes_key": aes_key,
    }


def parse_ilink_message(msg: dict[str, Any]) -> ParsedWeChatMessage | None:
    """Parse one raw iLink `msgs[]` entry into normalized text, title hints, and image pointers."""
    # Only process inbound user messages (message_type == 1 or missing); skip bot echoes (message_type == 2)
    mtype = msg.get("message_type")
    if mtype == 2:
        return None

    from_user = str(msg.get("from_user_id") or "").strip()
    ctx_token = str(msg.get("context_token") or "").strip()
    raw_id = str(msg.get("message_id") or msg.get("seq") or msg.get("client_id") or "").strip()
    if not raw_id:
        raw_id = hashlib.sha256(json.dumps(msg, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    text_parts: list[str] = []
    title_hint = ""
    images: list[dict[str, str]] = []

    # Support top-level fallback payload (in case of simplified payloads)
    if isinstance(msg.get("text_payload"), dict) and msg["text_payload"].get("text"):
        text_parts.append(str(msg["text_payload"]["text"]).strip())

    def _visit_item(item: dict[str, Any]) -> None:
        nonlocal title_hint
        if not isinstance(item, dict):
            return
        itype = item.get("type")

        # Text item (type == 1)
        t_item = item.get("text_item")
        if isinstance(t_item, dict) and t_item.get("text"):
            text_parts.append(str(t_item["text"]).strip())

        # Voice transcription (type == 3)
        v_item = item.get("voice_item")
        if isinstance(v_item, dict) and v_item.get("text"):
            text_parts.append(str(v_item["text"]).strip())

        # Image item (type == 2)
        img_info = _extract_image_media_from_item(item)
        if img_info:
            images.append(img_info)

        # File item (type == 4)
        f_item = item.get("file_item")
        if isinstance(f_item, dict):
            fname = str(f_item.get("file_name") or "").strip()
            if fname:
                text_parts.append(f"[文件: {fname}]")
                if not title_hint:
                    title_hint = fname

        # Link / appmsg / card fallback keys if present
        for card_key in ("link_item", "url_item", "article_item", "appmsg_item"):
            card = item.get(card_key)
            if isinstance(card, dict):
                ctitle = str(card.get("title") or "").strip()
                curl = str(card.get("url") or card.get("link") or "").strip()
                cdesc = str(card.get("digest") or card.get("desc") or card.get("description") or "").strip()
                if ctitle and not title_hint:
                    title_hint = ctitle
                piece = "\n".join(x for x in [ctitle, curl, cdesc] if x)
                if piece:
                    text_parts.append(piece)

        # Quoted / forwarded ref_msg (WeChat often nests forwarded article cards or screenshots here)
        ref = item.get("ref_msg")
        if isinstance(ref, dict):
            rtitle = str(ref.get("title") or "").strip()
            if rtitle:
                if not title_hint:
                    title_hint = rtitle
                text_parts.append(f"[引用/转发标题] {rtitle}")
            if isinstance(ref.get("message_item"), dict):
                _visit_item(ref["message_item"])
            elif isinstance(ref.get("item_list"), list):
                for sub in ref["item_list"]:
                    _visit_item(sub)

        # Avoid unused variable lint
        _ = itype

    for it in msg.get("item_list") or []:
        _visit_item(it)

    combined_text = "\n\n".join(p for p in text_parts if p).strip()
    compile_now = bool(_COMPILE_DIRECTIVE_RE.search(combined_text))
    cleaned_text = _COMPILE_DIRECTIVE_RE.sub("", combined_text).strip()

    if not cleaned_text and not images:
        return None

    return ParsedWeChatMessage(
        message_id=raw_id,
        from_user_id=from_user,
        context_token=ctx_token,
        text=cleaned_text,
        title_hint=title_hint,
        compile_now=compile_now,
        image_media=images,
        raw_msg=msg,
    )


def _log_raw_wechat_msg(vault_path: Path, msg: dict[str, Any]) -> None:
    """Keep a tiny local diagnostic trail of recent inbound message envelopes (without tokens)."""
    log_path = vault_path / ".wiki" / "wechat_recent_msgs.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    sanitized = {k: v for k, v in msg.items() if k != "context_token"}
    sanitized["_received_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(sanitized, ensure_ascii=False) + "\n")


def process_parsed_wechat_message(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    parsed: ParsedWeChatMessage,
    *,
    client: WeChatILinkClient | None = None,
    auto_compile: bool = False,
    send_reply: bool = True,
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
    vision_analyzer: Callable[[Path, str], str] | None = None,
) -> tuple[RadarItem, bool]:
    """Process one parsed WeChat message (text, link, forwarded card, or screenshot) into Radar/Inbox."""
    vault = vault_path.expanduser().resolve()
    parts: list[str] = []
    if parsed.text:
        parts.append(parsed.text)

    saved_images: list[Path] = []
    if parsed.image_media and client is not None:
        img_dir = vault / "raw" / "inbox" / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        for idx, media in enumerate(parsed.image_media, start=1):
            img_bytes = client.download_media(media)
            _, ext = detect_image_mime(img_bytes)
            img_path = img_dir / f"{date.today().isoformat()}-{parsed.message_id}-{idx}{ext}"
            img_path.write_bytes(img_bytes)
            saved_images.append(img_path)

            if vision_analyzer is not None:
                vision_md = vision_analyzer(img_path, parsed.text)
            else:
                vres = analyze_image_with_vision(
                    img_path,
                    wiki_cfg,
                    caption=parsed.text,
                    vault_path=vault,
                )
                vision_md = vres.extracted_markdown
            if vision_md:
                parts.append(f"## 微信截图解析 ({img_path.name})\n\n{vision_md}")

    combined_input = "\n\n".join(p for p in parts if p).strip()
    should_compile = auto_compile or parsed.compile_now
    item, outcome = stage_inbox_item(
        vault,
        wiki_cfg,
        text_or_url=combined_input,
        title=parsed.title_hint,
        origin="chat",
        source_name="微信 ClawBot" + (" · 截图" if saved_images else ""),
        compile_now=should_compile,
        use_llm=use_llm,
        llm_client=llm_client,
    )

    compiled_ok = bool(outcome and outcome.ok)
    if send_reply and client is not None and parsed.from_user_id and parsed.context_token:
        lines = []
        if compiled_ok and outcome:
            lines.append(f"✅ 已自动溯源并编译入库：{item.title}")
            lines.append(f"页面：{outcome.ingested_page}")
        else:
            lines.append(f"✅ 已收录至 Radar 待审队列：{item.title}")
            lines.append(f"条目 ID：{item.id}（发送时附带 #编译 可直接编译入库）")
        if item.primary_url:
            lines.append(f"一手源头：{item.primary_url}")
        if item.summary_zh:
            lines.append(f"摘要：{item.summary_zh[:160]}")
        try:
            client.send_text(parsed.from_user_id, parsed.context_token, "\n".join(lines))
        except Exception:
            pass

    return item, compiled_ok


def sync_wechat_messages(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    auto_compile: bool = False,
    send_reply: bool = True,
    use_llm: bool = True,
    poll_timeout: float = 8.0,
    max_rounds: int = 3,
    client: WeChatILinkClient | None = None,
    llm_client: BaseLLMClient | None = None,
) -> WeChatSyncSummary:
    """Drain currently available/offline WeChat ClawBot messages in a bounded non-blocking sync."""
    vault = vault_path.expanduser().resolve()
    session = load_wechat_session(vault)
    if session is None or not session.bot_token:
        raise RuntimeError("WeChat ClawBot not logged in yet. Run `uv run wiki wechat login` first.")

    ilink = client or WeChatILinkClient(base_url=session.baseurl, bot_token=session.bot_token)
    summary = WeChatSyncSummary()
    seen_set = set(session.seen_message_ids)

    for _ in range(max(1, max_rounds)):
        try:
            resp = ilink.get_updates(session.get_updates_buf, timeout=poll_timeout)
        except httpx.TimeoutException:
            # Normal when no new messages are queued
            break

        ret = resp.get("ret", 0)
        if ret != 0:
            raise RuntimeError(f"WeChat iLink getupdates error (ret={ret}): {resp}")

        new_buf = resp.get("get_updates_buf")
        if isinstance(new_buf, str) and new_buf:
            session.get_updates_buf = new_buf

        msgs = resp.get("msgs") or []
        if not msgs:
            break

        for raw_msg in msgs:
            _log_raw_wechat_msg(vault, raw_msg)
            parsed = parse_ilink_message(raw_msg)
            if parsed is None:
                continue

            # Auto-pin first allowed sender for personal single-user safety
            if not session.allowed_user_ids and parsed.from_user_id:
                session.allowed_user_ids.append(parsed.from_user_id)
            elif session.allowed_user_ids and parsed.from_user_id not in session.allowed_user_ids:
                continue

            if parsed.message_id in seen_set:
                summary.skipped_duplicates += 1
                continue

            summary.fetched_messages += 1
            try:
                item, compiled_ok = process_parsed_wechat_message(
                    vault,
                    wiki_cfg,
                    parsed,
                    client=ilink,
                    auto_compile=auto_compile,
                    send_reply=send_reply,
                    use_llm=use_llm,
                    llm_client=llm_client,
                )
                summary.queued_items.append(item)
                if compiled_ok:
                    summary.compiled_count += 1
                seen_set.add(parsed.message_id)
                session.seen_message_ids.append(parsed.message_id)
            except Exception as exc:
                summary.errors.append(f"{parsed.message_id}: {exc}")

        save_wechat_session(vault, session)
        # Shorten subsequent drain timeout so we don't block once backlog is cleared
        poll_timeout = 3.0

    save_wechat_session(vault, session)
    return summary


def listen_wechat_forever(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    auto_compile: bool = False,
    stop_event: threading.Event | None = None,
    on_event: Callable[[str], None] | None = None,
    on_item_processed: Callable[[RadarItem, bool], None] | None = None,
) -> None:
    """Continuously long-poll WeChat ClawBot for real-time forwarding and instant replies."""
    vault = vault_path.expanduser().resolve()
    session = load_wechat_session(vault)
    if session is None or not session.bot_token:
        raise RuntimeError("WeChat ClawBot not logged in yet. Run `uv run wiki wechat login` first.")

    ilink = WeChatILinkClient(base_url=session.baseurl, bot_token=session.bot_token)
    seen_set = set(session.seen_message_ids)

    def _sleep_or_stop(seconds: float) -> bool:
        if stop_event is not None:
            return stop_event.wait(seconds)
        time.sleep(seconds)
        return False

    while stop_event is None or not stop_event.is_set():
        try:
            resp = ilink.get_updates(session.get_updates_buf, timeout=40.0)
        except httpx.TimeoutException:
            continue
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            if on_event:
                on_event(f"Poll error (retrying in 4s): {exc}")
            if _sleep_or_stop(4.0):
                break
            continue

        ret = resp.get("ret", 0)
        if ret != 0:
            if on_event:
                on_event(f"iLink returned ret={ret}; retrying in 5s...")
            if _sleep_or_stop(5.0):
                break
            continue

        new_buf = resp.get("get_updates_buf")
        if isinstance(new_buf, str) and new_buf:
            session.get_updates_buf = new_buf

        msgs = resp.get("msgs") or []
        for raw_msg in msgs:
            _log_raw_wechat_msg(vault, raw_msg)
            parsed = parse_ilink_message(raw_msg)
            if parsed is None:
                continue

            if not session.allowed_user_ids and parsed.from_user_id:
                session.allowed_user_ids.append(parsed.from_user_id)
            elif session.allowed_user_ids and parsed.from_user_id not in session.allowed_user_ids:
                continue

            if parsed.message_id in seen_set:
                continue

            if on_event:
                kind = "image" if parsed.image_media else "text"
                on_event(f"Received WeChat {kind} message ({parsed.message_id}): {(parsed.text or parsed.title_hint)[:60]}")

            try:
                item, compiled_ok = process_parsed_wechat_message(
                    vault,
                    wiki_cfg,
                    parsed,
                    client=ilink,
                    auto_compile=auto_compile,
                    send_reply=True,
                    use_llm=True,
                )
                seen_set.add(parsed.message_id)
                session.seen_message_ids.append(parsed.message_id)
                save_wechat_session(vault, session)
                if on_item_processed:
                    on_item_processed(item, compiled_ok)
            except Exception as exc:
                if on_event:
                    on_event(f"Failed to process {parsed.message_id}: {exc}")

        save_wechat_session(vault, session)
