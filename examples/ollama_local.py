"""100% Local Zero-Cloud Memory: Ollama + hippo-proxy (SQLite, no vector DB).

Setup:
    # 1. Pull a local model in Ollama
    ollama pull qwen2.5:14b

    # 2. Point hippo-proxy at Ollama via env vars (or ~/.hippo/config.yaml `upstream:`)
    hippo init
    HIPPO_UPSTREAM__BASE_URL=http://127.0.0.1:11434/v1 \
    HIPPO_UPSTREAM__MODEL=qwen2.5:14b \
    HIPPO_UPSTREAM__EXTRACT_MODEL=qwen2.5:14b \
    HIPPO_UPSTREAM__API_KEY=ollama \
    hippo serve

    # 3. Run this script & open http://127.0.0.1:8787/board to watch your memory graph grow
    python examples/ollama_local.py
"""

from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key="ollama",
)

resp = client.chat.completions.create(
    model="qwen2.5:14b",
    messages=[{"role": "user", "content": "Remember that my homelab runs Proxmox on two ThinkCentre M720q nodes."}],
    extra_headers={"X-Hippo-Session": "homelab"},
)
print(resp.choices[0].message.content)
