"""Tests for official WeChat ClawBot (iLink) client, AES media decryption, and screenshot vision routing."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.config import load_config
from llm_wiki.vault import init_vault
from llm_wiki.vision import detect_image_mime
from llm_wiki.wechat import (
    WeChatILinkClient,
    WeChatSession,
    decrypt_wechat_media,
    load_wechat_session,
    parse_ilink_message,
    parse_wechat_aes_key,
    process_parsed_wechat_message,
    render_qr_login_html,
    save_wechat_session,
    sync_wechat_messages,
)


def _encrypt_aes_128_ecb(plain: bytes, key16: bytes) -> bytes:
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(plain) + padder.finalize()
    cipher = Cipher(algorithms.AES(key16), modes.ECB())
    enc = cipher.encryptor()
    return enc.update(padded) + enc.finalize()


def test_wechat_aes_key_formats_and_media_decryption() -> None:
    raw_key = b"0123456789abcdef"
    hex_key = raw_key.hex()
    b64_raw_key = base64.b64encode(raw_key).decode("ascii")
    b64_hex_key = base64.b64encode(hex_key.encode("ascii")).decode("ascii")

    assert parse_wechat_aes_key(hex_key) == raw_key
    assert parse_wechat_aes_key(b64_raw_key) == raw_key
    assert parse_wechat_aes_key(b64_hex_key) == raw_key

    fake_png = b"\x89PNG\r\n\x1a\n" + b"synthetic-png-payload-1234567890"
    ciphertext = _encrypt_aes_128_ecb(fake_png, raw_key)
    assert ciphertext != fake_png

    assert decrypt_wechat_media(ciphertext, hex_key) == fake_png
    assert decrypt_wechat_media(ciphertext, b64_raw_key) == fake_png
    assert decrypt_wechat_media(ciphertext, b64_hex_key) == fake_png
    # Plaintext passthrough
    assert decrypt_wechat_media(fake_png, hex_key) == fake_png
    assert detect_image_mime(fake_png) == ("image/png", ".png")


def test_parse_ilink_message_text_ref_card_and_image() -> None:
    # Skip bot echo (message_type == 2)
    assert parse_ilink_message({"message_type": 2, "item_list": [{"type": 1, "text_item": {"text": "bot"}}]}) is None

    msg = {
        "message_id": "msg_1001",
        "message_type": 1,
        "from_user_id": "user_abc",
        "context_token": "ctx_xyz",
        "item_list": [
            {
                "type": 1,
                "text_item": {"text": "这篇不错 #编译 https://github.com/volcengine/verl"},
                "ref_msg": {"title": "verl Agentic RL 工程实践"},
            },
            {
                "type": 2,
                "image_item": {
                    "aeskey": "00112233445566778899aabbccddeeff",
                    "media": {"encrypt_query_param": "eqp_token_123"},
                },
            },
        ],
    }
    parsed = parse_ilink_message(msg)
    assert parsed is not None
    assert parsed.message_id == "msg_1001"
    assert parsed.compile_now is True
    assert "#编译" not in parsed.text
    assert "https://github.com/volcengine/verl" in parsed.text
    assert parsed.title_hint == "verl Agentic RL 工程实践"
    assert len(parsed.image_media) == 1
    assert parsed.image_media[0]["encrypt_query_param"] == "eqp_token_123"


class _FakeILinkClient(WeChatILinkClient):
    def __init__(self, batches: list[dict[str, Any]], media_bytes: bytes = b"") -> None:
        super().__init__(base_url="https://ilinkai.weixin.qq.com", bot_token="fake_token")
        self._batches = list(batches)
        self._media_bytes = media_bytes
        self.sent_replies: list[tuple[str, str, str]] = []

    def get_updates(self, get_updates_buf: str = "", *, timeout: float = 40.0) -> dict[str, Any]:
        if not self._batches:
            return {"ret": 0, "get_updates_buf": get_updates_buf, "msgs": []}
        return self._batches.pop(0)

    def send_text(self, to_user_id: str, context_token: str, text: str, *, timeout: float = 15.0) -> dict[str, Any]:
        self.sent_replies.append((to_user_id, context_token, text))
        return {"ret": 0}

    def download_media(self, media_info: dict[str, str], *, timeout: float = 25.0) -> bytes:
        return self._media_bytes


def test_sync_wechat_messages_screenshot_and_dedup(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="WeChat Test Wiki")
    cfg = load_config(vault)

    save_wechat_session(vault, WeChatSession(bot_token="tok_123", ilink_bot_id="bot_01"))
    loaded = load_wechat_session(vault)
    assert loaded is not None and loaded.bot_token == "tok_123"

    # QR HTML generation
    qr_html = render_qr_login_html(vault, "https://liteapp.weixin.qq.com/q/test")
    assert qr_html.is_file()
    assert "liteapp.weixin.qq.com" in qr_html.read_text(encoding="utf-8")

    # Test image message processing with stubbed vision analyzer
    fake_jpg = b"\xff\xd8\xff\xe0" + b"fake-jpeg-bytes"
    fake_client = _FakeILinkClient([], media_bytes=fake_jpg)
    parsed = parse_ilink_message(
        {
            "message_id": "m_img_1",
            "message_type": 1,
            "from_user_id": "owner_1",
            "context_token": "ctx_1",
            "item_list": [
                {
                    "type": 2,
                    "image_item": {"media": {"full_url": "https://cdn.example/img1", "aes_key": ""}},
                }
            ],
        }
    )
    assert parsed is not None
    item, compiled = process_parsed_wechat_message(
        vault,
        cfg,
        parsed,
        client=fake_client,
        use_llm=False,
        vision_analyzer=lambda p, cap: "# Mooncake Serving\n\nRepo: https://github.com/kvcache-ai/Mooncake",
    )
    assert compiled is False
    assert item.primary_url == "https://github.com/kvcache-ai/Mooncake"
    assert len(fake_client.sent_replies) == 1
    assert fake_client.sent_replies[0][0] == "owner_1"
    assert fake_client.sent_replies[0][1] == "ctx_1"
    assert "kvcache-ai/Mooncake" in fake_client.sent_replies[0][2]

    # Test sync_wechat_messages with cursor advancement & dedup
    batch = {
        "ret": 0,
        "get_updates_buf": "cursor_v2",
        "msgs": [
            {
                "message_id": "m_txt_1",
                "message_type": 1,
                "from_user_id": "owner_1",
                "context_token": "ctx_2",
                "item_list": [
                    {"type": 1, "text_item": {"text": "看看这个 https://github.com/sgl-project/sglang"}}
                ],
            }
        ],
    }
    client1 = _FakeILinkClient([batch])
    s1 = sync_wechat_messages(vault, cfg, use_llm=False, client=client1)
    assert len(s1.queued_items) == 1
    assert s1.queued_items[0].primary_url == "https://github.com/sgl-project/sglang"
    assert load_wechat_session(vault).get_updates_buf == "cursor_v2"  # type: ignore[union-attr]

    # Duplicate message ID should be skipped
    client2 = _FakeILinkClient([batch])
    s2 = sync_wechat_messages(vault, cfg, use_llm=False, client=client2)
    assert len(s2.queued_items) == 0
    assert s2.skipped_duplicates == 1

    # CLI smoke test
    runner = CliRunner()
    res = runner.invoke(app, ["wechat", "status", "--vault", str(vault)])
    assert res.exit_code == 0, res.output
    assert "Linked" in res.output
