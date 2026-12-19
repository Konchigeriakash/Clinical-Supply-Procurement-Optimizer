"""Shared LLM client protocol plus Anthropic and offline MockClient implementations."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ToolCall:
    """Normalized tool invocation returned by an LLM client."""

    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    """Normalized response from a single LLM completion call."""

    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"
    input_tokens: int = 0
    output_tokens: int = 0


@runtime_checkable
class LLMClient(Protocol):
    """Protocol implemented by all LLM backends used by clinic supply agents."""

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        """Execute one model completion turn with optional tool definitions."""
        ...


class AnthropicClient:
    """Anthropic SDK implementation of LLMClient."""

    DEFAULT_MODEL = "claude-sonnet-4-20250514"
    DEFAULT_MAX_TOKENS = 8192

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError(
                "The 'anthropic' package is required for live LLM mode. "
                "Install it with `pip install anthropic` or run with --mock."
            ) from exc

        resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not resolved_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY environment variable is not set. "
                "Set it or run with --mock."
            )

        self.model = model or os.environ.get("COCYTUS_LLM_MODEL") or os.environ.get("CLINIC_LLM_MODEL", self.DEFAULT_MODEL)
        env_max = os.environ.get("COCYTUS_LLM_MAX_TOKENS") or os.environ.get("CLINIC_LLM_MAX_TOKENS")
        self.max_tokens = (
            max_tokens
            if max_tokens is not None
            else (int(env_max) if env_max else self.DEFAULT_MAX_TOKENS)
        )
        self._client = anthropic.Anthropic(api_key=resolved_key, **({"timeout": timeout, "max_retries": 0} if timeout is not None else {}))

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        """Send messages and optional tool definitions to the Anthropic Messages API."""
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools

        response = self._client.messages.create(**kwargs)

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in response.content:
            block_type = getattr(block, "type", None)
            if block_type == "text":
                text_parts.append(block.text)
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        input=dict(block.input or {}),
                    )
                )

        usage = getattr(response, "usage", None)
        return LLMResponse(
            text="\n".join(text_parts).strip() or None,
            tool_calls=tool_calls,
            stop_reason=getattr(response, "stop_reason", "end_turn") or "end_turn",
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        )


class MockClient:
    """Offline marker client returning deterministic reports without network calls."""

    is_mock: bool = True

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        """Return an empty deterministic JSON response."""
        return LLMResponse(text="{}", tool_calls=[], stop_reason="end_turn")
