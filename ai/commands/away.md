---
description: Mark Andres as away in Sessioneer, with an optional return time and a note on where he was.
disable-model-invocation: true
---

Start (or update) Sessioneer's away state. Away changes only phone notifications and the digest: a session that needs Andres pushes at once instead of after the grace period. It changes no session's behavior.

**Arguments:** $ARGUMENTS (optional: a duration first, then a free-text note)

1. When the first word matches `^(\d+d)?(\d+h)?(\d+m)?$` and is not empty (for example `45m`, `2h`, `1h30m`, `1d`), it is the duration: pass it as `--for <duration>`. Everything after it is the note.
2. Otherwise the whole argument is the note, with no return time.
3. Run `sessioneer --away [--for <duration>] <note>` (omit the note when empty) and show its output verbatim.

Do nothing else: no other commands, no messages to other sessions, no follow-up work.
