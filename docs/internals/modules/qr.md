# qr.py - QR-code link generator (no network)

Local URL builder (58 lines): turns `.qr <text>` into a clickable
api.qrserver.com image URL. The bot performs no HTTP at all - the URL is
constructed and sent as text. Base contract in [base](base.md).

## Commands

| Command | Usage | Reply shape |
|---|---|---|
| `.qr` | `.qr <text>` | `https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=<encoded>` |

## Behavior

After the `bot.rate_limited(nick)` gate, the arg is stripped and empty
input gets the usage hint. If the finished URL is longer than `_MAX_URL` (400), the
reply says by how much, because a cut link would show a wrong code. The
text is percent-encoded with `urllib.parse.quote(text, safe='')` - every
non-unreserved byte escaped, so the payload cannot break out of the `data=`
query parameter - and spliced into the fixed goqr.me API URL, which is then
`strip_ctrl`-sanitized and sent as one `privmsg`.

## Integration / Configuration

No outbound HTTP, no keys, no state. `is_configured()` returns True
explicitly (same as the base default).

## Failure behavior

None beyond the usage hint; URL construction cannot fail.

## Security notes

The bot never fetches the URL, so there is no SSRF surface; the fixed host
plus full percent-encoding means user text cannot alter the URL structure.
Privacy: the encoded text becomes part of a third-party URL - whoever clicks
it sends the content to qrserver.com. `strip_ctrl` on the output is
defense-in-depth (encoding has already removed control bytes) but is also the
source of the truncation defect below.

## Findings

- questionable | qr.py - `_strip_ctrl()` | Same no-op `base.strip_ctrl`
  alias as fact.py.
