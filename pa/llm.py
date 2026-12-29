"""
Wrapper around the Anthropic (Claude) API.

Kept deliberately small so tests can substitute a fake object with the same
two methods: `create(...)` (one Messages API call) and `generate_snippet(...)`.

Notes on the API settings used:
* Model defaults to claude-haiku-5-5: the agent's job (pick a few tools for a
  short text) is simple, and Haiku keeps API costs to a few dollars a month.
  Set PA_LLM_MODEL to use a larger model. Thinking is adaptive by default;
  `effort` (default "medium", configurable) controls depth and cost.
* On models that support it, server-side refusal fallbacks are enabled
  (`fallbacks="default"`): if the model declines a request on policy
  grounds, the API retries it on a fallback model inside the same call.
  Haiku 5.5 does not support this, so it is not sent for Haiku.
* `cache_control` caches the stable prefix (tools + system prompt) so
  repeated texts during the day are cheaper.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the server-side `fallbacks` parameter.
FALLBACK_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1",
                   "claude-sonnet-5-5")

SNIPPET_SYSTEM = (
    "You write one short item for a personal daily text message. "
    "Reply with only the item itself: plain text, no markdown, no preamble, "
    "no quotation marks around the whole reply. The section already has a "
    "title, so don't start with a label or heading such as 'Word of the day:'."
)


class LLMUnavailable(RuntimeError):
    """The language model could not be reached or declined the request."""


class LLMClient:
    def __init__(self, model: str = "claude-haiku-5-5", effort: str = "medium", client: Any = None):
        if client is None:
            import anthropic  # imported lazily so the app runs without an API key

            client = anthropic.Anthropic(max_retries=2, timeout=120.0)
        self._client = client
        self.model = model
        self.effort = effort

    @property
    def supports_fallbacks(self) -> bool:
        return self.model in FALLBACK_MODELS

    def create(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 16000,
        effort: str | None = None,
    ):
        """One Messages API call. Returns the SDK's message object."""
        import anthropic

        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            output_config={"effort": effort or self.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.supports_fallbacks:
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        if tools:
            kwargs["tools"] = tools
        try:
            return self._client.beta.messages.create(**kwargs)
        # Most specific first: these are the failures worth telling apart in logs.
        except anthropic.AuthenticationError as exc:
            log.error("Anthropic API key rejected: %s", exc)
            raise LLMUnavailable("AI service rejected the API key") from exc
        except anthropic.RateLimitError as exc:
            log.warning("Anthropic rate limit: %s", exc)
            raise LLMUnavailable("AI service is busy") from exc
        except anthropic.APIStatusError as exc:
            log.error("Anthropic API error %s: %s", exc.status_code, exc)
            raise LLMUnavailable("AI service error") from exc
        except anthropic.APIConnectionError as exc:
            log.error("Could not reach Anthropic API: %s", exc)
            raise LLMUnavailable("AI service unreachable") from exc

    def generate_snippet(
        self, prompt: str, *, max_words: int, today: date, avoid: list[str] | None = None
    ) -> str:
        """Write a short daily item (used by 'generated' sections).

        `avoid` holds recent outputs, so the model picks something new.
        """
        content = f"Today is {today.isoformat()}. Write: {prompt}\nKeep it under {max_words} words."
        if avoid:
            previous = "\n".join(f"- {item}" for item in avoid)
            content += (
                "\n\nRecent days already used the items below. Choose a different "
                f"subject from all of them:\n{previous}"
            )
        response = self.create(
            system=SNIPPET_SYSTEM,
            messages=[{"role": "user", "content": content}],
            max_tokens=4000,
            effort="low",
        )
        if response.stop_reason == "refusal":
            raise LLMUnavailable("request declined")
        return "".join(b.text for b in response.content if b.type == "text").strip()
