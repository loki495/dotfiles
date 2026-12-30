# Work tracking, readable records and session disposition

Read this section before persistent work, Dibs bookkeeping or a final session disposition.
These procedures apply to every agent. Claude hooks implement conveniences and safety checks;
agents without hooks use MCP/CLI and verify the resulting claims and completion themselves.

## Intent, scope, claims and recovery

A persistent mutation changes lasting files, Git state, databases, services or external state.
Scratch-only writes do not count. Substantial work that makes persistent changes requires tracking:
find the fitting task and claim it before the first mutation, and record goal, exact next step,
workdir, branch and conversation id. A private in-session todo list is not a claim or recovery record.

## What needs a task

Only the overall goal or job gets a task, and only when it is significant: another session would
need a record to continue it, or someone will want to find it later.

| Work | Record |
|---|---|
| Typo, config value, or several small edits for one request | none (`[work none \| ... \| ...]`) |
| A change whose only lasting record is how a subsystem now works | none, plus an atlas hint |
| Read-only work, research, investigation, however long | none; save a lasting result as a lesson, research or decision record |
| Persona step, review, draft or note for work that has a task | a comment on that task |
| Handoff | a comment on the claimed task (skill `session-handoff`) |
| Follow-on work inside a claimed or related task | that task; claim it |
| A significant feature, fix or job with no related record | one task, or a plan when it has several steps |

Before `[work new ...]`, reuse the parent or active task: check the claims you hold, then search.
Create a temporary task for a review, draft or note only when no related record exists.

Never edit alongside another process’s live claim (`isCurrentlyAlive: true`); coordinate or choose
other work. Keep the capability token and heartbeat long work. Keep one editable checkpoint per
claim current from the start: a crash or quota cutoff may prevent an exit update. Classify any
automatically created temporary task under its correct project/parent before substantive work.
Expired/lapsed claims leave unfinished tasks, not completed work. Before taking over a dead
claim, read the previous claimant’s comments and transcript and record that you took over.

## Checkpoint State format

Create one checkpoint comment per claim at the start; edit that same comment at each milestone
and whenever the claim is heartbeated. Keep the following fixed keys, in order, under `State:`.
Use `null`, `unknown`, or `[]` when appropriate; never include capability tokens. Values describe
observed state, and the receiver re-verifies them. `next_command` is the exact next executable command.

```yaml
State:
  task_id: <local id or null>
  plan_id: <local id or null>
  step: <step name or null>
  workdir: <absolute path>
  branch: <branch or null>
  last_sha: <full commit SHA or null>
  dirty_paths: [<paths>]
  unpushed_commit_count: <integer or unknown>
  test_state: <command and result or not run>
  next_command: <exact command>
  claim_ids: [<claim ids>]
  spawned_sessions: [{name: <name>, conversation_id: <id>}]
```

Example: `dirty_paths: [ai/skills/session-flow/SKILL.md]`, `test_state: "git diff --check: pass"`,
`next_command: git status --short`, `claim_ids: [123]`, and
`spawned_sessions: [{name: "[worker] example", conversation_id: "abc12345"}]`.

## Canonical identity

Use the local Dibs `id`, never its GitHub number or URL, wherever a record is identified. Use
the actual agent conversation id for sessions; an unambiguous eight-character prefix is fine.
Names may follow as labels, never replace ids. In messages to Andres, describe each id once at
first mention in about 5–10 words; group related ids and use bare ids thereafter. Dibs records
already link by id and need no repeated description. Repository content must not cite local task
ids; shared rule-library identifiers remain supported by its generated index.

Claim `agentName` is `<agent>:<session name>:<conversation id>`. Obtain the session name with
`sessioneer --whoami`; without Sessioneer use `unknown`. Claude may obtain its conversation id
from `CLAUDE_CODE_SESSION_ID`; other agents use their own real session ids. The first checkpoint
includes this identity, workdir and branch. Update claim identity when reassigning a session.

## Work lines and actual claims

Before related changes, output on its own line, outside code fences:

    [work <id, new or none> | <description> | <type>]

Types are `code`, `tests`, `docs`, `git`, `db`, `live-site`, `dibs`, `infra`, `research`; combine
them with `+`. With Claude hooks, an existing id is claimed, `new` creates and claims a temporary
task, and `none` allows changes with no task until your next user prompt. The hook delivers rules for
those types and may deny the first mutation while delivering new rules: check them and retry.
Reads/searches remain allowed. A mutation with no claim and no work line is denied twice, then let
through with a warning; the hook never creates a task by itself. That fallback, failure-open warnings
and scratch/subagent exemptions do not authorize skipping tracking that "What needs a task" requires.
A parent holds the task for bounded in-process workers; independent cross-tool workers follow their
assigned claim protocol.

Without hooks, declarations alone do nothing: use MCP/CLI to find/create/claim and verify ownership.
A prompt mentioning a task id alone is not proof of a claim. Follow late-delivered rules by checking
the triggering call and earlier work, then correcting anything missed.

## Lean, readable Dibs records

Update a finished or blocked plan step immediately: what changed, commit, next step, blocker and
why. Maintain the canonical plan body through optimistic `todo_revise`; comments hold concise
evidence/checkpoints, pass/fail and relevant errors, never raw logs. Put transient session state in
one handoff comment (`session-handoff`), not in durable plan bodies. A cold session must recover from
the records.

State belongs in existing fields, links and labels. Keep one living checkpoint per claim, edited
in place. Completion evidence belongs in `todo_complete`’s closing note. Never file a task/comment
whose only content is that a step became blocked/done. Before filing anything, search existing
open/closed records and comments with one or two plain keywords, then a synonym. Reuse/update
matching records. Automated jobs use idempotency keys, at most one task per violation and one
standing findings issue; close violation tasks when cleared.

Write full words with spaces between words/numbers, one idea per line, blank lines between
paragraphs, and bullets for lists. Say less rather than compressing sentences or joining words.
Identifiers, ids, paths and code remain exact. Peer messages/worker prompts may be terse.

## Filing and scope

Choose the actual area, one Group per project/site/topic and fitting parent; ask when genuinely
unsure rather than using catch-all buckets. On a project’s first item, create a lightweight parent
with repo path, stack and purpose. Ordinary bugs/backlog items are tasks; use `plan` only for genuinely
multi-step work. Priority is 1 highest through 5 lowest; leave it unset without a reason to rank it.

Explicit `Todo:`, `next:` and “after X, do Y” instructions are backlog notes: file them and continue
the current work. For self-discovered optional follow-ups, finish the request and follow rule 1077’s
decision before expanding scope or filing an unrequested task. A follow-up record includes project/
files, evidence, impact, unconfirmed facts and a concrete next step. Store durable gotchas in lesson/
research records promptly; check those records before research. Search titles, bodies and comments,
including closed records, using keywords then a synonym.

## Completion evidence and bookkeeping

Before a commit, search docs for old tool/argument/config/command names. Commit required docs/tests
with the code they describe. Fix later misses openly in follow-up commits; never rewrite pushed
history to hide a miss. At commit/merge/tag/release, update affected docs, the atlas hint, Latest release,
plans, notes and knowledge in the same step. Follow `git-workflow/atlas.md`: hint, never manual refresh.
Close finished tasks rather than leaving “done” notes; state actual merged SHA/tag and evidence.
Finish required housekeeping before reporting done. Name/file external blockers and put durable
lessons in lesson/research records instead of burying them on closed tasks.

With Claude hooks, place completion on its own unfenced line:

    [complete <id> | sha=<sha|"none: why"> tests="<passed command|none: why>" docs=<paths|"none: why"> | <summary>]

Evidence uses shell-style quoting; `docs` paths are comma-separated. A real commit must exist on the
current branch and required tests must pass before completion. Supply evidence required by the task
guard; honest `none: <reason>` values cover fields that do not apply. Only an explicit completion or
release ends work; temporary tasks survive dead sessions and are deleted only when completed/discarded.

Routine Claude bookkeeping may use one fenced `dibs` block at the reply end. Supported lines are
`claim <id>`, `note <id>: <text>` (edit the one checkpoint), `append <id> ## <Section>` followed by
indented content, `done <id> <evidence> :: <summary>`, and `atlas <subsystem>: <change>`. Append is
append-only; body restructuring uses `todo_revise`. A legacy claim block takes effect at Stop, so
do not rely on it for an earlier edit; use a work line first. A refused completion blocks once;
fix/resend, preserving unapplied lines. Already-applied lines are not repeated; results appear next
prompt. Use MCP/CLI after two refusals, for reads, record creation, body revisions and handoff/releases.
Agents without hooks do all bookkeeping through MCP/CLI and inspect actual results.

## Status, quota and handoff

The state table, thresholds, question handling, receiver choice and spawned-session cleanup are in
skill `session-flow`; the handoff body is in `session-handoff`. This section keeps only the
bookkeeping around them.

Every FINAL reply, including workers/orchestrators, ends with exactly one status phrase from rule
1226. Parameterized statuses explain what/why, input needed, destination or wait dependency/time.
Do not append the phrase to every progress commentary. The orchestrator relays worker verdicts.

`Continue in this session`, the three `Waiting on Andres` phrases and `Waiting on other work` may retain and renew
claims while this same session will act again. Name what he has to do: `Waiting on Andres to run:` (a command or a
real-world action), `Waiting on Andres to review:` (a diff, a PR, a document) or `Waiting on Andres to decide:` (a
decision, input or a date). With several, tag each line of `## Waiting on` with `run:`, `review:` or `decide:`, and use
the first kind present in that order for the status. The older `Waiting on Andres:` still reads as decide. Do not replace an unanswered decision with a Waiting line (ask it
per `session-flow`, "Questions"). Waiting on other work means this session must act after that
dependency; a replacement that can continue cold without it instead permits Safe to archive.

Safe to archive this session describes only this session; plan completion belongs on its Plan line.
Every tracked final status has `This session: nothing left` or semicolon-separated leftovers each
with `(owner: <who>)`. Follow it with `Plan <id>: closed` or `Plan <id>: N open steps:` listing
every open direct child with `(owner: <who>)` or `(NEXT: <actor and action>)` whenever work belongs
to a plan. Read Dibs first; the gate checks state, count and ids at every stop. These lines replace
`Done covers:`; `All planned work is done.` is retired (`session-flow`, "Done with open plan steps").
Before archiving, complete/release claims, update
records, clean test resources and archive the sessions this session spawned. Continue in a different session
requires the `session-flow` ROTATE steps (ask unless quota continuation is already authorized,
handoff, release, launch, archive). For unfinished
work that is being parked, write the handoff on the claimed task as `session-handoff` describes,
give Andres its id, then release with what remains and the exact next step. Keep durable
lessons/decisions on permanent records. Disclose work done unclaimed in closing evidence.

Check `sessioneer --usage` before long work and periodically. Sessioneer archives a replaced
session once its receiver has started and it is idle and unclaimed (`session-flow`, "Archive a
replaced session"); a receiver without the Claude prompt hook runs `sessioneer --replaces <source>`
first. Never kill another agent's active session. Report which conversation ids were archived and
which records/replacements continue them.

Claude's stop gate checks the status line first, then claims: Archive/All-done/transfer
with a claim open blocks once; Continue-in-this-session/Waiting renews instead. If the status was
missing, repeat any completion/block lines with the corrected status. Hook bypass/failure warnings
do not waive manual requirements for any agent.
