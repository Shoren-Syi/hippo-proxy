# Architecture & Visual Board

`hippo-proxy` replaces heavy vector stacks with a deterministic, inspectable **SQLite WAL + FTS5 BM25** pipeline.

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
```

## Core Engineering Decisions

- **Prefix-Cache Friendly Layout (`A → B → C → D → E → Anchor`)**: Slow-changing blocks (Persona, Entity Cards, Pinned & Facts) stay fixed at the front; volatile blocks (Retrieved Memories, Plans/Doubts/Mood, Minute-granularity Time Anchor) stay at the tail. Result-level D-block reuse preserves KV caches on multi-turn follow-ups.
- **3-Stage Hybrid Retrieval**: L1 scopes by entity and time window; L2 fuses inverted `kw_index` hits with SQLite's native IDF-weighted `bm25(events_fts)` full-text score and live Ebbinghaus weight; L3 drills back into verbatim utterances.
- **Ebbinghaus Forgetting Curve (`hot` / `warm` / `cold`)**: Half-life scales with initial importance (`w0`: 3d / 30d / 180d) and strengthens on every recall (`recall_count`). Explicit nostalgia cues penetrate cold storage without losing history.
- **Temporal Fact Ledger**: Single-valued facts evolve via `[valid_from, valid_to)` intervals, achieving `0.000` active contradiction rate with full historical rollback.
- **Graceful Budget Circuit Breaker**: Daily token caps (`budget.daily_tokens`) degrade smoothly to `Persona + Pinned + Time Anchor` and auto-recover at midnight.
- **Zero-Cost Local Heartbeat**: Weight recomputation, structural deduplication, plan triggers, and daily `VACUUM INTO` backups (retaining 7 snapshots) execute locally with **0 idle LLM calls**.

## Interactive Visual Memory Graph (`/board`)

Open `http://127.0.0.1:8787/board` while `hippo serve` is running (one-click **`EN / 中文`** toggle):

| Layer | Visual Accent | What Lives Here |
| :--- | :---: | :--- |
| **Persistent Layer** | Blue (`#83aaff`) | Entities, evidence-backed trait cards, and active temporal facts |
| **Pinned Layer** | Gold (`#efc683`) | Hard-anchored memories (`hippo pin --event <id>`) that never decay |
| **Forgetting Pool** | Teal (`#73d6c9`) | Episodic events stratified by live Ebbinghaus decay weight (`hot` / `warm` / `cold`) |
| **Doubts Halo** | Violet (`#b49cff`) | Ambiguous references queued on the outer ring for throttled clarification |

| Full Memory Field (English) | Node Detail Inspector |
| :---: | :---: |
| ![Full Memory Field (English)](./memory-dashboard-en.png) | ![Node Detail Inspector](./board-detail.png) |

| Full Memory Field (Chinese) | Memory List Explorer |
| :---: | :---: |
| ![Full Memory Field (Chinese)](./memory-dashboard.png) | ![Memory List Explorer](./board-list.png) |
