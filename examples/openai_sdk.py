"""Minimal hippo-proxy example using the official OpenAI Python SDK.

Works with OpenAI, DeepSeek, OpenRouter, Ollama, vLLM, or any OpenAI-compatible API:

    # Terminal 1: initialize & start the local memory proxy + visual board
    pip install hippo-proxy
    hippo init
    hippo serve
    # -> OpenAI API:   http://127.0.0.1:8787/v1
    # -> Visual Board: http://127.0.0.1:8787/board

    # Terminal 2: run this script
    pip install openai
    export OPENAI_API_KEY="sk-..."   # or DEEPSEEK_API_KEY / HIPPO_API_KEY
    python examples/openai_sdk.py
"""

import os
from openai import OpenAI

BASE_URL = os.environ.get("HIPPO_BASE_URL", "http://127.0.0.1:8787/v1")
API_KEY = (
    os.environ.get("OPENAI_API_KEY")
    or os.environ.get("DEEPSEEK_API_KEY")
    or os.environ.get("HIPPO_API_KEY")
    or "sk-placeholder"
)
MODEL = os.environ.get("HIPPO_MODEL", "deepseek-chat")

client = OpenAI(base_url=BASE_URL, api_key=API_KEY)

# 1. Share facts / preferences (extracted asynchronously in the background)
r1 = client.chat.completions.create(
    model=MODEL,
    messages=[{"role": "user", "content": "Hi, I'm Alex. I live in Austin and I'm allergic to peanuts."}],
    extra_headers={"X-Hippo-Session": "demo"},
)
print("Turn 1:", r1.choices[0].message.content)

# 2. Later in the conversation (or in a fresh session), hippo packs relevant memories automatically
r2 = client.chat.completions.create(
    model=MODEL,
    messages=[{"role": "user", "content": "Where do I live, and what food should I avoid?"}],
    extra_headers={"X-Hippo-Session": "demo"},
)
print("Turn 2:", r2.choices[0].message.content)
