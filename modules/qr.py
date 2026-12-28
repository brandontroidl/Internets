"""QR-code link generator - emits a URL only, no network fetch.

Command:
    .qr <text>   - returns a goqr.me image URL that renders <text> as a QR.

The link must fit one IRC line; empty or oversize input yields a usage hint.
No HTTP is performed - the URL is just constructed locally so the user
can click it.  Rate-limited per nick.
"""

from __future__ import annotations

import logging
from urllib.parse import quote
from .base import BotModule, help_row, strip_ctrl

log = logging.getLogger("internets.qr")

# Characters that need escaping take three or more in the link.
_MAX_URL = 400


class QRModule(BotModule):
    """`.qr <text>` - build a QR-code image URL."""

    COMMANDS: dict[str, str] = {"qr": "cmd_qr"}

    def is_configured(self) -> bool:
        return True

    async def cmd_qr(self, nick: str, reply_to: str, arg: str | None) -> None:
        if self.bot.rate_limited(nick):
            self.bot.notice(nick, f"{nick}: slow down - try again in a few seconds")
            return
        if not arg or not arg.strip():
            p = self.bot.cfg["bot"]["command_prefix"]
            self.bot.privmsg(reply_to, f"{nick}: {p}qr <text>")
            return
        text = strip_ctrl(arg)
        url = (
            "https://api.qrserver.com/v1/create-qr-code/"
            f"?size=300x300&data={quote(text, safe='')}"
        )
        if len(url) > _MAX_URL:
            self.bot.privmsg(reply_to, f"{nick}: too long for a QR link "
                             f"({len(url) - _MAX_URL} characters over)")
            return
        self.bot.privmsg(reply_to, url)

    def help_lines(self, prefix: str) -> list[str]:
        return [help_row(prefix, "qr <text>", "QR-code image URL")]


def setup(bot: object) -> QRModule:
    return QRModule(bot)  # type: ignore[arg-type]
