# Using `hippo-proxy` as a Native MCP Server (`hippo mcp`)

`hippo-proxy >= 1.1.0` includes a **zero-dependency stdio JSON-RPC 2.0 MCP server** (`hippo mcp`) that shares the exact same SQLite WAL database (`~/.hippo/mem.db`) as `hippo serve` and the live 3D visual board (`/board`).

> [!TIP]
> You can run `hippo mcp` (inside Claude Code / Cursor / Claude Desktop) **and** `hippo serve` (visual board at `http://127.0.0.1:8787/board`) at the same time — SQLite WAL handles concurrent reads and writes cleanly.

## 1. Install & Initialize

```bash
pip install hippo-proxy
hippo init
```

## 2. Connect Your Client

### Claude Code (1-liner)

```bash
claude mcp add hippo -- hippo mcp
```

Or specify a custom workspace/session:

```bash
claude mcp add hippo -- hippo mcp --dir ~/.hippo --session coding
```

### Cursor (`.cursor/mcp.json` or global `~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "hippo": {
      "command": "hippo",
      "args": ["mcp", "--session", "cursor"]
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "hippo": {
      "command": "hippo",
      "args": ["mcp"]
    }
  }
}
```

### OpenAI Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.hippo]
command = "hippo"
args = ["mcp", "--session", "codex"]
```

## 3. Exposed MCP Tools & Resources

| Tool | Description |
| :--- | :--- |
| `hippo_remember` | Store an episodic memory with optional keywords, importance weight (`w0`), and `pin=true` (never decays). |
| `hippo_recall` | Retrieve relevant memories using L1 Entity/Time + L2 SQLite FTS5 BM25 + Ebbinghaus ranking, with optional prefix-stable `packed_context`. |
| `hippo_set_fact` | Write or supersede a temporal single-valued fact (`city`, `employer`, `allergy`, etc.) with automatic `[valid_from, valid_to)` history and `0.000` contradictions. |
| `hippo_facts` | Query current active facts or historical point-in-time facts (`at="2026-03-01"`). |
| `hippo_traits` | Inspect evidence-backed entity trait cards (people, projects, preferences). |
| `hippo_pin` | List pinned core memories or toggle pin/unpin on an event ID. |
| `hippo_stats` | Inspect SQLite database counts, file size, and active sessions. |

**Resources:**
- `hippo://stats` — live JSON snapshot of memory counts and DB size
- `hippo://facts/<session>` — active temporal facts for a given session
