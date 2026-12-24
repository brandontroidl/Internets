"""One blocking chat call for each provider modules/chatbot.py supports.

Not a loadable module. Claude speaks the Anthropic Messages API; ChatGPT, Grok
and Kimi speak the OpenAI chat-completions shape. Plain ``requests`` with fixed
hosts, so no vendor SDK is needed.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import requests

log = logging.getLogger("internets.chatbot")

TIMEOUT = 40
# Thinking / reasoning tokens count against the cap on these models.
MAX_TOKENS = 4096
_MAX_BODY = 512 * 1024


@dataclass(frozen=True)
class Provider:
    url: str
    model: str
    secret: str


PROVIDERS: dict[str, Provider] = {
    "claude": Provider("https://api.anthropic.com/v1/messages",
                       "claude-haiku-5-5", "anthropic_api_key"),
    "chatgpt": Provider("https://api.openai.com/v1/chat/completions",
                        "gpt-6-luna", "openai_api_key"),
    "grok": Provider("https://api.x.ai/v1/chat/completions",
                     "grok-4.7", "xai_api_key"),
    "kimi": Provider("https://api.moonshot.ai/v1/chat/completions",
                     "kimi-k3.1-pro", "moonshot_api_key"),
}

ALIASES = {"anthropic": "claude", "openai": "chatgpt", "gpt": "chatgpt",
           "xai": "grok", "x.ai": "grok", "moonshot": "kimi"}


class ChatError(Exception):
    """A failed call. The message is safe to show on IRC."""


def build_request(name: str, key: str, model: str, system: str,
                  user: str) -> tuple[dict[str, str], dict[str, Any]]:
    turn = {"role": "user", "content": user}
    if name == "claude":
        return ({"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "max_tokens": MAX_TOKENS, "system": system,
                 "messages": [turn]})
    body: dict[str, Any] = {
        "model": model, "max_completion_tokens": MAX_TOKENS,
        "messages": [{"role": "system", "content": system}, turn]}
    if name == "kimi" and model.startswith("kimi-k3"):
        body["reasoning_effort"] = "low"   # the default, "max", is too slow for IRC
    return {"Authorization": f"Bearer {key}"}, body


def parse_reply(name: str, data: Any) -> str:
    try:
        if name == "claude":
            return " ".join(b["text"] for b in data["content"] if b.get("type") == "text")
        return str(data["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError, AttributeError) as e:
        raise ChatError("unexpected response") from e


def complete(name: str, key: str, model: str, system: str, user: str) -> str:
    """Return the reply text. Raises ChatError; never logs the key or the body."""
    provider = PROVIDERS[name]
    headers, body = build_request(name, key, model, system, user)
    try:
        # No redirects: requests would carry x-api-key to the new host.
        with requests.post(provider.url, json=body, headers=headers,
                           timeout=TIMEOUT, stream=True,
                           allow_redirects=False) as r:
            if r.status_code != 200:
                log.warning("chatbot: %s returned HTTP %d", name, r.status_code)
                raise ChatError({401: "API key rejected", 403: "API key rejected",
                                 404: "model not found", 429: "rate limited upstream"}
                                .get(r.status_code, "request failed"))
            raw = r.raw.read(_MAX_BODY + 1, decode_content=True)
        if len(raw) > _MAX_BODY:
            raise ChatError("response too large")
        data = json.loads(raw)
    except requests.RequestException as e:
        log.warning("chatbot: %s: %s", name, type(e).__name__)
        raise ChatError("cannot reach the API") from e
    except ValueError as e:
        raise ChatError("unexpected response") from e
    return parse_reply(name, data)
