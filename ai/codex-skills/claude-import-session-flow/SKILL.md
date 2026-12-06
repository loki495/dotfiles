---
name: claude-import-session-flow
description: Continue, park, rotate and clean up sessions, including automatic capability-matched quota handoffs across agents and eligible profiles.
---

Read `~/dotfiles/ai/skills/session-flow/SKILL.md` and `thresholds.conf` in that directory completely
at every step boundary, before long work, near quota or a big context, before launching or replacing
a session, and before a final status line. Quota continuation of already authorized work has
standing launch authorization: checkpoint, release claims and use its exact-model launch path;
do not repeat the routine launch question. Verify the remaining work's required tier, actual
model/effort, tools, account eligibility and permissions. Park if no capable receiver fits. Use
your question tool for unresolved work questions and other rotation offers. Pushes, real-world
actions, permission widening and frontier/paid escalation retain their approval requirements.
