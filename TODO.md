# TODO List (`llm-wiki`)

## 1. 防熵增与知识演进引擎（长期维护，防止越用越乱）
- [ ] **`wiki reconcile`（概念去重与安全合并）**：先用确定性脚本按标题相似度/共现标签找出近义重复概念页，经 LLM 给建议、人工确认后自动合并正文并全局重写所有引用它的 `[[wikilinks]]`（保持 0 断链）。
- [ ] **人机审校锁（`wiki verify <slug>`）与演化标记（`wiki supersede <old> <new>`）**：人工验证过的页面标为 `verified`，后续编译禁止覆写人工确认段落；旧结论被推翻时保留演化谱系而不静默覆盖。
- [ ] **`wiki dream`（周期离线整理 + `error-book.md`）**：定期把过度分散的 `synthesis/` 聚合成主题总览页（MOC），并将高频编译问题提炼为短约束写入 `wiki/error-book.md` 反哺后续编译。
- [ ] 优化 `COMPILE_SYSTEM_PROMPT`：控制自动生成 `wiki/synthesis/` 的触发频率与篇幅，避免单篇论文过度产出重复对比页。

## 2. 日常录入“零摩擦化”（降低长期自用门槛）
- [ ] **`wiki zotero sync`（集合一键增量同步）**：记录上次同步状态，自动检测 Zotero 集合内新增论文以及老论文新画的高亮/批注并增量更新。
- [x] **`wiki inbox`（无脑收件箱）与 `wiki radar`（每日情报雷达 + 一手溯源 + 网页审核台）**：支持多层每日抓取打分、公众号/截图一手源溯源、扫描 `inbox/drops/`、Google Docs 收件箱增量导入，以及在 `wiki site serve` 网页端直接勾选编译。
- [ ] **论文关键图表提取与内嵌**：基于 `pymupdf` 提取论文核心架构图/实验结果图存至 `raw/assets/`，在 Obsidian 论文卡片中内嵌 `![[fig.png]]`。
- [ ] 细化 Zotero 批注清洗：按高亮颜色标签分组展示（如关键论点/疑问/摘录），并支持自定义过滤规则。

## 3. 可定制化、性能优化与工程打磨
- [ ] **检索与查询延迟优化**（当前百页级实测本地 FTS5 约 400ms、Index-First 路由约 2.2s）：
  - 本地检索不再每次全量读盘解析所有 Markdown（改为直接查 SQLite `pages` 表元数据，仅按需读最终选中的 5 个文件，可将本地耗时从 ~400ms 压至 **<15ms**）；
  - 为 Index-First 路由加「置信度门控」（本地 FTS5 高置信精确命中时跳过路由调用）与路由结果缓存；
  - `wiki query` 支持流式输出（Streaming）降低首字等待体感。
- [ ] **Prompt 与页面模板外置化（`templates/`）**：将论文卡、概念页、聊天萃取等模板从代码中抽离到 Vault 外部可编辑文件，支持切换不同风格（精简版 / 深读版 / 英文版）而无需改 Python 代码。
- [ ] **`wiki trace replay <span_id> --model ...`**：直接复用 `.wiki/traces/blobs/` 中的历史输入换模型（如 `deepseek-reasoner`）或改模板重跑，并在终端 / HTML 看板对比效果与成本。
- [ ] 实测将 `wiki mcp` 挂载进本地 Coding Agent（Claude Code / Codex / Cursor / Antigravity），并补充 `wiki lint --sync-raw` 显式同步旧文件哈希命令。
- [ ] （可选）补充轻量对比评测脚本：基于库内多篇论文对比「传统切块 RAG vs `llm-wiki`」的 Token 消耗、延迟与引文忠实度。
