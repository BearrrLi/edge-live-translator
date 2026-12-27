"""Measure DeepSeek translation latency in isolation.

Prints the time to the first token (mostly network + server scheduling) and the
total time (first token + model generation). Run it from the project root:

    .venv/Scripts/python.exe tools/probe_deepseek.py [model]
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from openai import AsyncOpenAI

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core.config import CONFIG_PATH, deepseek_extra_body, load_api_key, read_json_file  # noqa: E402
from core.prompts import build_system_prompt  # noqa: E402


def load_config() -> dict:
    return read_json_file(CONFIG_PATH)


async def main() -> None:
    config = load_config()
    api_key = load_api_key(config)
    base_url = os.getenv("DEEPSEEK_BASE_URL") or str(config.get("deepseek_base_url", "https://api.deepseek.com"))
    model = (
        sys.argv[1]
        if len(sys.argv) > 1
        else os.getenv("DEEPSEEK_MODEL") or str(config.get("deepseek_model", "deepseek-flash"))
    )

    if not api_key:
        print("No DeepSeek API key found in the environment or secrets.json.")
        sys.exit(1)

    client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=30.0)
    text = "The microphone quality is poor and the speaker talks very fast."
    started = time.monotonic()
    first_token_at = None
    chunks = 0
    print(f"model: {model}")
    stream = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": build_system_prompt("简体中文")},
            {"role": "user", "content": text},
        ],
        temperature=0.0,
        max_tokens=200,
        stream=True,
        extra_body=deepseek_extra_body(model),
    )
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            if first_token_at is None:
                first_token_at = time.monotonic()
            chunks += 1
    total = time.monotonic() - started
    first = (first_token_at - started) if first_token_at is not None else total
    print(f"time to first token: {first:.2f}s")
    print(f"total:              {total:.2f}s  ({chunks} content chunks)")


if __name__ == "__main__":
    asyncio.run(main())
