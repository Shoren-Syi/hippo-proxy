# Changelog

## 1.0.0

First standalone global PyPI release of **`hippo-proxy`** — extracted from the production-tested Hippo kernel (`M0`–`M78`, 1,100+ unit & integration tests) originally developed alongside [`dsh-plugin-xujie-memory`](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory).

### Highlights
- **Zero-Vector-DB SQLite Memory Proxy**: Single SQLite WAL file + FTS5 trigram index + 3-tier Ebbinghaus forgetting curve + temporal fact ledger + entity trait cards.
- **Built-in Interactive Visual Memory Graph**: `hippo serve` now serves both the OpenAI-compatible proxy (`/v1/chat/completions`) and the live visual memory field (`/board`, `/board/data`, `/stats`, `/backup`, `/maintain`).
- **Any OpenAI-Compatible LLM**: Works out of the box with OpenAI, DeepSeek, OpenRouter, Ollama, vLLM, LM Studio, and SillyTavern via `upstream:` config or `OPENAI_API_KEY` / `DEEPSEEK_API_KEY` / `HIPPO_API_KEY`.
- **Prefix-Cache Friendly Context Packing**: Stable A→B→C→D→E→Anchor layout keeps prompt prefixes intact (only ~745 tok/turn vs 4,412 tok/turn full replay in 200-turn benchmarks).
- **Timezone-Safe Everywhere**: Fixed plan timestamp formatting and scheduler/heartbeat tests to run cleanly in UTC and any IANA timezone.
