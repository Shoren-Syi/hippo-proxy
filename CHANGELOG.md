# Changelog

## 1.1.0

Major global-readiness release: **Zero-Dependency Native MCP Server**, **Bilingual EN / 中文 Visual Board & English NLP**, **SQLite FTS5 BM25 Hybrid Retrieval**, and **Official LoCoMo Public Benchmark**.

### Highlights
- **Native MCP Server (`hippo mcp`)**: Zero-dependency stdio JSON-RPC 2.0 server exposing 7 memory tools (`hippo_remember`, `hippo_recall`, `hippo_set_fact`, `hippo_facts`, `hippo_traits`, `hippo_pin`, `hippo_stats`) and 2 resources (`hippo://stats`, `hippo://facts/<session>`) for **Claude Code**, **Cursor**, **Claude Desktop**, and **Codex CLI** — sharing the same SQLite WAL database as `hippo serve`.
- **SQLite FTS5 BM25 Hybrid Retrieval**: Fused IDF-weighted SQLite `bm25(events_fts)` full-text ranking into L2 retrieval (`Store.fts_search_tokens` + `l2_search`), improving English & long-utterance recall dramatically while staying at ~9 ms p50 with zero vector DBs.
- **Official LoCoMo Public Benchmark (`hippo/tools/eval_locomo.py`)**: Reproducible evaluation on `snap-research/locomo` (`locomo10.json`: 10 conversations, 5,882 turns, 1,536 answerable QAs) achieving **76.2% Evidence Recall@20**, **95.8% Session Recall@20**, **96.2%–99.0% token savings**, and **8.88 ms p50 latency** (zero embeddings, zero LLM calls).
- **Native English & Global i18n**: Full `EN / 中文` toggle & browser auto-detect on `/board` (plus auto-hiding DSH-only QQ panel in standalone proxy mode), English prescreen rules (`lexicon.yaml`), English fact aliases (`fact_keys.yaml`), English stopword/stemming support, and case-insensitive word-boundary entity matching.

## 1.0.0

First standalone global PyPI release of **`hippo-proxy`** — extracted from the production-tested Hippo kernel (`M0`–`M78`, 1,100+ unit & integration tests) originally developed alongside [`dsh-plugin-xujie-memory`](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory).

### Highlights
- **Zero-Vector-DB SQLite Memory Proxy**: Single SQLite WAL file + FTS5 trigram index + 3-tier Ebbinghaus forgetting curve + temporal fact ledger + entity trait cards.
- **Built-in Interactive Visual Memory Graph**: `hippo serve` now serves both the OpenAI-compatible proxy (`/v1/chat/completions`) and the live visual memory field (`/board`, `/board/data`, `/stats`, `/backup`, `/maintain`).
- **Any OpenAI-Compatible LLM**: Works out of the box with OpenAI, DeepSeek, OpenRouter, Ollama, vLLM, LM Studio, and SillyTavern via `upstream:` config or `OPENAI_API_KEY` / `DEEPSEEK_API_KEY` / `HIPPO_API_KEY`.
- **Prefix-Cache Friendly Context Packing**: Stable A→B→C→D→E→Anchor layout keeps prompt prefixes intact (only ~745 tok/turn vs 4,412 tok/turn full replay in 200-turn benchmarks).
- **Timezone-Safe Everywhere**: Fixed plan timestamp formatting and scheduler/heartbeat tests to run cleanly in UTC and any IANA timezone.
