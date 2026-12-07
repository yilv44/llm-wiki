"""Importers for official ChatGPT/Claude conversations.json exports, Markdown chats, and clipboard."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyperclip

from llm_wiki.vault import dump_markdown_frontmatter, slugify


@dataclass
class ChatTurn:
    role: str
    content: str


@dataclass
class ParsedConversation:
    index: int
    provider: str
    conv_id: str
    title: str
    updated: str
    turns: list[ChatTurn] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(t.content) for t in self.turns)


def _format_timestamp(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
    if isinstance(ts, str) and ts.strip():
        return ts.strip()[:10]
    return date.today().isoformat()


def _parse_chatgpt_item(idx: int, item: dict[str, Any]) -> ParsedConversation:
    mapping: dict[str, Any] = item.get("mapping") or {}
    current_node = item.get("current_node")
    chain: list[dict[str, Any]] = []

    if current_node and current_node in mapping:
        seen: set[str] = set()
        node_id: str | None = current_node
        while node_id and node_id not in seen and node_id in mapping:
            seen.add(node_id)
            node = mapping[node_id]
            chain.append(node)
            node_id = node.get("parent")
        chain.reverse()
    else:
        chain = list(mapping.values())

    turns: list[ChatTurn] = []
    for node in chain:
        msg = node.get("message")
        if not isinstance(msg, dict):
            continue
        role = (msg.get("author") or {}).get("role", "")
        if role not in {"user", "assistant"}:
            continue
        content_obj = msg.get("content") or {}
        parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        text_parts: list[str] = []
        if isinstance(parts, list):
            for p in parts:
                if isinstance(p, str) and p.strip():
                    text_parts.append(p.strip())
                elif isinstance(p, dict) and isinstance(p.get("text"), str):
                    text_parts.append(p["text"].strip())
        elif isinstance(content_obj, dict) and isinstance(content_obj.get("text"), str):
            text_parts.append(content_obj["text"].strip())
        joined = "\n\n".join(text_parts).strip()
        if joined:
            turns.append(ChatTurn(role=role, content=joined))

    return ParsedConversation(
        index=idx,
        provider="chatgpt",
        conv_id=str(item.get("id") or idx),
        title=(item.get("title") or f"ChatGPT Conversation {idx}").strip(),
        updated=_format_timestamp(item.get("update_time") or item.get("create_time")),
        turns=turns,
    )


def _parse_claude_item(idx: int, item: dict[str, Any]) -> ParsedConversation:
    turns: list[ChatTurn] = []
    for msg in item.get("chat_messages") or []:
        if not isinstance(msg, dict):
            continue
        sender = str(msg.get("sender") or "").lower()
        role = "user" if sender in {"human", "user"} else "assistant"
        text = ""
        if isinstance(msg.get("text"), str) and msg["text"].strip():
            text = msg["text"].strip()
        elif isinstance(msg.get("content"), list):
            chunks = [
                c.get("text", "").strip()
                for c in msg["content"]
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text")
            ]
            text = "\n\n".join(chunks).strip()
        if text:
            turns.append(ChatTurn(role=role, content=text))

    return ParsedConversation(
        index=idx,
        provider="claude",
        conv_id=str(item.get("uuid") or item.get("id") or idx),
        title=(item.get("name") or item.get("title") or f"Claude Conversation {idx}").strip(),
        updated=_format_timestamp(item.get("updated_at") or item.get("created_at")),
        turns=turns,
    )


def load_chat_export(json_path: Path) -> list[ParsedConversation]:
    """Load and auto-detect ChatGPT or Claude official `conversations.json` export."""
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("conversations"), list):
        items = data["conversations"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("Unsupported JSON format: expected a list of conversations.")

    conversations: list[ParsedConversation] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        if "mapping" in item:
            conv = _parse_chatgpt_item(idx, item)
        elif "chat_messages" in item:
            conv = _parse_claude_item(idx, item)
        else:
            continue
        if conv.turns:
            conversations.append(conv)

    conversations.sort(key=lambda c: c.updated, reverse=True)
    # Re-index 1..N in display order
    for i, conv in enumerate(conversations, start=1):
        conv.index = i
    return conversations


def save_conversation_to_raw(vault_path: Path, conv: ParsedConversation) -> Path:
    """Save a parsed AI conversation as an immutable Markdown file inside raw/chats/."""
    slug = slugify(conv.title, max_len=60)
    target = vault_path / "raw" / "chats" / f"{conv.updated}-{conv.provider}-{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)

    meta = {
        "source_type": "ai_chat",
        "provider": conv.provider,
        "conversation_id": conv.conv_id,
        "title": conv.title,
        "date": conv.updated,
        "turns": len(conv.turns),
    }
    blocks = [f"# {conv.title}", ""]
    for turn in conv.turns:
        label = "User" if turn.role == "user" else "Assistant"
        blocks.append(f"### {label}\n\n{turn.content}\n")

    body = "\n".join(blocks).strip() + "\n"
    target.write_text(dump_markdown_frontmatter(meta, body), encoding="utf-8")
    return target


def save_clipboard_to_raw(
    vault_path: Path,
    title: str,
    *,
    text: str | None = None,
    source_label: str = "web-ai-chat",
) -> Path:
    """Capture clipboard content (e.g. from web GPT/Gemini/Claude) into raw/chats/."""
    content = text if text is not None else pyperclip.paste()
    if not content or not content.strip():
        raise ValueError("Clipboard is empty. Copy a conversation or note first, then run `wiki clip`.")

    today = date.today().isoformat()
    slug = slugify(title, max_len=60)
    target = vault_path / "raw" / "chats" / f"{today}-{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)

    meta = {
        "source_type": "ai_chat_clip",
        "source_label": source_label,
        "title": title,
        "captured": today,
    }
    body = f"# {title}\n\n{content.strip()}\n"
    target.write_text(dump_markdown_frontmatter(meta, body), encoding="utf-8")
    return target
