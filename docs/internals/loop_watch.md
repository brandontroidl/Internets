# loop_watch.py - event loop watch

## Purpose

Reports code that blocks the event loop. While that lasts the bot answers nothing, not even a PING.

## Behaviour

- `LoopWatch.run()` is started by `internets.py - _main()`. It records a beat on the loop every
  0.25 s, and counts a gap of `BLOCKED_S` (2 s) or longer in `blocked` and `longest`.
- A daemon thread watches the beat. When it stops, the thread reads the loop thread's stack and logs
  `event=loop_blocked at=<file>:<line> <function>` once. When the loop runs again it logs
  `event=loop_unblocked after_s=<seconds>`.
- `where(frame)` picks the innermost frame in the bot's own code. It never reports arguments.
- `.health` and `internets_loop_blocked` show the count.

It reports and does not interrupt: Python cannot stop a blocked call from outside. A loop blocked for
good is ended by systemd through `WatchdogSec=`.

## Tests

`tests/test_loop_watch.py`.
