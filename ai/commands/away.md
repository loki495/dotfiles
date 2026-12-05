---
description: Mark Andres as away in Sessioneer, with an optional return time and a note on where he was.
disable-model-invocation: true
---

Start (or update) Sessioneer's away state. Away changes only phone notifications and the digest: a session that needs Andres pushes at once instead of after the grace period. It changes no session's behavior.

**Arguments:** $ARGUMENTS (optional: a duration first, then a free-text note)

1. When the argument starts with a duration, pass that part as `--for "<duration>"` and use everything after it as the note. A duration is days, hours and minutes in that order, each a number and a unit, with or without spaces: `45m`, `2min`, `90 mins`, `2h`, `2hr`, `1 hour`, `1h30m`, `1d`, `3 days`. The units are `d`/`day`/`days`, `h`/`hr`/`hrs`/`hour`/`hours` and `m`/`min`/`mins`/`minute`/`minutes`, in any case.
2. Otherwise the whole argument is the note, with no return time.
3. Run `sessioneer --away [--for <duration>] <note>` (omit the note when empty) and show its output verbatim.
4. When `sessioneer` exits 2 because it rejects the duration, show its message; do not retry with the duration moved into the note.

Do nothing else: no other commands, no messages to other sessions, no follow-up work.
