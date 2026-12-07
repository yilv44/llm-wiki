"""Unit tests for ChatGPT/Claude chat exports, clipboard capture, and Zotero parsing."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from llm_wiki.importers.chats import (
    load_chat_export,
    save_clipboard_to_raw,
    save_conversation_to_raw,
)
from llm_wiki.importers.zotero import export_zotero_paper_to_raw, list_zotero_papers
from llm_wiki.vault import init_vault


def test_chatgpt_and_claude_exports(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault)

    # ChatGPT conversations.json sample
    chatgpt_json = tmp_path / "chatgpt_conversations.json"
    chatgpt_json.write_text(
        json.dumps(
            [
                {
                    "id": "conv-1",
                    "title": "LLM Wiki Architecture",
                    "update_time": 1765000000,
                    "current_node": "n2",
                    "mapping": {
                        "n1": {
                            "parent": None,
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["Explain Karpathy LLM Wiki."]},
                            },
                        },
                        "n2": {
                            "parent": "n1",
                            "message": {
                                "author": {"role": "assistant"},
                                "content": {"parts": ["It separates raw sources from compiled wiki."]},
                            },
                        },
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    convs = load_chat_export(chatgpt_json)
    assert len(convs) == 1
    assert convs[0].provider == "chatgpt"
    assert len(convs[0].turns) == 2

    saved = save_conversation_to_raw(vault, convs[0])
    assert saved.is_file()
    text = saved.read_text(encoding="utf-8")
    assert "Karpathy LLM Wiki" in text
    assert "### Assistant" in text

    # Claude conversations.json sample
    claude_json = tmp_path / "claude_conversations.json"
    claude_json.write_text(
        json.dumps(
            [
                {
                    "uuid": "c-uuid-1",
                    "name": "Zotero Workflow",
                    "updated_at": "2026-12-01T10:00:00Z",
                    "chat_messages": [
                        {"sender": "human", "text": "How to read Zotero annotations?"},
                        {"sender": "assistant", "text": "Copy zotero.sqlite and query itemAnnotations."},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    c_convs = load_chat_export(claude_json)
    assert len(c_convs) == 1
    assert c_convs[0].provider == "claude"
    assert c_convs[0].turns[1].role == "assistant"

    # Clipboard helper
    clip_path = save_clipboard_to_raw(vault, "Gemini Research Note", text="Key takeaway from Gemini.")
    assert clip_path.is_file()
    assert "Key takeaway from Gemini." in clip_path.read_text(encoding="utf-8")


def test_zotero_synthetic_sqlite_and_export(tmp_path: Path) -> None:
    zdir = tmp_path / "zotero"
    zdir.mkdir()
    db_path = zdir / "zotero.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE itemTypes (itemTypeID INT, typeName TEXT);
        CREATE TABLE items (itemID INT, itemTypeID INT, key TEXT, dateModified TEXT);
        CREATE TABLE deletedItems (itemID INT);
        CREATE TABLE fields (fieldID INT, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INT, value TEXT);
        CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
        CREATE TABLE creators (creatorID INT, firstName TEXT, lastName TEXT);
        CREATE TABLE itemCreators (itemID INT, creatorID INT, orderIndex INT);
        CREATE TABLE collections (collectionID INT, collectionName TEXT);
        CREATE TABLE collectionItems (collectionID INT, itemID INT);
        CREATE TABLE tags (tagID INT, name TEXT);
        CREATE TABLE itemTags (itemID INT, tagID INT);
        CREATE TABLE itemAttachments (itemID INT, parentItemID INT, contentType TEXT, path TEXT);
        CREATE TABLE itemAnnotations (itemID INT, parentItemID INT, text TEXT, comment TEXT, color TEXT, pageLabel TEXT, sortIndex TEXT);
        CREATE TABLE itemNotes (itemID INT, parentItemID INT, title TEXT, note TEXT);

        INSERT INTO itemTypes VALUES (1, 'journalArticle'), (2, 'attachment');
        INSERT INTO items VALUES (10, 1, 'PAPER001', '2026-12-01 10:00:00'), (11, 2, 'ATT00001', '2026-12-01 10:00:00');
        INSERT INTO fields VALUES (1, 'title'), (2, 'date'), (3, 'abstractNote');
        INSERT INTO itemDataValues VALUES (1, 'Test Agent Memory Paper'), (2, '2026'), (3, 'An abstract.');
        INSERT INTO itemData VALUES (10, 1, 1), (10, 2, 2), (10, 3, 3);
        INSERT INTO creators VALUES (1, 'Alice', 'Smith');
        INSERT INTO itemCreators VALUES (10, 1, 0);
        INSERT INTO collections VALUES (1, 'Agent Memory');
        INSERT INTO collectionItems VALUES (1, 10);
        INSERT INTO tags VALUES (1, 'memory');
        INSERT INTO itemTags VALUES (10, 1);
        INSERT INTO itemAttachments VALUES (11, 10, 'application/pdf', 'storage:paper.pdf');
        INSERT INTO itemAnnotations VALUES (20, 11, 'Key highlighted sentence.', '我的关键批注', '#f19837', '3', '00003|00001');
        INSERT INTO itemNotes VALUES (21, 10, 'Reading Note', '<p>Great <b>method</b> for compression.</p>');
        """
    )
    conn.commit()
    conn.close()

    papers = list_zotero_papers(zdir, collection="Agent")
    assert len(papers) == 1
    p = papers[0]
    assert p.key == "PAPER001"
    assert p.authors == ["Alice Smith"]
    assert len(p.annotations) == 1
    assert p.annotations[0].comment == "我的关键批注"
    assert len(p.notes) == 1

    vault = tmp_path / "vault"
    init_vault(vault)
    raw_file = export_zotero_paper_to_raw(p, vault)
    content = raw_file.read_text(encoding="utf-8")
    assert "## My Zotero Highlights & Notes" in content
    assert "我的关键批注" in content
    assert "**method**" in content
