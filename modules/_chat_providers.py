"""One blocking chat call for each provider modules/chatbot.py supports.

Not a loadable module. Claude speaks the Anthropic Messages API; every other
provider speaks the OpenAI chat-completions shape. Plain ``requests``, so no
vendor SDK is needed. Hosts are fixed except ``custom``, whose URL the operator
sets in ``[chatbot] base_url``.
"""
from __future__ import annotations

import json
import logging
import re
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
    "deepseek": Provider("https://api.deepseek.com/chat/completions",
                         "deepseek-flash", "deepseek_api_key"),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai/"
                       "chat/completions", "gemini-3.8-flash", "gemini_api_key"),
    "mistral": Provider("https://api.mistral.ai/v1/chat/completions",
                        "mistral-small-latest", "mistral_api_key"),
    "openrouter": Provider("https://openrouter.ai/api/v1/chat/completions",
                           "openrouter/auto", "openrouter_api_key"),
    # Any other OpenAI-compatible server: Ollama, LM Studio, Groq, ...
    "custom": Provider("", "", "chatbot_custom_key"),
}

ALIASES = {"anthropic": "claude", "openai": "chatgpt", "gpt": "chatgpt",
           "xai": "grok", "x.ai": "grok", "moonshot": "kimi",
           "google": "gemini"}

_RE_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL)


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
        "model": model,
        "messages": [{"role": "system", "content": system}, turn]}
    # Only OpenAI, xAI and Moonshot use the newer name.
    limit = ("max_completion_tokens" if name in ("chatgpt", "grok", "kimi")
             else "max_tokens")
    body[limit] = MAX_TOKENS
    if name == "deepseek":
        body["thinking"] = {"type": "disabled"}
    elif name == "gemini":
        body["reasoning_effort"] = "low"
    elif name == "kimi" and model.startswith("kimi-k3"):
        body["reasoning_effort"] = "low"   # the default, "max", is too slow for IRC
    return ({"Authorization": f"Bearer {key}"} if key else {}), body


def parse_reply(name: str, data: Any) -> str:
    try:
        if name == "claude":
            return " ".join(b["text"] for b in data["content"] if b.get("type") == "text")
        content = data["choices"][0]["message"]["content"] or ""
        if isinstance(content, list):   # Mistral, when the model reasons
            content = " ".join(b["text"] for b in content if b.get("type") == "text")
        return _RE_THINK.sub("", str(content))   # local models inline reasoning
    except (KeyError, IndexError, TypeError, AttributeError) as e:
        raise ChatError("unexpected response") from e


def complete(name: str, key: str, model: str, system: str, user: str,
             url: str = "") -> str:
    """Return the reply text. Raises ChatError; never logs the key or the body."""
    headers, body = build_request(name, key, model, system, user)
    try:
        # No redirects: requests would carry x-api-key to the new host.
        with requests.post(url or PROVIDERS[name].url, json=body, headers=headers,
                           timeout=TIMEOUT, stream=True,
                           allow_redirects=False) as r:
            if r.status_code != 200:
                log.warning("chatbot: %s returned HTTP %d", name, r.status_code)
                raise ChatError({401: "API key rejected", 403: "API key rejected",
                                 402: "out of API credit", 404: "model not found", 429: "rate limited upstream"}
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
