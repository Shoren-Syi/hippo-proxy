<div align="center">

# hippo-proxy

### Zero-Vector-DB SQLite Memory Proxy, MCP Server & Interactive Visual Graph for any LLM

Change **one line (`base_url`)** for OpenAI-compatible apps (DeepSeek, OpenAI, OpenRouter, Ollama, vLLM, LM Studio, SillyTavern) — or run **`hippo mcp`** for **Claude Code, Cursor, Claude Desktop, and Codex CLI** — powered by a **single SQLite WAL file (59 MB peak RAM)**, **FTS5 BM25 retrieval**, **Ebbinghaus forgetting curves**, **KV prefix-cache-friendly context packing**, and a **built-in bilingual (`EN / 中文`) 3D interactive memory graph**.

[![CI](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-73d6c9.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff.svg)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-efc683.svg)](LICENSE)

**English** · [简体中文](README.zh-CN.md)

[Benchmarks](#-measured-benchmarks) · [MCP Server (Claude Code / Cursor)](#-mcp-server-claude-code--cursor--codex) · [60s Proxy Quickstart](#-60-second-proxy-quickstart) · [Architecture](#-architecture-zero-vector-db) · [Visual Graph](#-interactive-visual-memory-graph) · [DSH Adapter](#-deepseek-harness-dsh-adapter)

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy live interactive 3D memory graph" width="100%" />
  <p><sub>Live capture from <code>http://127.0.0.1:8787/board</code> — bilingual <code>EN / 中文</code> 3-layer memory field (Persistent / Pinned / Forgetting) + outer Doubts ring, served directly by <code>hippo serve</code></sub></p>
</div>

<details>
<summary>📸 Click to view high-res static screenshots (English Field, Chinese Field, Node Inspector)</summary>

![Full Memory Field (English)](docs/memory-dashboard-en.png)
![Node Detail Inspector](docs/board-detail.png)

</details>

---

## 📊 Measured Benchmarks

All numbers below are measured directly from the reproducible scripts in this repository (`eval_locomo.py`, `eval_all.py`, `loadtest.py`, `cost_report.py`) — zero synthetic cherry-picking.

### 1. Official LoCoMo Public Benchmark (`eval_locomo.py`)

Evaluated on Snap Research's official [`locomo10.json`](https://github.com/snap-research/locomo) (**10 long multi-session conversations, 5,882 turns, 1,536 answerable QAs** across Single-Hop, Temporal, Multi-Hop, and Open-Domain) using **pure deterministic SQLite WAL + FTS5 BM25 retrieval** (**zero vector DB, zero embeddings, zero LLM calls**, `p50 = 8.88 ms`, `p95 = 15.49 ms`):

| Top-K | Evidence Recall (Any-Hit) | Evidence Recall (All-Hit) | Session Recall | Avg Retrieved Tokens | Token Savings vs Full (33,243 tok) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

**Breakdown by LoCoMo Category (`Evidence Any-Hit Recall`):**
- **Temporal (`n=321`)**: `R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop (`n=841`)**: `R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop (`n=282`)**: `R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain (`n=92`)**: `R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *Note: This transparently evaluates the deterministic retrieval & compression layer (ground-truth evidence reachability upper bound, zero LLM calls), not end-to-end LLM-as-a-Judge QA generation accuracy.*

### 2. 200-Turn Long-Context Recall & Token Efficiency (`eval_all.py`)

Evaluated on `tests/fixtures/dialog_200.jsonl` (200 conversation turns, 50 planted facts/events/plans/preferences across 8 simulated days):

| Mode | Recall (50 Needles) | Contradiction Rate | Avg Tokens / Turn | Token Cost vs Full | Pack p50 Latency | 24h Idle LLM Calls |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` (last 5 turns + persona) | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full` (full history replay, 8k cap) | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%` (-83.1%)** | **`3 ms`** | **`0`** |

### 3. Concurrency, Scale & Memory Footprint (`loadtest.py`)

Measured on a real `hippo serve` process backed by an **8,001-event SQLite WAL database (`4.87 MB` on disk)** under **20 concurrent streaming clients × 100 requests**:

| Metric | Measured Result |
| :--- | :--- |
| Dataset & DB size | **8,001 events** in **`4.87 MB`** SQLite WAL (seeded in `0.99 s`) |
| On-disk `pack()` latency (cold re-retrieve) | `p50 = 34.31 ms` · `p95 = 56.02 ms` · `p99 = 58.62 ms` |
| On-disk `pack()` latency (warm D-block reuse) | `p50 = 33.23 ms` · `p95 = 35.82 ms` · `p99 = 49.10 ms` |
| 20-concurrency streaming TTFT (direct vs proxy) | Direct `p50 70 ms / p95 74 ms` → Proxy `p50 186 ms / p95 240 ms / p99 252 ms` |
| Error rate & SQLite lock contention | **`0.0%` errors** · **`0` `database is locked`** |
| Process peak RSS memory (`VmHWM`) | **`59 MB` peak** (`54 MB` at boot) — **no Qdrant, Chroma, Redis, or embedding GPU** |

### 4. Monthly API Cost Projection (`cost_report.py`)

Using measured `745` input tokens/turn + `250` output tokens/turn, `72%` KV prefix-cache hit rate (DeepSeek pricing `¥2.0 / ¥0.5 / ¥8.0` per 1M tokens, including amortized background memory extraction every 5 turns):

| Usage Tier | Turns / Day | Monthly Tokens | Est. Monthly Cost |
| :--- | :---: | :---: | :---: |
| **Light** | 20 | 597,000 | **¥2.13 / mo** (~$0.30) |
| **Medium** | 100 | 2,985,000 | **¥10.64 / mo** (~$1.48) |
| **Heavy** | 500 | 14,925,000 | **¥53.19 / mo** (~$7.40) |

<details>
<summary>Reproduce all four benchmarks locally</summary>

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```

</details>

---

## 🧩 MCP Server (Claude Code / Cursor / Codex)

`hippo-proxy` ships with a **zero-dependency stdio JSON-RPC 2.0 MCP server** (`hippo mcp`) backed by the exact same SQLite WAL database (`~/.hippo/mem.db`) as `hippo serve` — so you can inspect everything your coding agent remembers live on `/board`.

```bash
pip install hippo-proxy
hippo init

# Claude Code (one-liner)
claude mcp add hippo -- hippo mcp
```

**Cursor (`.cursor/mcp.json`) / Claude Desktop (`claude_desktop_config.json`):**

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

**Exposed Tools (7) & Resources (2):**
`hippo_remember` · `hippo_recall` (with optional prefix-stable `packed_context`) · `hippo_set_fact` · `hippo_facts` (current or `--at` historical) · `hippo_traits` · `hippo_pin` · `hippo_stats` · `hippo://stats` · `hippo://facts/<session>`.
See [`examples/mcp.md`](examples/mcp.md) for full Claude Code / Cursor / Claude Desktop / Codex CLI configs.

---

## ⚡ 60-Second Proxy Quickstart

### 1. Install & Start

```bash
pip install hippo-proxy
hippo init
hippo serve
```

That starts both endpoints in a single ~59 MB Python process:
- **OpenAI-compatible proxy**: `http://127.0.0.1:8787/v1`
- **Interactive Visual Memory Graph (`EN / 中文`)**: `http://127.0.0.1:8787/board`

### 2. Point Any Client at `http://127.0.0.1:8787/v1`

**OpenAI Python SDK (works with OpenAI, DeepSeek, OpenRouter, vLLM, etc.):**

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key="sk-...",  # forwarded to upstream; or set OPENAI_API_KEY / DEEPSEEK_API_KEY
)

resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "user", "content": "I live in Austin and I'm allergic to peanuts."}],
    extra_headers={"X-Hippo-Session": "alex"},
)
```

**100% Local Ollama (zero cloud calls):**

```bash
HIPPO_UPSTREAM__BASE_URL=http://127.0.0.1:11434/v1 \
HIPPO_UPSTREAM__MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__EXTRACT_MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__API_KEY=ollama \
hippo serve
```

**SillyTavern:** Set Chat Completion Source to `Custom (OpenAI-compatible)` → Base URL `http://127.0.0.1:8787/v1`. See [`examples/sillytavern.md`](examples/sillytavern.md) for per-character isolation via `X-Hippo-Session`.

---

## 🧠 Architecture: Zero Vector DB

Why no embeddings or vector database? For personal agents, coding companions, and roleplay sessions (thousands to tens of thousands of memories), embeddings add heavy RAM/GPU overhead, fuzzy false positives on dates/names/negations, and destroy LLM prompt prefix caching when retrieved chunks reshuffle every turn.

`hippo-proxy` replaces the vector stack with a deterministic, inspectable **SQLite WAL + FTS5 BM25** pipeline:

```mermaid
flowchart LR
    Client["OpenAI Client / SillyTavern / Ollama"] -->|POST /v1/chat/completions| Proxy["hippo serve<br/>(FastAPI Proxy)"]
    Agent["Claude Code / Cursor / Codex"] -->|stdio JSON-RPC 2.0| MCP["hippo mcp<br/>(Zero-Dep MCP Server)"]
    Proxy --> Pack["Prefix-Stable Context Packer<br/>A:Persona → B:Cards → C:Pinned/Facts → D:Memory → E:Dynamic → Anchor"]
    Pack --> Retrieve["3-Stage Retrieval<br/>L1 Entity/Time → L2 kw_index + FTS5 BM25 Rank → L3 Verbatim Drill"]
    MCP --> Retrieve
    Retrieve <--> DB[("SQLite WAL<br/>~/.hippo/mem.db")]
    Proxy -->|Stream SSE passthrough| LLM["Upstream LLM<br/>(OpenAI / DeepSeek / Ollama)"]
    Proxy -.->|Async fire-and-forget| Extract["Prescreen + Background Extractor<br/>+ Passive Self-Correction"]
    Extract -.-> DB
    HB["Local Heartbeat (0 LLM calls)<br/>Decay / Tier / Consolidate / Daily Backup"] -.-> DB
    DB --> Board["Bilingual Visual Graph (EN / 中文)<br/>http://127.0.0.1:8787/board"]
```

### Core Engineering Decisions
- **Prefix-Cache Friendly Layout (`A → B → C → D → E → Anchor`)**: Immutable/slow-changing blocks (Persona, Entity Cards, Pinned & Facts) sit at the front; volatile blocks (Retrieved Memories, Plans/Doubts/Mood, Minute-granularity Time Anchor) sit at the tail. Result-level D-block reuse avoids busting KV caches on multi-turn follow-ups.
- **SQLite FTS5 BM25 + Entity/Time Fusion**: L1 filters by entity/time scope; L2 fuses inverted `kw_index` hits with SQLite's native IDF-weighted `bm25(events_fts)` full-text score and Ebbinghaus decay weight; L3 drills back into verbatim utterances.
- **Ebbinghaus Forgetting Curve (`hot` / `warm` / `cold`)**: Memory half-life scales with initial importance (`w0`: 3d / 30d / 180d) and strengthens on every real recall (`recall_count`). Forgotten memories fall below `retrieve.min_weight` during casual chat, but explicit nostalgia queries ("before", "last year", "previously") penetrate cold storage — **forgetting ≠ deleting**.
- **Temporal Fact Ledger & Contradiction Resolution**: Single-valued facts (`city`, `employer`, etc.) supersede old values with `[valid_from, valid_to)` time intervals so you can query `hippo facts city --at 2026-03-01` with `0.000` active contradiction rate.
- **Verbatim Source Anchoring**: Extracted summaries are anchored to original user utterances (`raw`), preventing hallucinated memories from compounding across turns.
- **Graceful Budget Circuit Breaker**: Configurable daily token cap (`budget.daily_tokens`) degrades cleanly to `Persona + Pinned + Time Anchor` without breaking chat, and auto-recovers at midnight.
- **Zero-Cost Local Heartbeat & Daily Snapshots**: Background maintenance (`recompute`, structural `consolidate`, plan triggers, `VACUUM INTO` daily backups keeping 7 snapshots) runs 100% locally with **0 idle LLM calls**.

---

## 🌌 Interactive Visual Memory Graph

Open `http://127.0.0.1:8787/board` while `hippo serve` is running (auto-detects browser language with one-click **`EN / 中文`** toggle):
- **Persistent Layer (Blue)**: Entities, trait cards, and active temporal facts.
- **Pinned Layer (Gold)**: Hard-anchored memories (`hippo pin --event <id>`) that never decay.
- **Forgetting Pool (Teal)**: Episodic events stratified by live Ebbinghaus decay weight (`hot` / `warm` / `cold`).
- **Doubts Halo (Violet outer ring)**: Ambiguous references queued for throttled, non-intrusive clarification.
- **Built-in Operations**: Live search, node-edge inspection, extraction health metrics (`/stats`), one-click SQLite snapshot backups (`/backup`), and manual maintenance (`/maintain`).

---

## 🛠️ CLI Reference

```bash
hippo init                           # Create ~/.hippo/config.yaml, persona.md, and mem.db
hippo doctor                         # Verify Python >=3.11, SQLite FTS5 trigram, config, lexicon, prompts
hippo serve --port 8787              # Start OpenAI-compatible proxy (/v1) + visual board (/board)
hippo mcp [--session main]           # Start zero-dependency stdio MCP server (Claude Code / Cursor / Codex)
hippo remember "Allergic to peanuts" --pin
hippo recall "what am I allergic to" --raw --explain
hippo facts [key] [--at 2026-03-01]  # Inspect current or historical point-in-time facts
hippo traits [--entity Alex]         # Inspect evidence-backed entity trait cards
hippo pin --list                     # Manage pinned memories
hippo stats --budget --disk --heartbeat
hippo backup / hippo restore --latest
hippo consolidate --no-summary       # Local structural deduplication (0 LLM calls)
hippo recompute [--explain <id>]     # Inspect or recompute Ebbinghaus decay weights
```

---

## 🔌 DeepSeek Harness (DSH) Adapter

Looking for native sidebar integration, automatic process lifecycle management, and bundled Windows x64 runtime inside **DeepSeek Harness**?

Check out the official DSH adapter powered by this kernel:
👉 **[Shoren-Syi/dsh-plugin-xujie-memory](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)**

---

## 📄 License

[MIT](LICENSE)
