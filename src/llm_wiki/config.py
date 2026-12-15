"""Configuration management for llm-wiki (wiki.toml + .env)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

import tomli_w
from dotenv import load_dotenv
from pydantic import BaseModel, Field

DEFAULT_VAULT_PATH = Path(r"E:\my-wiki")
DEFAULT_ZOTERO_DIR = r"E:\zotero\storage"

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "model": "deepseek-chat",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
    },
    "openai": {
        "model": "gpt-4.1-mini",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
    },
    "gemini": {
        "model": "gemini-4-hydrogen",
        "base_url": "",
        "api_key_env": "GEMINI_API_KEY",
    },
}


class DomainDef(BaseModel):
    id: str
    label: str
    description: str = ""


def default_domains() -> list[DomainDef]:
    return [
        DomainDef(
            id="ai-infra",
            label="AI Infra",
            description="训练/推理框架、分布式并行、算子与显存优化、Serving 及系统工程",
        ),
        DomainDef(
            id="agentic-rl",
            label="Agentic RL",
            description="RLHF、GRPO/PPO、Agent 后训练、奖励模型与推理强化学习",
        ),
        DomainDef(
            id="agent-memory",
            label="Agent Memory",
            description="长期记忆架构、上下文工程、RAG、记忆图谱与检索评测",
        ),
        DomainDef(
            id="general",
            label="其他 General",
            description="跨领域通用技术文章、工具与综合笔记",
        ),
    ]


class VaultSettings(BaseModel):
    name: str = "My Personal LLM Wiki"
    language: str = "zh-CN"
    domains: list[DomainDef] = Field(default_factory=default_domains)


class LLMSettings(BaseModel):
    provider: Literal["deepseek", "openai", "gemini"] = "deepseek"
    model: str = "deepseek-chat"
    vision_model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com"
    api_key_env: str = "DEEPSEEK_API_KEY"
    temperature: float = 0.2
    max_tokens: int = 8192

    def resolve_api_key(self) -> str:
        key = os.getenv(self.api_key_env, "").strip()
        if not key and self.provider == "deepseek":
            key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            raise RuntimeError(
                f"Missing API key. Set environment variable `{self.api_key_env}` "
                f"(or put it in `.env` inside your project or vault directory)."
            )
        return key


class ZoteroSettings(BaseModel):
    data_dir: str = DEFAULT_ZOTERO_DIR


class CompileSettings(BaseModel):
    max_concepts_per_source: int = Field(default=3, ge=0, le=10)
    max_raw_chars: int = Field(default=55000, ge=4000, le=300000)
    strip_references: bool = True
    auto_create_concepts: bool = False
    auto_synthesis: bool = False
    batch_workers: int = Field(default=3, ge=1, le=6)


class QuerySettings(BaseModel):
    max_pages: int = Field(default=5, ge=1, le=15)
    max_chars_per_page: int = Field(default=6000, ge=1000, le=30000)
    use_index_router: bool = True
    search_backend: Literal["fts5", "qmd"] = "fts5"
    qmd_command: str = "qmd"
    qmd_collection: str = ""


class TraceSettings(BaseModel):
    enabled: bool = True
    save_payload: Literal["full", "truncated", "none"] = "full"
    max_truncated_chars: int = Field(default=4000, ge=500, le=50000)
    # DeepSeek default pricing (CNY per 1M tokens), configurable in wiki.toml
    price_cache_hit_per_1m_cny: float = Field(default=0.2, ge=0.0)
    price_cache_miss_per_1m_cny: float = Field(default=2.0, ge=0.0)
    price_output_per_1m_cny: float = Field(default=3.0, ge=0.0)


class GitSyncSettings(BaseModel):
    enabled: bool = False
    remote: str = "origin"
    branch: str = "main"
    auto_push: bool = True
    poll_interval_seconds: int = Field(default=120, ge=15, le=3600)
    auto_compile_drops: bool = False
    include_raw: bool = False
    commit_prefix: str = "wiki sync"


class WikiConfig(BaseModel):
    vault: VaultSettings = Field(default_factory=VaultSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    zotero: ZoteroSettings = Field(default_factory=ZoteroSettings)
    compile: CompileSettings = Field(default_factory=CompileSettings)
    query: QuerySettings = Field(default_factory=QuerySettings)
    trace: TraceSettings = Field(default_factory=TraceSettings)
    git_sync: GitSyncSettings = Field(default_factory=GitSyncSettings)

    @classmethod
    def with_preset(
        cls,
        provider: Literal["deepseek", "openai", "gemini"] = "deepseek",
        zotero_dir: str = DEFAULT_ZOTERO_DIR,
        vault_name: str = "My Personal LLM Wiki",
    ) -> WikiConfig:
        preset = PROVIDER_PRESETS[provider]
        return cls(
            vault=VaultSettings(name=vault_name),
            llm=LLMSettings(
                provider=provider,
                model=preset["model"],
                base_url=preset["base_url"],
                api_key_env=preset["api_key_env"],
            ),
            zotero=ZoteroSettings(data_dir=zotero_dir),
        )


def load_dotenv_files(vault_path: Path | None = None) -> None:
    """Load .env files without overriding already-set environment variables."""
    candidates: list[Path] = []
    if vault_path is not None:
        candidates.append(vault_path / ".env")
    candidates.append(Path.cwd() / ".env")
    # Also check repo root (two levels up from src/llm_wiki/config.py)
    repo_root = Path(__file__).resolve().parents[2]
    candidates.append(repo_root / ".env")

    seen: set[Path] = set()
    for env_file in candidates:
        resolved = env_file.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            load_dotenv(resolved, override=False)


def resolve_vault_path(vault: Path | str | None = None) -> Path:
    """Resolve the vault root path from CLI arg, env var, CWD, or default."""
    if vault is not None:
        return Path(vault).expanduser().resolve()

    load_dotenv_files()
    env_vault = os.getenv("WIKI_VAULT_PATH", "").strip()
    if env_vault:
        return Path(env_vault).expanduser().resolve()

    if (Path.cwd() / "wiki.toml").is_file():
        return Path.cwd().resolve()

    return DEFAULT_VAULT_PATH


def load_config(vault_path: Path) -> WikiConfig:
    """Load wiki.toml from the vault root, falling back to defaults."""
    load_dotenv_files(vault_path)
    config_file = vault_path / "wiki.toml"
    if not config_file.is_file():
        return WikiConfig()
    raw = tomllib.loads(config_file.read_text(encoding="utf-8"))
    return WikiConfig.model_validate(raw)


def save_config(vault_path: Path, config: WikiConfig) -> Path:
    """Write wiki.toml to the vault root."""
    config_file = vault_path / "wiki.toml"
    data = config.model_dump(mode="json")
    config_file.write_text(tomli_w.dumps(data), encoding="utf-8")
    return config_file
