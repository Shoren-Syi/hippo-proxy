<div align="center">

<img src="docs/assets/hero-banner.svg" alt="hippo-proxy — Zero-Vector-DB SQLite Memory Proxy, Native MCP Server & Live 3D Memory Graph" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

**English** · [简体中文](README.zh-CN.md)

[Why hippo-proxy](#-why-hippo-proxy) · [Quickstart](#-60-second-quickstart) · [Benchmarks](#-measured-benchmarks) · [Architecture](#-architecture-zero-vector-db) · [3D Visual Graph](#-interactive-visual-memory-graph) · [CLI](#-cli-reference--examples) · [DSH Adapter](#-deepseek-harness-dsh-adapter)

<br />

Change **one line (`base_url`)** for any OpenAI-compatible app — or run **`hippo mcp`** for **Claude Code, Cursor, Claude Desktop & Codex CLI**.<br />
Powered by a **single SQLite WAL file**, **FTS5 BM25 fusion**, **Ebbinghaus forgetting curves**, and **prefix-cache-friendly context packing**.

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy live interactive 3D memory graph" width="100%" />
  <p><sub>Live capture from <code>http://127.0.0.1:8787/board</code> — bilingual <code>EN / 中文</code> 3-layer memory field (Persistent · Pinned · Forgetting) + outer Doubts halo, served directly by <code>hippo serve</code></sub></p>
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
  <img src="docs/assets/metrics-strip.svg" alt="Key measured metrics: 59 MB Peak RAM, 8.88 ms p50 FTS5, 96.2% Token Savings, 0 Idle LLM Calls" width="100%" />
</div>

---

## ✨ Why `hippo-proxy`?

Most LLM memory layers force you to deploy a vector database, run an embedding model, and accept fuzzy recall that breaks prompt prefix caching on every turn. For personal agents, coding companions, and long-running roleplay (thousands to tens of thousands of memories), **deterministic SQLite beats heavy vector stacks on cost, speed, and debuggability**.

| Capability | Full History Replay | Vector DB + Embeddings | **`hippo-proxy` (SQLite WAL + FTS5)** |
| :--- | :--- | :--- | :--- |
| **Runtime Footprint** | Stateless (blows up prompt cost) | Docker + Qdrant/Chroma + Embedder (GBs) | **1 SQLite file · `59 MB` peak RAM · 0 GPU** |
| **KV Prefix Cache** | Preserved until truncation | **Broken** (shuffled chunks bust cache) | **Preserved (~72% hit)** via `A→B→C→D→E` packing |
| **Dates, Names & Negations** | Exact within window | Fuzzy cosine false positives | **Deterministic** FTS5 BM25 + temporal ledger |
| **Forgetting & Time Travel** | Hard cutoff truncation | Flat Top-K (stale noise piles up) | **Ebbinghaus curve** (`hot/warm/cold`) + `--at` query |
| **Integration Effort** | None | SDK rewrite & custom pipeline | **1-line `base_url`** or **`hippo mcp`** |
| **Inspectability** | Raw JSON scroll | Opaque float vectors | **Built-in live 3D `/board`** + verbatim source drill |

### Highlights

<table>
<tr>
<td width="50%" valign="top">

**🧩 Dual Mode: Proxy + Native MCP**
Drop-in OpenAI-compatible proxy (`hippo serve`) for DeepSeek, OpenAI, OpenRouter, Ollama, vLLM & SillyTavern — plus a zero-dependency stdio JSON-RPC 2.0 MCP server (`hippo mcp`) sharing the exact same SQLite WAL file.

</td>
<td width="50%" valign="top">

**⚡ Prefix-Cache Friendly Packing**
Orders prompt context as `A:Persona → B:Cards → C:Pinned/Facts → D:Memory → E:Dynamic → Anchor`, with result-level D-block reuse so multi-turn follow-ups keep upstream KV caches warm.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**⏳ Ebbinghaus Decay & Nostalgia Penetration**
Half-life scales with importance (`3d / 30d / 180d`) and strengthens on real recalls. Casual chat filters cold noise, while explicit recall (*"before"*, *"last year"*) reaches cold storage — **forgetting ≠ deleting**.

</td>
<td width="50%" valign="top">

**📜 Temporal Fact Ledger (`0.000` Contradictions)**
Single-valued facts (`city`, `employer`, `allergy`) supersede old entries with `[valid_from, valid_to)` intervals, letting you run point-in-time queries like `hippo facts city --at 2026-03-01`.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**🔒 Verbatim Anchoring & Budget Breaker**
Extracted memories stay anchored to original utterances (`raw`) to prevent compounding hallucinations. Configurable daily token limits degrade gracefully without breaking chat.

</td>
<td width="50%" valign="top">

**🌌 Live Bilingual 3D Board & 0-Cost Heartbeat**
Explore, search, pin, back up (`VACUUM INTO` daily snapshots), and maintain memories visually at `/board` (`EN / 中文`). Background maintenance runs 100% locally with **0 idle LLM calls**.

</td>
</tr>
</table>

---

## ⚡ 60-Second Quickstart

Install once and initialize `~/.hippo/`:

```bash
pip install hippo-proxy
hippo init
```

### Option A — Native MCP Server (Claude Code / Cursor / Claude Desktop / Codex)

Give your coding agent persistent, inspectable long-term memory backed by `~/.hippo/mem.db`:

```bash
# Claude Code (one-liner)
claude mcp add hippo -- hippo mcp
```

<details>
<summary>Configure Cursor, Claude Desktop, or OpenAI Codex CLI</summary>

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

**OpenAI Codex CLI (`~/.codex/config.toml`):**

```toml
[mcp_servers.hippo]
command = "hippo"
args = ["mcp", "--session", "codex"]
```

**Exposed Tools (7) & Resources (2):**
`hippo_remember` · `hippo_recall` (with prefix-stable `packed_context`) · `hippo_set_fact` · `hippo_facts` (current or `--at` historical) · `hippo_traits` · `hippo_pin` · `hippo_stats` · `hippo://stats` · `hippo://facts/<session>`.
Full guide: [`examples/mcp.md`](examples/mcp.md).

</details>

> [!TIP]
> You can run `hippo mcp` and `hippo serve` simultaneously — SQLite WAL handles concurrent reads/writes cleanly so you can watch everything your coding agent remembers live on `http://127.0.0.1:8787/board`.

### Option B — OpenAI-Compatible Memory Proxy (Any LLM App)

Start both the proxy (`/v1`) and visual board (`/board`) in a single ~59 MB Python process:

```bash
hippo serve
```

Point any OpenAI-compatible client at `http://127.0.0.1:8787/v1`:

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

<details>
<summary>100% Local Ollama (zero cloud calls) & SillyTavern setup</summary>

**Local Ollama:**

```bash
HIPPO_UPSTREAM__BASE_URL=http://127.0.0.1:11434/v1 \
HIPPO_UPSTREAM__MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__EXTRACT_MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__API_KEY=ollama \
hippo serve
```

**SillyTavern:** Set Chat Completion Source to `Custom (OpenAI-compatible)` → Base URL `http://127.0.0.1:8787/v1`. See [`examples/sillytavern.md`](examples/sillytavern.md) for per-character isolation via `X-Hippo-Session`.

</details>

---

## 📊 Measured Benchmarks

All numbers below are measured directly from reproducible scripts in this repository (`eval_locomo.py`, `eval_all.py`, `loadtest.py`, `cost_report.py`) — zero synthetic cherry-picking.

### 1. Official LoCoMo Public Benchmark (`eval_locomo.py`)

Evaluated on Snap Research's official [`locomo10.json`](https://github.com/snap-research/locomo) (**10 long multi-session conversations · 5,882 turns · 1,536 answerable QAs**) using **pure deterministic SQLite WAL + FTS5 BM25 retrieval** (**zero vector DB, zero embeddings, zero LLM calls**, `p50 = 8.88 ms`, `p95 = 15.49 ms`):

| Top-K | Evidence Recall (Any-Hit) | Evidence Recall (All-Hit) | Session Recall | Avg Retrieved Tokens | Token Savings vs Full (`33,243` tok) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

<details>
<summary>Breakdown by LoCoMo QA category (Temporal · Multi-Hop · Single-Hop · Open-Domain)</summary>

- **Temporal (`n=321`)**: `R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop (`n=841`)**: `R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop (`n=282`)**: `R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain (`n=92`)**: `R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *Note: This transparently evaluates the deterministic retrieval & compression layer (ground-truth evidence reachability upper bound, zero LLM calls), not end-to-end LLM-as-a-Judge QA generation accuracy.*

</details>

### 2. 200-Turn Long-Context Recall & Token Efficiency (`eval_all.py`)

Evaluated on `tests/fixtures/dialog_200.jsonl` (200 turns, 50 planted facts/events/plans/preferences across 8 simulated days):

| Mode | Recall (50 Needles) | Contradiction Rate | Avg Tokens / Turn | Token Cost vs Full | Pack p50 Latency | 24h Idle LLM Calls |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` (last 5 turns + persona) | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full` (full history replay, 8k cap) | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%` (-83.1%)** | **`3 ms`** | **`0`** |

### 3. Concurrency, Scale & Monthly Cost (`loadtest.py` & `cost_report.py`)

Measured on a real `hippo serve` process backed by an **8,001-event SQLite WAL database (`4.87 MB` on disk)** under **20 concurrent streaming clients × 100 requests**, plus monthly DeepSeek API cost projection (`745` in / `250` out tokens, `72%` prefix-cache hit rate, amortized background extraction every 5 turns):

| Metric | Measured Result |
| :--- | :--- |
| Dataset & DB footprint | **8,001 events** in **`4.87 MB`** SQLite WAL (seeded in `0.99 s`) |
| On-disk `pack()` latency | Cold `p50 34.31 ms / p95 56.02 ms` · Warm D-block reuse `p50 33.23 ms / p95 35.82 ms` |
| 20-concurrency streaming TTFT | Direct `p50 70 ms / p95 74 ms` → Proxy `p50 186 ms / p95 240 ms / p99 252 ms` |
| Stability & lock contention | **`0.0%` errors** · **`0` `database is locked`** |
| Peak process memory (`VmHWM`) | **`59 MB` peak** (`54 MB` at boot) — zero Qdrant, Chroma, Redis, or GPU |
| Est. monthly API cost | **Light** (20/day): **¥2.13 (~$0.30)** · **Medium** (100/day): **¥10.64 (~$1.48)** · **Heavy** (500/day): **¥53.19 (~$7.40)** |

<details>
<summary>🧪 Reproduce all four benchmarks locally</summary>

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```

</details>

---

## 🧠 Architecture: Zero Vector DB

`hippo-proxy` replaces the heavy vector stack with a deterministic, inspectable **SQLite WAL + FTS5 BM25** pipeline:

```mermaid
flowchart LR
    Client["OpenAI Client / SillyTavern / Ollama"] -->|POST /v1/chat/completions| Proxy["hippo serve<br/>(FastAPI Proxy)"]
    Agent["Claude Code / Cursor / Codex"] -->|stdio JSON-RPC 2.0| MCP["hippo mcp<br/>(Zero-Dep MCP Server)"]
    Proxy --> Pack["Prefix-Stable Context Packer<br/>A:Persona → B:Cards → C:Pinned/Facts → D:Memory → E:Dynamic → Anchor"]
    Pack --> Retrieve["3-Stage Retrieval<br/>L1 Entity/Time → L2 kw_index + FTS5 BM25 → L3 Verbatim Drill"]
    MCP --> Retrieve
    Retrieve <--> DB[("SQLite WAL<br/>~/.hippo/mem.db")]
    Proxy -->|SSE Stream Passthrough| LLM["Upstream LLM<br/>(OpenAI / DeepSeek / Ollama)"]
    Proxy -.->|Async Fire-and-Forget| Extract["Prescreen + Background Extractor<br/>+ Passive Self-Correction"]
    Extract -.-> DB
    HB["Local Heartbeat (0 LLM calls)<br/>Decay / Tier / Consolidate / Daily Backup"] -.-> DB
    DB --> Board["Bilingual 3D Visual Graph (EN / 中文)<br/>http://127.0.0.1:8787/board"]

    classDef blue fill:#101a30,stroke:#83aaff,color:#dbe8ff,stroke-width:1.5px;
    classDef gold fill:#241d11,stroke:#efc683,color:#fef3c7,stroke-width:1.5px;
    classDef teal fill:#0e2224,stroke:#73d6c9,color:#ccfbf1,stroke-width:1.5px;
    classDef violet fill:#1c1630,stroke:#b49cff,color:#ede9fe,stroke-width:1.5px;

    class Proxy,MCP,Board blue;
    class DB,Pack gold;
    class Retrieve,HB teal;
    class Extract,LLM violet;
```

### Core Engineering Decisions

- **Prefix-Cache Friendly Layout (`A → B → C → D → E → Anchor`)**: Slow-changing blocks (Persona, Entity Cards, Pinned & Facts) stay fixed at the front; volatile blocks (Retrieved Memories, Plans/Doubts/Mood, Minute-granularity Time Anchor) stay at the tail. Result-level D-block reuse preserves KV caches on multi-turn follow-ups.
- **3-Stage Hybrid Retrieval**: L1 scopes by entity and time window; L2 fuses inverted `kw_index` hits with SQLite's native IDF-weighted `bm25(events_fts)` full-text score and live Ebbinghaus weight; L3 drills back into verbatim utterances.
- **Ebbinghaus Forgetting Curve (`hot` / `warm` / `cold`)**: Half-life scales with initial importance (`w0`: 3d / 30d / 180d) and strengthens on every recall (`recall_count`). Explicit nostalgia cues penetrate cold storage without losing history.
- **Temporal Fact Ledger**: Single-valued facts evolve via `[valid_from, valid_to)` intervals, achieving `0.000` active contradiction rate with full historical rollback.
- **Graceful Budget Circuit Breaker**: Daily token caps (`budget.daily_tokens`) degrade smoothly to `Persona + Pinned + Time Anchor` and auto-recover at midnight.
- **Zero-Cost Local Heartbeat**: Weight recomputation, structural deduplication, plan triggers, and daily `VACUUM INTO` backups (retaining 7 snapshots) execute locally with **0 idle LLM calls**.

---

## 🌌 Interactive Visual Memory Graph

Open `http://127.0.0.1:8787/board` while `hippo serve` is running (auto-detects browser language with one-click **`EN / 中文`** toggle):

| Layer | Visual Accent | What Lives Here |
| :--- | :---: | :--- |
| **Persistent Layer** | 🔵 Blue (`#83aaff`) | Entities, evidence-backed trait cards, and active temporal facts |
| **Pinned Layer** | 🟡 Gold (`#efc683`) | Hard-anchored memories (`hippo pin --event <id>`) that never decay |
| **Forgetting Pool** | 🟢 Teal (`#73d6c9`) | Episodic events stratified by live Ebbinghaus decay weight (`hot` / `warm` / `cold`) |
| **Doubts Halo** | 🟣 Violet (`#b49cff`) | Ambiguous references queued on the outer ring for throttled, non-intrusive clarification |

Also includes live full-text search, node-edge drilldown, extraction health metrics (`/stats`), one-click hot SQLite snapshots (`/backup`), and manual maintenance (`/maintain`).

---

## 🛠️ CLI Reference & Examples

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

| Example | Description |
| :--- | :--- |
| [`examples/mcp.md`](examples/mcp.md) | Claude Code, Cursor, Claude Desktop & Codex CLI setup + MCP tool reference |
| [`examples/openai_sdk.py`](examples/openai_sdk.py) | Multi-turn OpenAI Python SDK example with `X-Hippo-Session` |
| [`examples/ollama_local.py`](examples/ollama_local.py) | 100% local private memory loop powered by Ollama |
| [`examples/sillytavern.md`](examples/sillytavern.md) | SillyTavern connection & per-character session isolation guide |
| [`examples/curl.sh`](examples/curl.sh) | Minimal `curl` smoke test against `/v1/chat/completions` |

---

## 🔌 DeepSeek Harness (DSH) Adapter

Looking for native sidebar integration, automatic process lifecycle management, and a bundled Windows x64 runtime inside **DeepSeek Harness**?

Check out the official DSH adapter powered by this kernel:
👉 **[Shoren-Syi/dsh-plugin-xujie-memory](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)**

---

## 🤝 Contributing & Community

Contributions, bug reports, and benchmark ideas are very welcome!

- Read [`CONTRIBUTING.md`](CONTRIBUTING.md) for local development setup and testing guidelines.
- Check [`CHANGELOG.md`](CHANGELOG.md) for release notes.
- Report security issues privately following [`SECURITY.md`](SECURITY.md).

## 📄 License

Released under the [MIT License](LICENSE).
