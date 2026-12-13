# Using hippo-proxy with SillyTavern

Give any SillyTavern character persistent, human-like long-term memory with Ebbinghaus forgetting curves, entity cards, temporal facts, and a live interactive 3D memory graph — **without setting up Chroma, Qdrant, or embedding models**.

## 1. Start the local proxy

```bash
pip install hippo-proxy
hippo init
hippo serve --port 8787
```

Your proxy is now live at:
- **OpenAI API**: `http://127.0.0.1:8787/v1`
- **Visual Memory Graph**: `http://127.0.0.1:8787/board`

## 2. Connect SillyTavern

1. Open SillyTavern → click the **API Connections** (plug icon) tab.
2. Set **API** to `Chat Completion`.
3. Set **Chat Completion Source** to `Custom (OpenAI-compatible)`.
4. Fill in:

| Field | Value |
| :--- | :--- |
| **Custom Endpoint (Base URL)** | `http://127.0.0.1:8787/v1` |
| **API Key** | Your upstream key (`sk-...`), or any non-empty string if configured in `~/.hippo/config.yaml` / Ollama |
| **Model** | Your upstream model (e.g. `deepseek-chat`, `gpt-4o-mini`, `qwen2.5:14b`) |

5. Click **Connect**.

## 3. Character / Session Isolation

By default, `hippo-proxy` separates episodic events, plans, and doubts per session via the `X-Hippo-Session` HTTP header (and shares user-level persistent facts/traits across sessions when `retrieve.cross_session: true`).

To isolate each character's episodic timeline in SillyTavern:
- Add a Custom Header `X-Hippo-Session: <character-name>` per preset/connection profile, or toggle `retrieve.cross_session: false` in `~/.hippo/config.yaml` for strict per-character isolation.

## 4. Inspect & Pin Memories Live

Open `http://127.0.0.1:8787/board` in your browser while chatting to inspect:
- **Persistent** layer (facts & entities)
- **Pinned** layer (never decays; use `hippo pin --event <id>`)
- **Forgetting** pool (Ebbinghaus half-life weighted events)
- **Doubts** outer ring (ambiguous details queued for natural clarification)
