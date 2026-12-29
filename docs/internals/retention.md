# retention.py - age limits for stored data

## Purpose

Deletes stored data that reached a limit in `[retention]`. What the limits are and what they cover
is in [data-retention](../data-retention.md).

## Behaviour

- `run(bot)` is started by `internets.py - _main()`. It waits five minutes, then calls `sweep()` in
  a thread every hour. A failed sweep is logged and tried again an hour later.
- `_expire_saved()` asks each loaded module for `saved_nicks()`, counts the day with
  `Store.count_day()`, and for each nick at the limit calls the module's `forget()` and then
  `Store.expire()`. It checks again before each deletion, for someone who just came back. If a
  module cannot answer, nothing is counted or deleted.
- `_expire_files()` deletes rotated logs by modification time, damaged files by the time in their
  name, and audit segments through `AuditLog.expire_rotated()`. It holds the log handler's lock, so
  it does not run while logs are being renamed. It matches only names the bot makes.
- `days(cfg, key)` reads a limit. `0` means forever; an unusable value means the default.
- `saved_until(cfg)` is the wording `.privacy` uses.

## Failure modes

- A module that fails to save its deletion logs a warning. The person's owner record then stays.
- An audit segment is deleted only after the deletion was recorded, and only if it verifies.

## Tests

`tests/test_retention.py`.
