---
name: claude-import-rotate
description: Decide with `sessioneer --next`, checkpoint, automatically hand off quota-limited work to a capable receiver, or ask for other rotations, park or wait.
---

Read `~/dotfiles/ai/commands/rotate.md` completely and follow it; the argument is a plan id, a
handoff id, or a short description of the next piece of work. Never push without Andres's explicit
confirmation of remote and branch. Outside the quota-continuation authorization below, do not
launch a session where the decision or skill requires approval. The CLI's legacy quota
`needs_approval` flag does not revoke standing launch authorization or waive other action gates.

Quota-driven continuation of already authorized work follows `session-flow`'s standing launch
authorization and exact-model path; no repeated routine launch question. Preserve the work's
required tier, effort and permission scope, or park when no capable eligible receiver fits.
