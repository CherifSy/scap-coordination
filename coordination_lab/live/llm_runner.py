"""Multi-provider LLM adapter (`google.genai`, `openai`, `anthropic`) for live SCAP runs.

Reads API credentials strictly from standard environment variables without logging secrets.
"""

from __future__ import annotations

import json
import os
from typing import Any


def detect_available_provider() -> str | None:
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return None


class LiveLLMClient:
    """Thin unified JSON-completion wrapper over installed google-genai / openai / anthropic SDKs."""

    def __init__(self, provider: str | None = None, model: str | None = None) -> None:
        self.provider = provider or detect_available_provider()
        if not self.provider:
            raise RuntimeError(
                "No LLM API key detected in environment. Set one of: "
                "GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY."
            )
        self.model = model or {
            "gemini": "gemini-2.5-flash",
            "openai": "gpt-4o-mini",
            "anthropic": "claude-3-5-sonnet-latest",
        }[self.provider]

    def complete_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        if self.provider == "gemini":
            from google import genai
            from google.genai import types

            client = genai.Client()
            resp = client.models.generate_content(
                model=self.model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    temperature=0.0,
                ),
            )
            return json.loads(resp.text)

        if self.provider == "openai":
            from openai import OpenAI

            client = OpenAI()
            resp = client.chat.completions.create(
                model=self.model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            return json.loads(resp.choices[0].message.content)

        if self.provider == "anthropic":
            import anthropic

            client = anthropic.Anthropic()
            resp = client.messages.create(
                model=self.model,
                max_tokens=2048,
                temperature=0.0,
                system=system_prompt + "\nRespond strictly with valid JSON.",
                messages=[{"role": "user", "content": user_prompt}],
            )
            return json.loads(resp.content[0].text)

        raise ValueError(f"Unsupported provider: {self.provider}")
