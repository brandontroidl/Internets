# chatbot

`modules/chatbot.py` greets people who join, answers when addressed, and
sometimes joins the conversation. `modules/_chat_providers.py` holds the HTTP
call for each provider.

## Setup

1. Set `[chatbot] provider` to a name from the table below.
2. Put that provider's key in the secret store.
3. List channels in `[chatbot] channels`, or have an op run `.chatbot on`.
4. `.load chatbot`, or add it to `autoload`.

## Providers

| `provider` | Default model | Secret |
|---|---|---|
| `claude` | `claude-haiku-5-5` | `anthropic_api_key` |
| `chatgpt` | `gpt-6-luna` | `openai_api_key` |
| `grok` | `grok-4.7` | `xai_api_key` |
| `kimi` | `kimi-k3.1-pro` | `moonshot_api_key` |
| `deepseek` | `deepseek-flash` | `deepseek_api_key` |
| `gemini` | `gemini-3.8-flash` | `gemini_api_key` |
| `mistral` | `mistral-small-latest` | `mistral_api_key` |
| `openrouter` | `openrouter/auto` | `openrouter_api_key` |
| `custom` | none, set `model` | `chatbot_custom_key`, optional |

`custom` is any server with an OpenAI-style `/chat/completions` endpoint, such
as Ollama, LM Studio or Groq. Set `base_url` up to `/v1`:

```ini
[chatbot]
provider = custom
base_url = http://127.0.0.1:11434/v1
model = <model name on that server>
```

A key sent to an `http://` server is not encrypted. Calls time out after 40 s.

## Commands

| Command | Who | Effect |
|---|---|---|
| `.chat <message>` | anyone | Talk to the bot |
| `.chatbot [on\|off]` | ops, admins | Show or change the channel switch |

## Behaviour

- Greetings: at most one per channel per 60 s, and one per nick per 6 h.
- Unprompted remarks: `chime_chance` per line, at least `chime_cooldown`
  seconds apart, after five recorded lines.
- `max_calls_per_hour` caps spending across all channels.
- With the `claude` module also loaded, addressed messages go to `claude`.
  Leave its `.talkback` off, or both may join in.

## Data

The last 100 lines of each enabled channel are kept up to 48 hours in
`chatbot.json`, and the last 20 are sent to the provider with each call.
`.optout` stops recording; `.forgetme` erases. `.chatbot off` clears the
channel's lines.

`_chat_providers.py` is the provider-call helper; see [chatbot](chatbot.md).
