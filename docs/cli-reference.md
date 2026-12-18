# CLI Reference & Examples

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

## Examples

| Example | Description |
| :--- | :--- |
| [`examples/mcp.md`](../examples/mcp.md) | Claude Code, Cursor, Claude Desktop & Codex CLI setup + MCP tool reference |
| [`examples/openai_sdk.py`](../examples/openai_sdk.py) | Multi-turn OpenAI Python SDK example with `X-Hippo-Session` |
| [`examples/ollama_local.py`](../examples/ollama_local.py) | 100% local private memory loop powered by Ollama |
| [`examples/sillytavern.md`](../examples/sillytavern.md) | SillyTavern connection & per-character session isolation guide |
| [`examples/curl.sh`](../examples/curl.sh) | Minimal `curl` smoke test against `/v1/chat/completions` |
