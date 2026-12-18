# 架构设计与可视化记忆看板

`hippo-proxy` 用确定性、可解释的 **SQLite WAL + FTS5 BM25** 流水线取代沉重的向量检索栈。

```mermaid
flowchart LR
    Client["OpenAI 客户端 / SillyTavern / Ollama"] -->|POST /v1/chat/completions| Proxy["hippo serve<br/>(FastAPI 透明代理)"]
    Agent["Claude Code / Cursor / Codex"] -->|stdio JSON-RPC 2.0| MCP["hippo mcp<br/>(零依赖 MCP Server)"]
    Proxy --> Pack["前缀稳定装配器<br/>A:人设 → B:人物卡 → C:钉住/事实 → D:动态记忆 → E:动态状态 → 时间锚"]
    Pack --> Retrieve["三段式混合检索<br/>L1 实体/时间 → L2 kw_index + FTS5 BM25 → L3 原文下钻"]
    MCP --> Retrieve
    Retrieve <--> DB[("单文件 SQLite WAL<br/>~/.hippo/mem.db")]
    Proxy -->|SSE 流式透传| LLM["上游大模型<br/>(DeepSeek / OpenAI / Ollama)"]
    Proxy -.->|异步无阻塞| Extract["预筛 + 后台抽取器<br/>+ 零调用被动纠错"]
    Extract -.-> DB
    HB["本地心跳（0 次模型调用）<br/>衰减 / 分层 / 合并 / 每日热备"] -.-> DB
    DB --> Board["中英双语三维记忆看板<br/>http://127.0.0.1:8787/board"]
```

## 核心工程决策

- **前缀缓存友好装配（`A → B → C → D → E → 时间锚`）**：人设、人物卡、钉住与事实固定在前，动态检索记忆与分钟级时间锚放在末尾；连续追问走结果级 D 段复用，最大化保住上游前缀缓存。
- **三段式混合检索**：L1 先按实体/时间窗收敛候选，L2 融合倒排 `kw_index`、原生 IDF 加权的 `bm25(events_fts)` 与艾宾浩斯实时权重，L3 下钻原文锚点。
- **艾宾浩斯遗忘曲线（`hot` / `warm` / `cold`）**：半衰期按写入重要度 `w0` 分档（3 天 / 30 天 / 180 天），每次真实召回延长半衰期，显式回忆可穿透冷层。
- **带时间轴的事实账本**：单值事实以 `[valid_from, valid_to)` 演进，当前矛盾率 `0.000`，支持任意历史时间点回溯。
- **原文锚定与被动纠错**：摘要强绑定对话原文防止滚雪球幻觉；用户口头更正自动触发零 LLM 调用的被动修正。
- **预算熔断与零成本本地心跳**：每日 Token 触顶平滑降级不中断聊天；后台重算、合并与每日 `VACUUM INTO` 热备（保留 7 份）全本地完成，挂机 24 小时 **0 次**模型调用。

## 交互式记忆看板（`/board`）

启动 `hippo serve` 后访问 `http://127.0.0.1:8787/board`（支持顶栏 **`EN / 中文`** 一键切换）：

| 记忆层 | 视觉配色 | 存储内容 |
| :--- | :---: | :--- |
| **持久记忆** | 蓝（`#83aaff`） | 实体节点、带证据锚点的人物特征卡与当前有效事实 |
| **重点标注** | 金（`#efc683`） | 用户钉住的核心记忆（`hippo pin --event <id>`），永不衰减 |
| **遗忘权重池** | 青（`#73d6c9`） | 按艾宾浩斯实时权重分层的事件节点（`hot` / `warm` / `cold`） |
| **存疑星环** | 紫（`#b49cff`） | 外圈待自然澄清的模糊细节，严格限流绝不盘问用户 |

| 记忆看板全图（中文） | 节点详情抽屉 |
| :---: | :---: |
| ![记忆看板全图](./memory-dashboard.png) | ![节点详情面板](./board-detail.png) |

| 记忆看板全图（English） | 记忆列表视图 |
| :---: | :---: |
| ![Full Memory Field (English)](./memory-dashboard-en.png) | ![记忆列表视图](./board-list.png) |
