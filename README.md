<div align="center">

<img src="docs/assets/hero-banner.svg" alt="hippo-proxy — Zero-Vector-DB SQLite Memory Proxy, Native MCP Server & Live 3D Memory Graph" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

**English** · [简体中文](README.zh-CN.md)

[Why hippo-proxy](#-why-hippo-proxy) · [Quickstart](#-60-second-quickstart) · [Benchmarks](docs/benchmarks.md) · [Architecture](docs/architecture.md) · [CLI & Examples](docs/cli-reference.md)

Change **one line (`base_url`)** for any OpenAI-compatible app — or run **`hippo mcp`** for **Claude Code, Cursor, Claude Desktop & Codex CLI**.

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy live interactive 3D memory graph" width="100%" />
  <p><sub>Live 3D memory graph at <code>http://127.0.0.1:8787/board</code> (<code>EN / 中文</code>) served directly by <code>hippo serve</code></sub></p>
</div>

<div align="center">
  <img src="docs/assets/metrics-strip.svg" alt="59 MB Peak RAM, 8.88 ms p50 FTS5, 96.2% Token Savings, 0 Idle LLM Calls" width="100%" />
</div>

---

## Why `hippo-proxy`?

For personal agents, coding companions, and long-running chats, **deterministic SQLite WAL + FTS5 BM25 beats heavy vector DBs on cost, speed, and prefix-cache stability**:

| Capability | Vector DB + Embeddings | **`hippo-proxy` (SQLite WAL + FTS5)** |
| :--- | :--- | :--- |
| **Footprint** | Docker + Vector DB + Embedder (GBs) | **1 SQLite file · `59 MB` peak RAM · 0 GPU** |
| **KV Prefix Cache** | Broken on dynamic chunking | **Preserved (~72% hit)** via `A→B→C→D→E` packing |
| **Temporal Facts** | Fuzzy cosine false positives | **Deterministic ledger** (`0.000` contradictions, `--at`) |
| **Maintenance** | Background LLM re-indexing | **Ebbinghaus curve + 0 idle LLM calls** |

## 60-Second Quickstart

```bash
pip install hippo-proxy
hippo init
```

### Option A — Native MCP Server (Claude Code / Cursor / Codex)

```bash
claude mcp add hippo -- hippo mcp
```

Exposes 7 tools (`hippo_remember`, `hippo_recall`, `hippo_set_fact`, `hippo_facts`, `hippo_traits`, `hippo_pin`, `hippo_stats`) and 2 resources (`hippo://stats`, `hippo://facts/<session>`). See [`examples/mcp.md`](examples/mcp.md) for Cursor, Claude Desktop, and Codex CLI configs.

### Option B — OpenAI-Compatible Memory Proxy

```bash
hippo serve   # Proxy on /v1 + live 3D graph on /board
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="sk-...")
resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "user", "content": "I live in Austin and I'm allergic to peanuts."}],
    extra_headers={"X-Hippo-Session": "alex"},
)
```

## Documentation (`docs/`)

- **[Measured Benchmarks](docs/benchmarks.md)** — LoCoMo (`R@20 = 76.2%`, `96.2%` token savings), 200-turn recall (`100%` / `-83.1%` tokens), and 20-concurrency load tests (`0.0%` errors).
- **[Architecture & 3D Board](docs/architecture.md)** — `A→B→C→D→E` packing, 3-stage hybrid retrieval, Ebbinghaus decay, and `/board` screenshots.
- **[CLI Reference & Examples](docs/cli-reference.md)** — Full CLI commands, Ollama local setup, and SillyTavern guide.
- **[DSH Adapter](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)** — Official DeepSeek Harness plugin powered by this kernel.

## Contributing & License

See [`CONTRIBUTING.md`](CONTRIBUTING.md), [`CHANGELOG.md`](CHANGELOG.md), and [`SECURITY.md`](SECURITY.md). Released under the [MIT License](LICENSE).
