# chatbot

`modules/chatbot.py` greets people who join, answers when addressed, and
sometimes joins the conversation. `modules/_chat_providers.py` holds the HTTP
call for each provider.

## Setup

1. Set `[chatbot] provider` to `claude`, `chatgpt`, `grok` or `kimi`.
2. Put that provider's key in the secret store: `anthropic_api_key`,
   `openai_api_key`, `xai_api_key` or `moonshot_api_key`.
3. List channels in `[chatbot] channels`, or have an op run `.chatbot on`.
4. `.load chatbot`, or add it to `autoload`.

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
