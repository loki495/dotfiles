---
name: session-handoff
description: How to park unfinished work so a cold session can pick it up hours or days later — one handoff comment on the claimed Dibs task, labelled `handoff` (a new temporary task only when nothing is claimed), with a fixed body (state, next steps, what Andres must do, cleanup, docs/atlas). Use when a session stops with work unfinished: near quota, waiting on a decision or a real-world action, blocked, or ending before the work is done.
---

# Session handoff

A session that stops mid-work leaves three things behind: a claim, a half-finished step and a
reason. The reason is the part that gets lost, and it is the only part a cold session cannot
reconstruct.

The handoff is **one comment** per parked session on the task it already claims, plus the `handoff`
label on that task. No new record and no files on disk.

## When to write one

- Near quota (rule 728): write it **before** the session can no longer run tools. A session cut
  off mid-turn cannot write anything, so this is a 90%-time job, not an end-of-session one.
- Parking while waiting on Andres: a decision, real-world action or check only he can do.
- Parking while blocked on another session's claim, PR, deploy or review. Before a `Waiting on other work` status run `sessioneer --waiting-on NAMES` (tracked session names, never conversation ids) (the sessions you wait on); run `sessioneer --waiting-on none` when you resume.
- Ending with anything uncommitted, untested, unmerged, or undocumented.

Continue-in-this-session and both Waiting statuses may retain/renew claims while this same
session will act again; they do not themselves park/transfer work. When parking or transferring,
write the handoff first, give Andres the task id, then release claims with exact next steps. Read
`orchestrator-worker/work-tracking.md` for final-status, quota, recovery and no-hook MCP/CLI checks.

## Where it goes

1. **One claimed task:** comment on it (`todo_comment`) and add the label (`todo_revise`,
   `addLabels: ["handoff"]`).
2. **Several claimed tasks:** pick the main one, the one the next step is in, and do the same there.
   Release each other claim with a one-line pointer: "Handoff: see comment <comment id> on task <id>."
3. **Nothing claimed:** only then create one temporary task: `todo_create temporary: true`, title
   `Handoff: <what is left> — <agent>:<session name>`, label `handoff`, parented to the related
   record when there is one. Its body is the handoff.

Add `waiting`, `decision needed` or `needs manual verification` as a second label when it applies.
Give Andres the task id in your last message.

A task carries one live handoff. A session that parks the same task again edits that comment, or adds
a newer one; the receiver follows the newest.

## The comment

The first line starts with `Handoff:` (the continuation hook finds the source by it).

    Handoff: <what is left> — <agent>:<session name>
    Session: <agent> · <session/conversation id> · <workdir> · <branch>
    Goal: <what we are trying to achieve, one or two sentences>
    Decisions made: <answers Andres already gave and choices settled, so the receiver does not ask again>
    Why parked: quota <session/week %> | decision needed | real-world action | blocked by <what> | done, verify
    State: committed <sha>; uncommitted <paths>; untested <what> (the receiver re-verifies it with git, tests and Dibs)
    Changed since the plan: <the delta a cold session needs — a decision just made, a dead end, a constraint found>
    Next steps: <ordered, copy-pasteable commands, the very next action first>
    Needs Andres: <the one thing only he can do> — or "nothing, any agent can continue"
    Open questions: <unresolved or unconfirmed; the receiver asks these with the question tool>
    Don't: <tried and ruled out, or things Andres said not to pursue, so the next session does not retry them>
    Cleanup: <temp branches/worktrees, background processes, containers, serve restarts>
    Docs/atlas: <what is still stale, and where>
    Resume: sessioneer --agent <agent> --resume <id> "..." — or "any agent can continue from this task"

In Claude Code, `/rotate` files this handoff and starts the receiver; the receiver choice, the prompt shapes and when to ask versus carry questions are in skill `session-flow`. A small job with nothing to carry gets a short self-contained prompt instead of a Dibs task.

After filing it, recommend the receiver (agent, model, effort, profile, workdir) and prompt shape as `session-flow` describes, then ask with the question tool, recommended option first: start it now with that choice, start it with another agent or model Andres names, or only print the prompt. Never launch without the answer. Reply with the task's local id and a paste-ready prompt: "Continue from the handoff in Dibs task `<id>`: read it and claim the task, continue from Next steps, and ask about unresolved Open questions."

**The handoff is a delta, not a summary.** The plan and task body are the durable record of why the
work exists; the handoff carries what changed since they were last read and what a cold session must
know before touching anything. If it repeats them, link to them instead.

**Durable knowledge never lives only here.** A real lesson, a changed requirement, a decision or a
design conclusion goes to the plan or task body, or to a `lesson` / `decision` / `research` record,
*before* the handoff is written. The handoff may point at it; it may not be the only copy.

## Receiving one

1. Find it: `todo_list label=handoff state=OPEN` — every parked session, all agents, one screen. Read
   the newest `Handoff:` comment (`todo_show` with `withComments`), or the body of a standalone
   handoff task.
2. Claim the task. That is the lock; two sessions must not both act on the same handoff. Sessioneer
   archives the source named in its `Session:` field as soon as it is idle and claim-free
   (`session-flow`, "Archive a replaced session"); without the Claude prompt hook, run
   `sessioneer --replaces <source>` first.
3. Remove the label (`todo_revise`, `removeLabels: ["handoff"]`), so the list shows only parked work.
4. Do the work. The handoff is meant to be self-sufficient; resume the parked session only if the
   work needs its transcript.
5. Fold anything durable into the plan, task or a knowledge record.
6. Close by what the task is. A permanent task completes only when its own Done-when holds. A
   standalone temporary handoff task is completed once consumed (it is deleted, with no undo; a
   summary is copied to a permanent parent as a comment, so keep it public-safe or omit it). A
   standalone handoff whose plan moved on is discarded with `NOT_PLANNED`. A normal `todo_release`
   keeps the task for another session; write a new handoff first.

Older than about a week: verify before acting. The repo, the branch or the decision may have
moved on, and the plan is the authority, not the handoff.

## Not this

- Not a plan replacement, and not a place for durable findings.
- Not a file: no hand-off markdown in the repo, nothing to delete later. Only when Dibs is
  unreachable, or Andres names a file, use a private scratch file outside any repository and say where
  it is. Never put tokens or secrets in either form.
- Not a claim: the parked session's claim is released, and the receiver claims the same task.
