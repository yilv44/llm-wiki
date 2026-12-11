# llm-wiki

[![CI](https://github.com/yilv44/llm-wiki/actions/workflows/ci.yml/badge.svg)](https://github.com/yilv44/llm-wiki/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

轻量、本地优先（Local-first）的个人 **LLM Wiki** 工具：以 **Obsidian Markdown + Git** 为唯一正本，用单文件 **SQLite FTS5** 做轻量双语全文与双链检索（无图数据库、无常驻后端），将你的 **Zotero 论文与批注**、**GPT / Gemini / Claude 网页对话** 与 **网页/GitHub 资料** 持续编译为可追溯、可演进、人机共享的活知识库，并内置 **Editorial Research Studio 静态知识工作台**与 **DeepSeek 全链路 Trace 追踪看板**。

---

## 为什么做这个工具？

| 痛点 | 传统切片 RAG / 重型知识库 | `llm-wiki` 的务实做法 |
| :--- | :--- | :--- |
| **知识无复利** | 每次提问临时拼装碎片，跨论文关联反复重算 | **编译型 Wiki**：摄入时增量沉淀论文卡、跨论文概念页与综合对比页 |
| **运维过重 / 数据锁定** | 依赖 Neo4j 等外部图库或重型桌面端，难以审校 | **纯 Markdown + Git 唯一正本**，Obsidian 直接打开；`.wiki/index.sqlite` 可随时删掉重建 |
| **批注与原文割裂** | 导入 PDF 丢掉个人阅读重点，生成“AI 废话” | **只读读取 Zotero 高亮与笔记**并置顶高权重传入，强制生成「个人批注回应」与 `[p.N]` 页码溯源 |
| **只有网页 AI 会员、缺 API** | 强绑定 GPT/Claude API，网页聊天记录流失 | 默认用低成本 **DeepSeek API** 后台编译；提供 `import-chat` / `clip` / **`pack`（一键复制上下文）** 打通网页端会员双向闭环 |
| **长周期项目演进散落在几 GB 会话日志** | Codex / Claude Code 日志动辄数 GB 且 95% 为工具噪音，无法复盘演进 | **远端只读瘦身 + 人工可审大纲 + 分阶段滚动编译（`wiki project`）**，显式区分 `active` 与 `superseded` 决策替代链 |
| **Token 与质量黑盒** | 不知花了多少钱、有没有断链、JSON 重试卡在哪 | **零 Token `wiki lint` 体检** + **DeepSeek KV-Cache 命中率追踪 & 单文件 HTML 回放看板** |

---

## 系统架构

```mermaid
flowchart LR
    Z["Zotero 本地库<br/>(PDF + 高亮批注 + 笔记)"] --> IMP["Importers 标准化"]
    C["GPT / Gemini / Claude<br/>(conversations.json / wiki clip)"] --> IMP
    P["Codex / Claude Code 长周期会话<br/>(远端只读瘦身 pull-ssh)"] --> IMP
    W["本地 PDF / MD / 网页 / GitHub"] --> IMP

    IMP --> RAW["raw/ (严格只读原始层)"]
    RAW --> HASH{"SHA-256<br/>内容变更?"}
    HASH -- 否 --> SKIP["跳过 (省 Token)"]
    HASH -- 是 --> COMP["增量编译 / 分阶段项目演进编译<br/>(默认 DeepSeek / OpenAI / Gemini)"]

    COMP --> WIKI["wiki/ (Obsidian Markdown 正本)<br/>projects · papers · concepts · sources · synthesis"]
    COMP --> TRACE[".wiki/traces/<br/>JSONL + Gzip Blob + HTML 看板"]
    WIKI --> IDX["确定性 index.md + SQLite FTS5"]

    IDX --> OBS["Obsidian 浏览 & Graph View"]
    IDX --> SITE["wiki site build / serve<br/>(Editorial Studio + Radar 审核台)"]
    RADAR["每日雷达 / Google Docs / 公众号溯源<br/>(wiki radar / wiki inbox)"] --> COMP
    IDX --> PACK["wiki query / wiki pack<br/>(一键喂给网页端 AI)"]
    IDX --> MCP["wiki mcp<br/>(极简 3 工具只读 MCP)"]
    IDX --> LINT["wiki lint<br/>(断链 / 孤立页 / 膨胀比检查)"]
```

---

## 实测效果快照

在真实个人论文库（7 篇 Agent Memory / Context Engineering 方向 Zotero 论文，含原始 PDF 与个人批注，使用 `deepseek-chat`）上的实际运行数据：

| 指标 | 实测结果 |
| :--- | :--- |
| **语料规模 → 知识沉淀** | 7 篇论文（1,077,795 字符）→ **39 页互链 Wiki**（`papers=7`, `concepts=25`, `synthesis=7`） |
| **知识压缩比（Bloat Ratio）** | **`0.07x`**（77,899 编译字符，有效规避摘要膨胀） |
| **确定性 Lint 健康度** | **`0 errors`**（39 页零断链、零孤立页） |
| **DeepSeek Trace 账本** | 8 次调用 · `173,710 tokens` · **KV-Cache 命中率 `32.1%`**（`ingest` 达 `33.9%`）· 合计 **`¥0.2940`** |
| **`wiki pack` 上下文打包** | 跨 39 页精准捞出 5 篇核心对比与概念页，仅 **~2,433 tokens** 即可贴入网页端 AI |

### 界面截图预览

**Obsidian 关系图谱（Graph View — 7 篇 Zotero 论文自动编译为 39 页互链知识网）**：

![Obsidian Graph View](docs/images/graph-view.png)

**DeepSeek Trace 离线回放看板（KV-Cache 命中率 · 延迟 · 费用 · Prompt/Response 双栏对照）**：

![Trace Dashboard](docs/images/trace-dashboard.png)

---

## 60 秒快速开始

支持 **Windows / macOS / Linux**，推荐使用 [`uv`](https://docs.astral.sh/uv/) 管理独立的 Python 3.12 环境：

### 1. 克隆并安装依赖

```powershell
git clone https://github.com/yilv44/llm-wiki.git
cd llm-wiki
uv sync
```

*(可选：如需使用 Google Gemini API，执行 `uv sync --extra gemini`)*

### 2. 配置 API Key（默认预设 DeepSeek）

复制 [`.env.example`](.env.example) 为 `.env`：

```env
DEEPSEEK_API_KEY=sk-your-deepseek-api-key
WIKI_VAULT_PATH=E:\my-wiki
```

> 可在 Vault 根目录的 `wiki.toml` 中自由切换任意 OpenAI 兼容接口（OpenAI / OpenRouter / Ollama）或 Gemini API。

### 3. 初始化个人知识库并用 Obsidian 打开

```powershell
uv run wiki init E:\my-wiki --provider deepseek --zotero-dir E:\zotero\storage
```

直接用 **Obsidian → 打开本地仓库** 选择 `E:\my-wiki` 即可浏览文档和查看关系图谱。

---

## 核心工作流命令

### 1. Zotero 论文导入与编译（只读副本，绝不锁库）

```powershell
uv run wiki zotero collections                                  # 列出 Zotero 集合
uv run wiki zotero list --collection "memory method" --limit 15 # 查看论文、PDF 及批注/笔记数
uv run wiki zotero import --key IHV5SR9J --key SDBIB8CI         # 导入论文+批注并增量编译
uv run wiki zotero import --collection "Agent Memory" --recent 3
```

### 2. 通用文档、网页与 GitHub 仓库摄入

```powershell
uv run wiki ingest "path/to/paper.pdf"
uv run wiki ingest "path/to/research-report.md"
uv run wiki ingest "https://github.com/karpathy/nanochat"
uv run wiki ingest --all-raw                                    # 批量增量编译 raw/ 中未编译文件
```

### 3. GPT / Gemini / Claude 网页会员双向闭环

```powershell
# 筛选导入 ChatGPT / Claude 官方导出的 conversations.json
uv run wiki import-chat conversations.json --list --search "memory"
uv run wiki import-chat conversations.json --index 1 --index 3 --compile

# 网页端聊出好内容，复制后一键入库
uv run wiki clip --title "LLM Wiki 架构讨论" --source gemini-web --compile

# 反向打包相关 Wiki 页复制到剪贴板，去网页端 AI 直接 Ctrl+V 接着聊（加 --smart 开启 Index-First 路由）
uv run wiki pack "结构化长期记忆与分层检索" --max-pages 5
uv run wiki pack "系统一和系统二双路记忆检索" --smart
```

### 4. 长周期项目演进编译（Codex / Claude Code 远端会话 → 结构化演进百科）

将远端服务器（或本地）数月积累的 Codex / Claude Code 会话日志转化为带决策替代链（`active` / `superseded`）和 Mermaid 演化图的项目百科，采用 **「远端只读瘦身 → 自动聚类生成可审阅大纲 → 分阶段滚动编译」** 三步流：

```powershell
# Step 1: 远端只读瘦身（自动去重、过滤 Subagent 子任务与巨型工具输出，仅拉回精简包）
uv run wiki project pull-ssh my-dev-server --project my-proj --cwd-filter my-proj

# Step 2: 批量轻量筛选与聚类，生成人类可编辑的 raw/projects/my-proj/plan-my-proj.yaml
uv run wiki project plan my-proj

# Step 3: 人工微调 plan-my-proj.yaml 后，按阶段滚动编译（支持断点续跑与决策 superseded 标记）
uv run wiki project compile my-proj
```

生成的结构位于 `wiki/projects/<project>/`（含 `overview.md`、`timeline.md`、`phases/`、`decisions/`、`experiments/`），并自动纳入 `wiki/index.md`、SQLite FTS5 搜索与 `wiki lint` 检查。

### 5. 本地查询（Index-First 路由 + FTS5 / 可选 `qmd` 互补）、体检与 Trace 看板

`wiki query` 默认采用 **Karpathy Index-First 路由 + 本地 FTS5 双链 RRF 互补**（复用静态目录前缀吃满 DeepSeek KV-Cache；亦可在 `wiki.toml` 设置 `search_backend = "qmd"` 对接本地 [`tobi/qmd`](https://github.com/tobi/qmd)）：

```powershell
uv run wiki query "对比 Mnemis、HyperMem 和 EverMemOS 的检索机制" --save
uv run wiki query "System-1 与 System-2 检索机制区别" --fast    # 跳过路由，纯本地毫秒检索
uv run wiki lint                                                # 零 Token 确定性体检
uv run wiki lint --llm                                          # 可选：跨页语义矛盾审查（只读）
uv run wiki status                                              # 整库与近 30 天 Trace 概览

uv run wiki trace list --limit 20                               # 近期调用列表
uv run wiki trace stats --days 30                               # Token、KV-Cache 命中率与费用汇总
uv run wiki trace show sp_1e17                                  # 查看单次调用 Prompt / 思考链 / 响应
uv run wiki trace report                                        # 生成单文件 HTML 看板并在浏览器打开
uv run wiki trace prune --keep-days 30                          # 清理旧压缩正文 Blob，保留统计账本
```

### 6. 每日技术情报雷达、随手收件箱与网页审核台（Editorial Studio）

无需外部数据库或常驻云端服务，`wiki radar` 每日定时抓取可定制的多层免费信源（GitHub Releases、AI Infra / Agentic RL 工程博客、Hacker News、HuggingFace Daily Papers、arXiv 与泛科技/AI 新闻 RSS），经 LLM 批量去重打分并生成候选池；`wiki inbox` 自动对公众号文章、截图摘录、本地文件或 Google 文档收件箱做**一手源头溯源（arXiv / GitHub / 原文）**。

在浏览器运行 `wiki site serve`（仅绑定本机 `127.0.0.1`），即可在 **Radar & Inbox** 标签页直接勾选高价值条目一键编译入库：

```powershell
# 每日情报雷达（初始化配置 -> 抓取打分 -> 列出候选 -> 编译选中项）
uv run wiki radar init                                          # 生成 <vault>/radar.toml（可随时增删信源与偏好）
uv run wiki radar fetch                                         # 拉取今日动态、去重并由 DeepSeek 批量打分摘要
uv run wiki radar list                                          # 终端查看待审核候选队列
uv run wiki radar promote --from-md inbox/digests/YYYY-MM-DD.md # 编译在 Obsidian 中勾选 - [x] 的条目

# 随手投喂与一手溯源（链接 / 截图 / 本地 drops / Google 文档 / 微信 ClawBot）
uv run wiki inbox add "https://github.com/volcengine/verl"      # 溯源并入队（加 --compile 直接编译）
uv run wiki inbox add --image screenshot.png                    # 调用 deepseek-flash 识图并自动溯源
uv run wiki inbox scan                                          # 扫描 <vault>/inbox/drops/（PDF/MD/urls.txt）
uv run wiki inbox pull-gdoc "https://docs.google.com/document/d/<ID>/edit" --save  # 首次绑定并拉取 Google 文档
uv run wiki inbox pull-gdoc                                     # 后续一键增量同步（自动去重，不重复导入）

# 微信官方 ClawBot（iLink 协议：手机微信直接转发公众号文章或截图）
uv run wiki wechat login                                        # 生成官方二维码，手机微信扫码一次绑定
uv run wiki wechat sync                                         # 拉取未读/离线微信转发（截图自动 deepseek-flash 识图）
uv run wiki wechat listen                                       # 实时长轮询监听并在微信自动回复确认（带 #编译 直接入库）

# Editorial Research Studio（含 Knowledge / Radar / Chronicle / Atlas / Traces）
uv run wiki site serve                                          # 本机 127.0.0.1:8765 启动交互审核工作台
uv run wiki site build --out ./exported-site --trace-limit 0    # 导出不含 Trace 正文的静态版本
```

---

## 挂载极简 MCP Server（本地 Coding Agent）

`wiki mcp` 仅暴露 **3 个只读工具**（`wiki_overview`、`wiki_search`、`wiki_read_slice`），将工具定义常驻上下文开销压至极低。配置示例（Claude Code / Cursor / Codex / Antigravity）：

```json
{
  "mcpServers": {
    "llm-wiki": {
      "command": "uv",
      "args": [
        "--directory", "C:\\path\\to\\llm-wiki",
        "run", "wiki", "mcp",
        "--vault", "E:\\my-wiki"
      ]
    }
  }
}
```

---

## 工程规范与路线图

- 仓库工程约束与模块导航见 [`AGENTS.md`](AGENTS.md)
- 后续迭代计划见 [`TODO.md`](TODO.md)
- 开发测试：`uv run pytest -v`

## License

[MIT](LICENSE)
