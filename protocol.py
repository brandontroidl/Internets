"""
Pure IRC protocol helpers - no bot state, no I/O.

Extracted from internets.py to keep the main bot class focused on
orchestration and state management.
"""

from __future__ import annotations

import base64
import re


def strip_tags(line: str) -> str:
    """Remove IRCv3 message-tags prefix from *line*."""
    if line.startswith("@"):
        _, _, line = line.partition(" ")
    return line


def account_tag(line: str) -> str | None:
    """The sender's services account from the IRCv3 ``account`` tag, or None."""
    if not line.startswith("@"):
        return None
    for tag in line[1:].partition(" ")[0].split(";"):
        key, _, value = tag.partition("=")
        if key == "account":
            return value or None
    return None


def parse_isupport_chanmodes(token: str) -> dict[str, str] | None:
    """Parse a ``CHANMODES=A,B,C,D`` token from 005 into {mode: type}.

    Returns None if the token is structurally invalid, so the caller can keep
    its current table instead of replacing it with a partial one.

    Types:
        A - list mode, always takes a parameter (e.g. b, e, I)
        B - always takes a parameter (e.g. k, L)
        C - parameter only when setting (e.g. l, H)
        D - never takes a parameter (e.g. i, m, n)

    Structural validity is "at least four comma-separated groups", not "parsed
    to something non-empty".  A truncated token like ``beI`` yields a
    perfectly non-empty ``{b:A, e:A, I:A}`` that would silently drop the
    ``k -> B`` and ``l -> C`` entries.  With ``k`` untyped, parse_mode_changes
    consumes NO parameter for it, so ``MODE #c +ko sekrit nick`` shifts every
    following parameter and the channel key lands where the operator nick
    should be.  Individual empty groups stay legal (``,k,,imnpst``).
    """
    if token.count(",") < 3:
        return None
    groups = token.split(",")
    types: dict[str, str] = {}
    for idx, label in enumerate(("A", "B", "C", "D")):
        if idx < len(groups):
            for ch in groups[idx]:
                types[ch] = label
    return types


def parse_isupport_prefix(token: str) -> tuple[set[str], dict[str, str]] | None:
    """Parse a ``PREFIX=(modes)symbols`` token from 005.

    Returns (mode_set, {symbol: mode}), or None if the token is malformed.

    None rather than an empty result, because ``(set(), {})`` is also what a
    well-formed ``PREFIX=()`` means - a server advertising no membership
    prefixes at all.  The caller has to tell those apart: one should keep the
    current table, the other should replace it.
    """
    m = re.match(r"\(([^)]*)\)(.*)", token)
    if not m:
        return None
    modes, symbols = m.group(1), m.group(2)
    mode_set = set(modes)
    sym_map = {symbols[i]: modes[i] for i in range(min(len(modes), len(symbols)))}
    return mode_set, sym_map


def parse_mode_changes(
    mode_str: str,
    args: list[str],
    prefix_modes: set[str],
    chanmode_types: dict[str, str],
) -> list[tuple[bool, str, str | None]]:
    """Parse a channel MODE string into a list of (adding, mode_char, param).

    *param* is ``None`` for modes that don't take one.
    Correctly consumes parameters based on ISUPPORT types.
    """
    changes: list[tuple[bool, str, str | None]] = []
    adding = True
    arg_idx = 0

    def take_param() -> str | None:
        nonlocal arg_idx
        param = args[arg_idx] if arg_idx < len(args) else None
        arg_idx += 1
        return param

    for ch in mode_str:
        if ch == "+":
            adding = True
        elif ch == "-":
            adding = False
        elif ch in prefix_modes:
            changes.append((adding, ch, take_param()))
        else:
            mtype = chanmode_types.get(ch)
            if mtype in ("A", "B") or (mtype == "C" and adding):
                changes.append((adding, ch, take_param()))
            else:
                changes.append((adding, ch, None))

    return changes


_DEFAULT_PREFIX_SYMBOLS = {"~": "q", "&": "a", "@": "o", "%": "h", "+": "v"}


def parse_names_entry(entry: str,
                      symbols: dict[str, str] | None = None) -> tuple[str, bool]:
    """Parse a single NAMES entry like ``~@nick`` into (nick, is_op).

    *symbols* is the server's {symbol: mode} map from PREFIX.  Owner (q),
    admin (a) and op (o) count as chanop, the same three MODE lines use.
    """
    if symbols is None:
        symbols = _DEFAULT_PREFIX_SYMBOLS
    nick = entry.lstrip("".join(symbols)) if symbols else entry
    if not nick:
        return entry, False
    prefix = entry[: len(entry) - len(nick)]
    is_op = any(symbols[ch] in "qao" for ch in prefix)
    return nick, is_op


def sasl_plain_payload(nick: str, password: str) -> str:
    """Build base64-encoded SASL PLAIN payload: ``\\0nick\\0password``."""
    raw = f"\0{nick}\0{password}".encode("utf-8")
    return base64.b64encode(raw).decode("ascii")
