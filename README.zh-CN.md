<div align="center">

<img src="docs/assets/hero-banner-zh.svg" alt="hippo-proxy — 零向量数据库单文件 SQLite 记忆代理、原生 MCP Server 与三维交互式记忆图谱" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

[English](README.md) · **简体中文**

[为什么选它](#-为什么选择-hippo-proxy) · [60 秒上手](#-60-秒快速上手) · [实测基准](#-实测基准数据) · [零向量库架构](#-架构设计为什么不用向量数据库) · [三维记忆看板](#-交互式记忆看板) · [CLI 参考](#-cli-参考与示例) · [DSH 适配器](#-deepseek-harness-dsh-官方适配器)

<br />

改一行 **`base_url`** 即可接入任意 OpenAI 兼容客户端，或一行 **`hippo mcp`** 直连 **Claude Code / Cursor / Claude Desktop / Codex CLI**。<br />
基于**单文件 SQLite WAL**、**FTS5 BM25 混合检索**、**艾宾浩斯遗忘曲线**与**前缀缓存友好装配**。

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy 实时交互式三维记忆看板" width="100%" />
  <p><sub><code>http://127.0.0.1:8787/board</code> 实机录屏 · 中英双语一键切换（<code>EN / 中文</code>）· 三层记忆场（持久记忆 / 重点标注 / 遗忘权重池）+ 外圈存疑星环，由 <code>hippo serve</code> 直接提供</sub></p>
</div>

<details>
<summary>📸 点击查看高清静态截图（中文全图 · 英文全图 · 节点详情 · 列表视图）</summary>

<br />

| 记忆看板全图（中文） | 节点详情抽屉 |
| :---: | :---: |
| ![记忆看板全图](docs/memory-dashboard.png) | ![节点详情面板](docs/board-detail.png) |

| 记忆看板全图（English） | 记忆列表视图 |
| :---: | :---: |
| ![Full Memory Field (English)](docs/memory-dashboard-en.png) | ![记忆列表视图](docs/board-list.png) |

</details>

<br />

<div align="center">
  <img src="docs/assets/metrics-strip-zh.svg" alt="核心实测指标：59 MB 峰值内存、8.88 ms 检索 p50、96.2% Token 节省、0 次 24h 挂机调用" width="100%" />
</div>

---

## ✨ 为什么选择 `hippo-proxy`？

大多数大模型记忆方案要求部署向量数据库 + Embedding 模型，不仅吃满内存/显存，还容易对日期、人名、否定句产生模糊误召回，更会因为每轮检索顺序抖动导致上游 **KV 前缀缓存彻底失效**。对于个人 Agent、编程助手和长对话角色扮演（数千到数万条记忆），**确定性 SQLite 在成本、速度与可调试性上全面胜出**。

| 对比维度 | 全量历史重放 | 向量库 + Embedding 方案 | **`hippo-proxy`（SQLite WAL + FTS5）** |
| :--- | :--- | :--- | :--- |
| **运行开销** | 无状态（Token 费用暴涨） | Docker + Qdrant/Chroma + 向量模型（数 GB） | **单 SQLite 文件 · 峰值 `59 MB` 内存 · 零显存** |
| **KV 前缀缓存** | 截断前可命中 | **每轮失效**（动态拼接打乱前缀） | **保住缓存（约 72% 命中）**，`A→B→C→D→E` 稳定装配 |
| **时间 / 人名 / 否定** | 窗口内准确 | 语义近似导致模糊误召回 | **确定性** FTS5 BM25 + 时间轴事实账本 |
| **遗忘与时光回溯** | 硬截断丢失 | 扁平 Top-K（陈旧噪声越积越多） | **艾宾浩斯遗忘曲线**（`hot/warm/cold`）+ `--at` 回溯 |
| **接入成本** | 无 | 重写 SDK 与检索管线 | **改一行 `base_url`** 或 **`hippo mcp`** |
| **可观测性** | 翻原始 JSON | 黑盒浮点向量 | **内置实时三维 `/board` 看板** + 原文锚点下钻 |

### 核心亮点

<table>
<tr>
<td width="50%" valign="top">

**🧩 双模式：透明代理 + 原生 MCP**
既是兼容 DeepSeek / OpenAI / OpenRouter / Ollama / vLLM / SillyTavern 的代理（`hippo serve`），也内置零依赖 stdio JSON-RPC 2.0 MCP Server（`hippo mcp`），共享同一份 SQLite WAL 数据库。

</td>
<td width="50%" valign="top">

**⚡ 前缀缓存友好装配**
严格按 `A:人设 → B:人物卡 → C:钉住与事实 → D:动态记忆 → E:计划/存疑/情绪 → 时间锚` 布局，连续追问走结果级 D 段复用，最大化保住上游 KV Cache。

</td>
</tr>
<tr>
<td width="50%" valign="top">

**⏳ 艾宾浩斯遗忘与冷层穿透**
半衰期随重要度分档（`3 天 / 30 天 / 180 天`），每次真实召回都会延长记忆寿命。日常对话自动过滤冷噪声，显式回忆（“以前 / 之前 / 当时”）可穿透冷层——**遗忘 ≠ 删除**。

</td>
<td width="50%" valign="top">

**📜 时间轴事实账本（`0.000` 矛盾率）**
单值事实（城市、公司、过敏史等）以 `[valid_from, valid_to)` 演进，新值自动取代旧值，并支持 `hippo facts city --at 2026-03-01` 时光倒流查询。

</td>
</tr>
<tr>
<td width="50%" valign="top">

**🔒 原文锚定与预算熔断**
抽取摘要强绑定用户对话原文（`raw`）防止滚雪球幻觉；每日 Token 预算触顶时自动平滑降级为「人设 + 钉住 + 时间锚」，不中断对话且次日零点恢复。

</td>
<td width="50%" valign="top">

**🌌 双语三维看板与零成本本地心跳**
内置 `/board` 实时搜索、钉住、一键热备（`VACUUM INTO` 每日快照）与维护面板。后台权重重算与结构合并全本地运行，挂机 24 小时 **0 次**模型调用。

</td>
</tr>
</table>

---

## ⚡ 60 秒快速上手

安装并初始化 `~/.hippo/`：

```bash
pip install hippo-proxy
hippo init
```

### 方式一：原生 MCP Server（Claude Code / Cursor / Claude Desktop / Codex）

为你的编程 Agent 装上可观测的持久化长期记忆（共享 `~/.hippo/mem.db`）：

```bash
# Claude Code 一行接入
claude mcp add hippo -- hippo mcp
```

<details>
<summary>查看 Cursor、Claude Desktop 与 OpenAI Codex CLI 配置</summary>

**Cursor（`.cursor/mcp.json`）/ Claude Desktop（`claude_desktop_config.json`）：**

```json
{
  "mcpServers": {
    "hippo": {
      "command": "hippo",
      "args": ["mcp", "--session", "coding"]
    }
  }
}
```

**OpenAI Codex CLI（`~/.codex/config.toml`）：**

```toml
[mcp_servers.hippo]
command = "hippo"
args = ["mcp", "--session", "codex"]
```

暴露 **7 个工具 + 2 个资源**：`hippo_remember`、`hippo_recall`（支持返回前缀稳定的 `packed_context`）、`hippo_set_fact`、`hippo_facts`（支持 `--at` 历史回溯）、`hippo_traits`、`hippo_pin`、`hippo_stats`、`hippo://stats`、`hippo://facts/<session>`。完整说明见 [`examples/mcp.md`](examples/mcp.md)。

</details>

> [!TIP]
> `hippo mcp` 可以与 `hippo serve` 同时运行——SQLite WAL 原生支持并发读写，你可以在 `http://127.0.0.1:8787/board` 实时查看编程 Agent 记下的每一条记忆。

### 方式二：OpenAI 兼容记忆代理（任意 LLM 客户端）

单个约 59 MB 的本地进程同时拉起记忆代理（`/v1`）与可视化看板（`/board`）：

```bash
hippo serve
```

任意 OpenAI 兼容客户端改一行 `base_url` 指向 `http://127.0.0.1:8787/v1`：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key="sk-...",  # 原样透传上游，或设置 DEEPSEEK_API_KEY / OPENAI_API_KEY
)

resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "user", "content": "我住在杭州，对花生严重过敏。"}],
    extra_headers={"X-Hippo-Session": "main"},
)
```

<details>
<summary>查看 100% 本地 Ollama（零云端调用）与 SillyTavern 接入方式</summary>

**本地 Ollama：**

```bash
HIPPO_UPSTREAM__BASE_URL=http://127.0.0.1:11434/v1 \
HIPPO_UPSTREAM__MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__EXTRACT_MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__API_KEY=ollama \
hippo serve
```

**SillyTavern：** API 连接选择 `Custom (OpenAI-compatible)`，Base URL 填 `http://127.0.0.1:8787/v1`。按角色隔离见 [`examples/sillytavern.md`](examples/sillytavern.md)。

</details>

---

## 📊 实测基准数据

以下数据均由仓库内置脚本（`eval_locomo.py`、`eval_all.py`、`loadtest.py`、`cost_report.py`）实机运行产出，无任何人工筛选，可一键复现。

### 1. 公开学术基准 LoCoMo 评测（`eval_locomo.py`）

基于 Snap Research 官方 [`locomo10.json`](https://github.com/snap-research/locomo)（**10 段跨多日长对话 · 5,882 轮消息 · 1,536 道可回答 QA**），使用**纯确定性 SQLite WAL + FTS5 BM25 检索**（**零向量库、零 Embedding、零 LLM 调用**，`p50 = 8.88 ms`，`p95 = 15.49 ms`）：

| Top-K | 证据轮召回（Any-Hit） | 全证据命中（All-Hit） | 会话级召回（Session） | 平均召回 Token | 相对全量（`33,243` tok）节省 |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

<details>
<summary>查看按 LoCoMo 题型拆解（时间推理 · 多跳推理 · 单跳事实 · 开放域）</summary>

- **Temporal 时间推理（`n=321`）**：`R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop 多跳推理（`n=841`）**：`R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop 单跳事实（`n=282`）**：`R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain 开放域（`n=92`）**：`R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *注：该评测严格衡量零 LLM 调用的检索与压缩层证据可达性上限，不等同于端到端 LLM-as-a-Judge 问答生成分。*

</details>

### 2. 200 轮长对话召回与 Token 效率（`eval_all.py`）

基于 `tests/fixtures/dialog_200.jsonl`（200 轮对话、横跨 8 天虚拟时间轴、50 条事实/事件/计划/偏好测试针）：

| 模式 | 召回率（50 针） | 事实矛盾率 | 每轮平均 Token | 相对全量成本 | 装配 p50 耗时 | 24h 挂机调用 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none`（仅最近 5 轮 + 人设） | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full`（全量历史重读，8k 上限） | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%`（省 83.1%）** | **`3 ms`** | **`0`** |

### 3. 并发压测与月度成本核算（`loadtest.py` & `cost_report.py`）

真实 `hippo serve` 独立进程，**8,001 条事件（磁盘仅 `4.87 MB` SQLite WAL）**，**20 并发流式客户端 × 100 请求**，并结合实测每轮 `745` 输入 / `250` 输出 token 与 `72%` 前缀缓存命中率（DeepSeek 计价，含每 5 轮后台抽取摊销）：

| 指标 | 实测结果 |
| :--- | :--- |
| 数据规模与磁盘体积 | **8,001 条事件**，SQLite WAL 文件仅 **`4.87 MB`**（灌库耗时 `0.99 s`） |
| 文件库 `pack()` 耗时 | 冷路径 `p50 34.31 ms / p95 56.02 ms` · 热路径复用 D 段 `p50 33.23 ms / p95 35.82 ms` |
| 20 并发流式首包 TTFT | 直连 `p50 70 ms / p95 74 ms` → 经代理 `p50 186 ms / p95 240 ms / p99 252 ms` |
| 稳定性与锁冲突 | **`0.0%` 错误率** · **`0` 次 `database is locked`** |
| 进程峰值常驻内存（`VmHWM`） | **峰值 `59 MB`**（启动 `54 MB`）—— 无需 Qdrant / Chroma / Redis / 显存 |
| 预估月度 API 成本 | **轻度**（20 轮/天）：**¥2.13** · **中度**（100 轮/天）：**¥10.64** · **重度**（500 轮/天）：**¥53.19** |

<details>
<summary>🧪 本地一键复现四项实测</summary>

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```

</details>

---

## 🧠 架构设计：为什么不用向量数据库

`hippo-proxy` 用完全确定性、可解释的 **SQLite WAL + FTS5 BM25** 流水线取代沉重的向量检索栈：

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

    classDef blue fill:#101a30,stroke:#83aaff,color:#dbe8ff,stroke-width:1.5px;
    classDef gold fill:#241d11,stroke:#efc683,color:#fef3c7,stroke-width:1.5px;
    classDef teal fill:#0e2224,stroke:#73d6c9,color:#ccfbf1,stroke-width:1.5px;
    classDef violet fill:#1c1630,stroke:#b49cff,color:#ede9fe,stroke-width:1.5px;

    class Proxy,MCP,Board blue;
    class DB,Pack gold;
    class Retrieve,HB teal;
    class Extract,LLM violet;
```

### 核心工程决策

- **前缀缓存友好装配（`A → B → C → D → E → 时间锚`）**：人设、人物卡、钉住与事实固定在前，动态检索记忆与分钟级时间锚放在末尾；连续追问走结果级 D 段复用，最大化保住上游前缀缓存。
- **三段式混合检索**：L1 先按实体/时间窗收敛候选，L2 融合倒排 `kw_index`、原生 IDF 加权的 `bm25(events_fts)` 与艾宾浩斯实时权重，L3 下钻原文锚点。
- **艾宾浩斯遗忘曲线（`hot` / `warm` / `cold`）**：半衰期按写入重要度 `w0` 分档（3 天 / 30 天 / 180 天），每次真实召回延长半衰期，显式回忆可穿透冷层。
- **带时间轴的事实账本**：单值事实以 `[valid_from, valid_to)` 演进，当前矛盾率 `0.000`，支持任意历史时间点回溯。
- **原文锚定与被动纠错**：摘要强绑定对话原文防止滚雪球幻觉；用户口头更正自动触发零 LLM 调用的被动修正。
- **预算熔断与零成本本地心跳**：每日 Token 触顶平滑降级不中断聊天；后台重算、合并与每日 `VACUUM INTO` 热备（保留 7 份）全本地完成，挂机 24 小时 **0 次**模型调用。

---

## 🌌 交互式记忆看板

启动 `hippo serve` 后直接浏览器访问 `http://127.0.0.1:8787/board`（支持浏览器语言自动识别与顶栏 **`EN / 中文`** 一键切换）：

| 记忆层 | 视觉配色 | 存储内容 |
| :--- | :---: | :--- |
| **持久记忆** | 🔵 蓝（`#83aaff`） | 实体节点、带证据锚点的人物特征卡与当前有效事实 |
| **重点标注** | 🟡 金（`#efc683`） | 用户钉住的核心记忆（`hippo pin --event <id>`），永不衰减 |
| **遗忘权重池** | 🟢 青（`#73d6c9`） | 按艾宾浩斯实时权重分层的事件节点（`hot` / `warm` / `cold`） |
| **存疑星环** | 🟣 紫（`#b49cff`） | 外圈待自然澄清的模糊细节，严格限流绝不盘问用户 |

内置实时全文搜索、节点关联钻取、抽取状态监控（`/stats`）、一键热备份（`/backup`）与立即维护（`/maintain`）。

---

## 🛠️ CLI 参考与示例

```bash
hippo init                           # 初始化 ~/.hippo/config.yaml、persona.md 与 mem.db
hippo doctor                         # 自检 Python >=3.11、SQLite FTS5、配置、词典与提示词
hippo serve --port 8787              # 启动 OpenAI 兼容代理（/v1）+ 可视化看板（/board）
hippo mcp [--session main]           # 启动零依赖 stdio MCP Server（Claude Code / Cursor / Codex）
hippo remember "对花生严重过敏" --pin
hippo recall "我对什么过敏" --raw --explain
hippo facts [key] [--at 2026-03-01]  # 查看当前或历史某时间点的事实状态
hippo traits [--entity Alex]         # 查看带证据锚点的人物特征卡
hippo pin --list                     # 管理重点标注（永不衰减）记忆
hippo stats --budget --disk --heartbeat
hippo backup / hippo restore --latest
hippo consolidate --no-summary       # 本地结构去重合并（0 次模型调用）
hippo recompute [--explain <id>]     # 查看或重算艾宾浩斯衰减权重
```

| 示例文件 | 说明 |
| :--- | :--- |
| [`examples/mcp.md`](examples/mcp.md) | Claude Code / Cursor / Claude Desktop / Codex CLI 完整接入配置与工具说明 |
| [`examples/openai_sdk.py`](examples/openai_sdk.py) | OpenAI Python SDK 多轮对话与 `X-Hippo-Session` 隔离示例 |
| [`examples/ollama_local.py`](examples/ollama_local.py) | 100% 本地 Ollama 私有记忆闭环示例 |
| [`examples/sillytavern.md`](examples/sillytavern.md) | SillyTavern 连接配置与按角色会话隔离指南 |
| [`examples/curl.sh`](examples/curl.sh) | 最简 `curl` 接口连通性验证脚本 |

---

## 🔌 DeepSeek Harness (DSH) 官方适配器

如果你使用 **DeepSeek Harness (DSH)**，需要原生侧栏集成、自动内核生命周期管理与内置 Windows x64 Python 运行时，请安装基于本内核的官方 DSH 插件：

👉 **[Shoren-Syi/dsh-plugin-xujie-memory](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)**

---

## 🤝 参与贡献与社区

欢迎提交 Issue、PR 或分享新的基准测试思路！

- 阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 了解本地开发与测试流程。
- 查看 [`CHANGELOG.md`](CHANGELOG.md) 了解版本更新记录。
- 发现安全漏洞请参照 [`SECURITY.md`](SECURITY.md) 私密上报。

## 📄 开源协议

基于 [MIT](LICENSE) 协议开源。
