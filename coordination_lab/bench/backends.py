"""Agent backend profiles (reproducible stochastic simulator + live OpenAI-compatible adapter)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import urllib.request
from typing import Any


@dataclass(frozen=True)
class AgentProfile:
    """Mechanistic parameters applied identically across B0, B1, B2, and T1.

    Crucial fairness invariant:
    - All 4 coordination systems share the exact same underlying agent error rates and costs.
    - T1 explicitly pays `scap_protocol_overhead_tokens` and `arbiter_overhead_ms` so coordination
      tax is measured honestly rather than hidden.
    """

    name: str
    p_local_bug: float
    p_missed_chat_update: float
    p_context_loss_on_summary: float
    p_sycophancy: float
    step_latency_ms: float
    base_tokens_per_step: int
    context_growth_tokens_per_step: int
    chat_board_tokens_per_msg: int
    scap_protocol_overhead_tokens: int
    arbiter_overhead_ms: float


PROFILES: dict[str, AgentProfile] = {
    # Realistic frontier LLM baseline (strong solo coder, moderate chat/sycophancy drift)
    "realistic_frontier": AgentProfile(
        name="realistic_frontier",
        p_local_bug=0.04,
        p_missed_chat_update=0.28,
        p_context_loss_on_summary=0.25,
        p_sycophancy=0.38,
        step_latency_ms=800.0,
        base_tokens_per_step=900,
        context_growth_tokens_per_step=240,
        chat_board_tokens_per_msg=220,
        scap_protocol_overhead_tokens=260,
        arbiter_overhead_ms=140.0,
    ),
    # Stronger / lower-noise model regime (tests whether SCAP is still worth it when chat is cleaner)
    "strong_low_noise": AgentProfile(
        name="strong_low_noise",
        p_local_bug=0.02,
        p_missed_chat_update=0.10,
        p_context_loss_on_summary=0.10,
        p_sycophancy=0.15,
        step_latency_ms=1100.0,
        base_tokens_per_step=1100,
        context_growth_tokens_per_step=300,
        chat_board_tokens_per_msg=240,
        scap_protocol_overhead_tokens=280,
        arbiter_overhead_ms=160.0,
    ),
    # Smaller / faster / noisier worker model regime
    "noisy_fast_model": AgentProfile(
        name="noisy_fast_model",
        p_local_bug=0.08,
        p_missed_chat_update=0.45,
        p_context_loss_on_summary=0.42,
        p_sycophancy=0.55,
        step_latency_ms=350.0,
        base_tokens_per_step=650,
        context_growth_tokens_per_step=150,
        chat_board_tokens_per_msg=180,
        scap_protocol_overhead_tokens=240,
        arbiter_overhead_ms=110.0,
    ),
}


class LiveOpenAICompatibleBackend:
    """Zero-dependency live LLM adapter (reads API credentials strictly from environment).

    Set `OPENAI_API_KEY` (and optionally `OPENAI_BASE_URL` / `OPENAI_MODEL`) in your shell
    to plug live models into custom SCAP experiments.
    """

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key_env: str = "OPENAI_API_KEY",
        timeout_seconds: float = 30.0,
    ) -> None:
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds

    def is_configured(self) -> bool:
        return bool(os.environ.get(self.api_key_env))

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any]) -> dict[str, Any]:
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            raise RuntimeError(
                f"Live backend requires environment variable '{self.api_key_env}' to be set."
            )
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_payload, sort_keys=True)},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)
