"""
agent/llm_client.py

Unified LLM client that supports both Claude (Anthropic) and Ollama.
Switch between them with a single line in config.yaml:

    llm:
      provider: claude   # or: ollama

The rest of the codebase calls llm_client.complete(system, user) and
gets back a plain string — it never needs to know which backend is active.
"""

import logging
from typing import Optional

log = logging.getLogger(__name__)


def build_llm_client(config: dict):
    """
    Factory — reads config["llm"]["provider"] and returns the right client.
    Falls back to Claude if provider is not set (backwards compatible).
    """
    llm_cfg  = config.get("llm", {})
    provider = llm_cfg.get("provider", "claude").lower().strip()

    if provider == "ollama":
        return OllamaClient(llm_cfg)
    elif provider == "claude":
        return ClaudeClient(llm_cfg)
    else:
        raise ValueError(
            f"Unknown LLM provider '{provider}'. "
            f"Valid options: claude, ollama"
        )


# ── Shared interface ──────────────────────────────────────────────────────────

class BaseLLMClient:
    """All LLM clients must implement complete()."""

    def complete(self, system_prompt: str, user_message: str) -> str:
        """
        Send a system + user message and return the model's reply as a string.
        Raises on hard failures (network error, auth error, etc.).
        """
        raise NotImplementedError


# ── Claude (Anthropic) ────────────────────────────────────────────────────────

class ClaudeClient(BaseLLMClient):
    """
    Calls the Anthropic Messages API.
    Requires an API key — set via config or ANTHROPIC_API_KEY env var.
    """

    def __init__(self, llm_cfg: dict):
        try:
            import anthropic
        except ImportError:
            raise ImportError("anthropic package not installed. Run: pip install anthropic")

        api_key    = llm_cfg.get("api_key") or llm_cfg.get("claude_api_key")
        self.model = llm_cfg.get("model", "claude-opus-4-5")
        self.max_tokens = llm_cfg.get("max_tokens", 8192)

        if not api_key:
            raise ValueError(
                "Claude provider requires llm.api_key in config.yaml "
                "or the ANTHROPIC_API_KEY environment variable."
            )

        self.client = anthropic.Anthropic(api_key=api_key)
        log.info("LLM: Claude (%s)", self.model)

    def complete(self, system_prompt: str, user_message: str) -> str:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_message}],
        )
        return response.content[0].text


# ── Ollama (local) ────────────────────────────────────────────────────────────

class OllamaClient(BaseLLMClient):
    """
    Calls a locally running Ollama instance via its OpenAI-compatible API.

    Install Ollama:  https://ollama.com
    Pull a model:    ollama pull qwen2.5-coder:7b
    Start server:    ollama serve   (runs on http://localhost:11434 by default)
    """

    def __init__(self, llm_cfg: dict):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError(
                "openai package not installed. Run: pip install openai\n"
                "(Ollama uses an OpenAI-compatible API — the openai SDK works with it)"
            )

        from openai import OpenAI

        base_url = llm_cfg.get("base_url", "http://localhost:11434/v1")
        self.model      = llm_cfg.get("model", "qwen2.5-coder:7b")
        self.max_tokens = llm_cfg.get("max_tokens", 8192)

        # Ollama accepts any string as the api_key — it's ignored but required by the SDK
        self.client = OpenAI(base_url=base_url, api_key="ollama")
        log.info("LLM: Ollama (%s) at %s", self.model, base_url)

    def complete(self, system_prompt: str, user_message: str) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_message},
            ],
        )
        return response.choices[0].message.content
