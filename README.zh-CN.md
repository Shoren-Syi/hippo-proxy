<div align="center">

<img src="docs/assets/hero-banner-zh.svg" alt="hippo-proxy — 零向量数据库单文件 SQLite 记忆代理、原生 MCP Server 与三维交互式记忆图谱" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

[English](README.md) · **简体中文**

[为什么选它](#-为什么选择-hippo-proxy) · [60 秒上手](#-60-秒快速上手) · [架构概览](#-架构概览) · [实测基准](docs/benchmarks-zh.md) · [CLI 与示例](docs/cli-reference-zh.md)

改一行 **`base_url`** 即可接入任意 OpenAI 兼容客户端，或一行 **`hippo mcp`** 直连 **Claude Code / Cursor / Claude Desktop / Codex CLI**。

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy 实时交互式三维记忆看板" width="100%" />
  <p><sub><code>http://127.0.0.1:8787/board</code> 实机录屏 · 中英双语一键切换（<code>EN / 中文</code>）· 三层记忆场 + 外圈存疑星环</sub></p>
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

**确定性 SQLite WAL + FTS5 BM25** 在成本、速度、KV 前缀缓存命中率与可观测性上全面胜出沉重的向量数据库栈：

| 对比维度 | 向量库 + Embedding 方案 | **`hippo-proxy`（SQLite WAL + FTS5）** |
| :--- | :--- | :--- |
| **运行开销** | Docker + Qdrant/Chroma + 向量模型（数 GB） | **单 SQLite 文件 · 峰值 `59 MB` 内存 · 零显存** |
| **KV 前缀缓存** | 动态拼接打乱前缀，每轮失效 | **保住缓存（约 72% 命中）**，`A→B→C→D→E` 稳定装配 |
| **时间 / 人名 / 否定** | 语义近似导致模糊误召回 | **确定性** FTS5 BM25 + 时间轴事实账本 |
| **遗忘与可观测** | 扁平 Top-K 黑盒堆积 | **艾宾浩斯遗忘曲线** + 内置三维 `/board` 看板 |

<table>
<tr>
<td width="50%" valign="top">

**🧩 双模式：透明代理 + 原生 MCP**
既是 OpenAI 兼容代理（`hippo serve`），也内置零依赖 stdio MCP Server（`hippo mcp`），共享同一份 SQLite WAL 数据库。

</td>
<td width="50%" valign="top">

**⚡ 前缀缓存友好装配**
严格按 `A:人设 → B:人物卡 → C:钉住/事实 → D:记忆 → E:动态 → 时间锚` 顺序装配，连续追问复用 D 段。

</td>
</tr>
<tr>
<td width="50%" valign="top">

**⏳ 艾宾浩斯遗忘与冷层穿透**
半衰期按重要度分档（3/30/180 天），真实召回自动延长；显式回忆（“以前/当时”）可穿透冷层唤醒。

</td>
<td width="50%" valign="top">

**📜 时间轴事实账本（`0.000` 矛盾率）**
单值事实以 `[valid_from, valid_to)` 演进，支持 `hippo facts --at` 任意历史时间点回溯。

</td>
</tr>
<tr>
<td width="50%" valign="top">

**🔒 原文锚定与预算熔断**
抽取摘要强绑定对话原文防幻觉；每日 Token 触顶自动平滑降级，绝不中断对话。

</td>
<td width="50%" valign="top">

**🌌 双语三维看板与零成本心跳**
`/board` 支持实时检索、钉住、每日 `VACUUM INTO` 热备与维护，挂机 24 小时 **0 次**模型调用。

</td>
</tr>
</table>

---

## ⚡ 60 秒快速上手

```bash
pip install hippo-proxy
hippo init
```

- **原生 MCP Server（Claude Code / Cursor / Codex）：** `claude mcp add hippo -- hippo mcp`（多客户端配置见 [`examples/mcp.md`](examples/mcp.md)）
- **OpenAI 兼容代理 + 看板：** 运行 `hippo serve`，把客户端 `base_url` 改为 `http://127.0.0.1:8787/v1` 并附带 `X-Hippo-Session`（示例见 [`examples/openai_sdk.py`](examples/openai_sdk.py)、[`examples/ollama_local.py`](examples/ollama_local.py)、[`examples/sillytavern.md`](examples/sillytavern.md)）

---

## 🧠 架构概览

```mermaid
flowchart LR
    Client["OpenAI 客户端 / Ollama"] -->|POST /v1/chat/completions| Proxy["hippo serve (FastAPI)"]
    Agent["Claude Code / Cursor / Codex"] -->|stdio JSON-RPC 2.0| MCP["hippo mcp (MCP Server)"]
    Proxy --> Pack["前缀稳定装配器 (A→B→C→D→E→时间锚)"]
    Pack --> Retrieve["三段式混合检索 (L1 → FTS5 BM25 → L3 原文)"]
    MCP --> Retrieve
    Retrieve <--> DB[("单文件 SQLite WAL (~/.hippo/mem.db)")]
    Proxy -.->|异步无阻塞| Extract["预筛 + 抽取器 + 零调用被动纠错"]
    Extract -.-> DB
    HB["零成本本地心跳 + 每日热备"] -.-> DB
    DB --> Board["中英双语三维看板 (/board)"]

    classDef blue fill:#101a30,stroke:#83aaff,color:#dbe8ff,stroke-width:1.5px;
    classDef gold fill:#241d11,stroke:#efc683,color:#fef3c7,stroke-width:1.5px;
    classDef teal fill:#0e2224,stroke:#73d6c9,color:#ccfbf1,stroke-width:1.5px;
    classDef violet fill:#1c1630,stroke:#b49cff,color:#ede9fe,stroke-width:1.5px;

    class Proxy,MCP,Board blue;
    class DB,Pack gold;
    class Retrieve,HB teal;
    class Extract violet;
```

## 📖 文档导航（`docs/`）

- **[实测基准数据](docs/benchmarks-zh.md)** — LoCoMo（`R@20 = 76.2%`、省 `96.2%` Token）、200 轮长对话（`100%` 召回、省 `83.1%` 成本）与 20 并发压测。
- **[架构设计与三维看板](docs/architecture-zh.md)** — 六步工程决策、遗忘曲线、事实账本与看板截图详情。
- **[CLI 参考与接入示例](docs/cli-reference-zh.md)** — 完整命令行参数、Ollama 与 SillyTavern 接入指南。
- **[官方 DSH 插件](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)** · [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`CHANGELOG.md`](CHANGELOG.md) · [`SECURITY.md`](SECURITY.md) · [MIT License](LICENSE)
