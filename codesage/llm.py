"""
codesage.llm
-------------
A thin, provider-agnostic wrapper around a chat-completions-style LLM
API. Week 2 uses a local Ollama model (free, no API key, runs entirely
on your machine). Swapping to a paid provider later (e.g. Anthropic's
Claude API) means implementing one more `LLMClient` subclass below and
changing `CODESAGE_LLM_PROVIDER` — nothing in the agent loop, tools, or
CLI has to change, because they only ever talk to the LLMClient
interface.
"""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


class LLMClient:
    """Abstract interface every provider implements."""

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        raise NotImplementedError


class OllamaClient(LLMClient):
    """Talks to a local Ollama server via its /api/chat endpoint.

    Ollama's chat API is OpenAI-tool-call-shaped: you pass a `tools`
    list of JSON schemas, and the model may respond with
    `message.tool_calls` instead of plain text. Not every model
    supports this (see README for tested models).
    """

    def __init__(self, model: str | None = None, host: str | None = None):
        self.model = model or os.environ.get("CODESAGE_MODEL", "llama3.1:8b")
        self.host = host or os.environ.get("OLLAMA_HOST", "http://localhost:11434")

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools

        req = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"Could not reach Ollama at {self.host}. Is it running? "
                f"Try: ollama serve  (or just: ollama run {self.model})"
            ) from exc

        message = data.get("message", {})
        text = message.get("content") or None
        raw_tool_calls = message.get("tool_calls") or []

        tool_calls: list[ToolCall] = []
        for i, tc in enumerate(raw_tool_calls):
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(id=str(i), name=fn.get("name", ""), arguments=args))

        return LLMResponse(text=text, tool_calls=tool_calls, raw=data)


def get_client() -> LLMClient:
    """Factory: picks a provider based on CODESAGE_LLM_PROVIDER (default: ollama)."""
    provider = os.environ.get("CODESAGE_LLM_PROVIDER", "ollama")
    if provider == "ollama":
        return OllamaClient()
    raise ValueError(
        f"Unknown provider '{provider}'. Only 'ollama' is implemented in Week 2."
    )