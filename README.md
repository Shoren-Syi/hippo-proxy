<div align="center">

<img src="docs/assets/hero-banner.svg" alt="hippo-proxy — Zero-Vector-DB SQLite Memory Proxy, Native MCP Server & Live 3D Memory Graph" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

**English** · [简体中文](README.zh-CN.md)

[Why hippo-proxy](#-why-hippo-proxy) · [Quickstart](#-60-second-quickstart) · [Architecture](#-architecture) · [Benchmarks](docs/benchmarks.md) · [CLI & Examples](docs/cli-reference.md)

Change **one line (`base_url`)** for any OpenAI-compatible app — or run **`hippo mcp`** for **Claude Code, Cursor, Claude Desktop & Codex CLI**.

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy live interactive 3D memory graph" width="100%" />
  <p><sub>Live capture from <code>http://127.0.0.1:8787/board</code> — bilingual <code>EN / 中文</code> 3-layer memory field + Doubts halo, served directly by <code>hippo serve</code></sub></p>
</div>

<details>
<summary>📸 View high-resolution screenshots (English Field · Chinese Field · Node Inspector · List View)</summary>

<br />

| Full Memory Field (English) | Node Detail Inspector |
| :---: | :---: |
| ![Full Memory Field (English)](docs/memory-dashboard-en.png) | ![Node Detail Inspector](docs/board-detail.png) |

| Full Memory Field (Chinese) | Memory List Explorer |
| :---: | :---: |
| ![Full Memory Field (Chinese)](docs/memory-dashboard.png) | ![Memory List Explorer](docs/board-list.png) |

</details>

<br />

<div align="center">
  <img src="docs/assets/metrics-strip.svg" alt="59 MB Peak RAM, 8.88 ms p50 FTS5, 96.2% Token Savings, 0 Idle LLM Calls" width="100%" />
</div>

---

## ✨ Why `hippo-proxy`?

Deterministic **SQLite WAL + FTS5 BM25** beats heavy vector stacks on cost, speed, and KV prefix-cache hit rate:

| Capability | Vector DB + Embeddings | **`hippo-proxy` (SQLite WAL + FTS5)** |
| :--- | :--- | :--- |
| **Runtime Footprint** | Docker + Vector DB + Embedder (GBs) | **1 SQLite file · `59 MB` peak RAM · 0 GPU** |
| **KV Prefix Cache** | Broken (shuffled chunks bust cache) | **Preserved (~72% hit)** via `A→B→C→D→E` packing |
| **Dates & Negations** | Fuzzy cosine false positives | **Deterministic** FTS5 BM25 + temporal ledger |
| **Forgetting & Audit** | Flat Top-K (stale noise piles up) | **Ebbinghaus curve** (`hot/warm/cold`) + live `/board` |

<table>
<tr>
<td width="50%" valign="top">

**🧩 Dual Mode: Proxy + Native MCP**
Drop-in OpenAI proxy (`hippo serve`) plus zero-dep stdio JSON-RPC 2.0 MCP server (`hippo mcp`) sharing one SQLite WAL file.

</td>
<td width="50%" valign="top">

**⚡ Prefix-Cache Friendly Packing**
Orders prompt blocks `A:Persona → B:Cards → C:Pinned/Facts → D:Memory → E:Dynamic → Anchor` with D-block reuse.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**⏳ Ebbinghaus Decay & Nostalgia Penetration**
Half-life scales with importance (`3d / 30d / 180d`) and strengthens on recall; explicit cues (*"before"*) reach cold storage.

</td>
<td width="50%" valign="top">

**📜 Temporal Fact Ledger (`0.000` Contradictions)**
Single-valued facts evolve via `[valid_from, valid_to)` intervals, supporting `--at` point-in-time queries.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**🔒 Verbatim Anchoring & Budget Breaker**
Extracted memories stay anchored to raw utterances (`raw`); daily token caps degrade smoothly without breaking chat.

</td>
<td width="50%" valign="top">

**🌌 Live Bilingual 3D Board & 0-Cost Heartbeat**
Visual search, pinning, daily `VACUUM INTO` backups, and local maintenance at `/board` with **0 idle LLM calls**.

</td>
</tr>
</table>

---

## ⚡ 60-Second Quickstart

```bash
pip install hippo-proxy
hippo init
```

- **MCP Server (Claude Code / Cursor / Codex):** `claude mcp add hippo -- hippo mcp` (configs in [`examples/mcp.md`](examples/mcp.md))
- **OpenAI Proxy + 3D Board:** `hippo serve` → point `base_url` to `http://127.0.0.1:8787/v1` and pass `X-Hippo-Session` (see [`examples/openai_sdk.py`](examples/openai_sdk.py), [`examples/ollama_local.py`](examples/ollama_local.py), [`examples/sillytavern.md`](examples/sillytavern.md))

---

## 🧠 Architecture

```mermaid
flowchart LR
    Client["OpenAI Client / Ollama"] -->|POST /v1/chat/completions| Proxy["hippo serve (FastAPI)"]
    Agent["Claude Code / Cursor / Codex"] -->|stdio JSON-RPC 2.0| MCP["hippo mcp (MCP Server)"]
    Proxy --> Pack["Prefix-Stable Packer (A→B→C→D→E→Anchor)"]
    Pack --> Retrieve["3-Stage Retrieval (L1 → FTS5 BM25 → L3 Drill)"]
    MCP --> Retrieve
    Retrieve <--> DB[("SQLite WAL (~/.hippo/mem.db)")]
    Proxy -.->|Async| Extract["Prescreen + Extractor + Passive Reflect"]
    Extract -.-> DB
    HB["0-Cost Heartbeat + Daily Backup"] -.-> DB
    DB --> Board["Bilingual 3D Graph (/board)"]

    classDef blue fill:#101a30,stroke:#83aaff,color:#dbe8ff,stroke-width:1.5px;
    classDef gold fill:#241d11,stroke:#efc683,color:#fef3c7,stroke-width:1.5px;
    classDef teal fill:#0e2224,stroke:#73d6c9,color:#ccfbf1,stroke-width:1.5px;
    classDef violet fill:#1c1630,stroke:#b49cff,color:#ede9fe,stroke-width:1.5px;

    class Proxy,MCP,Board blue;
    class DB,Pack gold;
    class Retrieve,HB teal;
    class Extract violet;
```

## 📖 Documentation (`docs/`)

- **[Measured Benchmarks](docs/benchmarks.md)** — LoCoMo (`R@20 = 76.2%`, `96.2%` token savings), 200-turn recall (`100%` / `-83.1%` tokens), 20-concurrency stress test.
- **[Architecture & Board Guide](docs/architecture.md)** — Deep dive into retrieval, Ebbinghaus decay, temporal facts, and `/board` layers.
- **[CLI Reference & Examples](docs/cli-reference.md)** — Complete CLI commands & client guides.
- **[Official DSH Plugin](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)** · [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`CHANGELOG.md`](CHANGELOG.md) · [`SECURITY.md`](SECURITY.md) · [MIT License](LICENSE)
