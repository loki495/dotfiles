# Message templates

Fixed shapes for the messages sessions send each other, so they are parseable and cold-readable.
Rule: every launch, reassignment, peer message and Dibs-bookkeeping request uses these.
Add a new recurring shape here instead of improvising it in a prompt.
References: a session is named by its conversation id (the name follows as a label), a Dibs record by
its local Dibs id, never the GitHub number (rule 727).

## Session name

- First line of every new session's prompt: `Session name: <name>`. When `sessioneer --name` exists, pass `--name "<name>"` too, on creation and on reassignment.
- A worker's name starts with `[worker] ` (`[worker] migrate dns`) so the Sessioneer UI can filter it.
  Orchestrators and review sessions use plain names.
- Tags: launch with `--tag "<role>,project <name>"` (`worker`, `orchestrator`, `handoff receiver`,
  a persona name); the SessionStart hook adds what is missing for a tracked session (rule 2302).
- Reassigning a live session: send `Session name: <new name>` as the first line of the message, and
  update the Dibs claim identity (`<agent>:<new name>:<conversation id>`) so UI and Dibs agree.
- Free-text names use spaces, not hyphens (rule 748).
- Self-rename: a launcher's name is a routing label (`continue dibs 123, then 456`). Add this line to
  every launch prompt: `After reading the task, run sessioneer --session <your conversation id>
  --set-name "<what you work on, in plain words>"`. The new name describes the work
  (`Fix backup restore failing on db.cnf`), keeps `[worker] ` for workers and lists no record ids.
  Afterward use it in claim identity and peer messages (rule 1341).

## Worker launch prompt

Self-contained, about 400 words (rule 926). Keep the existing `[WORKER session=...]` line from
`launching-workers.md` (Worker Session Tagging) directly under the name line.

    Session name: [worker] <task name>
    [WORKER session=<plan id>/<task id> parent=<parent session id>]
    Model/effort: <agent> <model> <effort> (<tier>, <why>)
    Dibs: task <id>, plan <id>. Repo: <absolute path>. Branch/worktree: <branch and worktree path>.
    Goal: <one sentence>
    Done-when: <observable checks>
    Evidence: <what the closing todo_comment must show>
    Files likely: <paths you may touch; nothing else>
    Blocked by: <Dibs ids verified done, or none>
    Cost: <expected size; tier and why>
    Rules: one step, one claim, one worktree; code changes go on your branch (PR per the repo's delivery mode); do not push without Andres's confirmation.
    Return: the result block below, 300 words or less.

These are the seven fields of the step Contract (`plans-and-state.md`, "Step Contract") plus Cost.

## Worker result block

    Status: done | blocked | partial
    Commits: <sha> <subject>, or none
    Tests: <command> -> <pass/fail>, or none: <why>
    Dibs ids touched: <ids>
    Open questions: <list or none>

## Persona step

A persona step is a comment on the change's task (never a task of its own). The comment starts with:

    Persona: <designer | test builder | implementer | runner | interpreter | reviewer | closer>
    Inputs: <brief sections it may read, test paths, diff, command>
    Done-when: <observable checks>
    Evidence: <what the result block must show>
    Files likely: <paths it may touch>
    Repo: <absolute path>   Branch/worktree: <branch or worktree>
    Model/effort: <agent model effort (tier)>
    Blocked by: <Dibs ids, or none>
    Return: result block below.

The result block is the worker result block plus two lines:

    Verdict: <one line>
    Evidence: <Dibs comment id or file path>

A persona session is named like a worker (`[worker] test builder: <feature>`), except the
designer, a direct session the user talks to, which uses a plain name.

## Test change request

From the designer, reviewer, interpreter, runner or implementer to the test builder, which decides:

    From: <conversation id> (<session name>, persona <name>)
    Test: <path or group>
    Change: <what should be added, fixed or removed>
    Reason: <input, observed and expected result, or the Contract line it contradicts>

The test builder answers `accepted` or `declined: <reason>` and records it in a Dibs comment.

## Peer message (`sessioneer --send`)

    From: <your conversation id> (<session name>), task <Dibs id>
    Ask: <information or request, never approval>
    Why it matters: <one line>
    Reply by: <`--send` back to my conversation id | not needed>

## Dibs bookkeeping request (for the dibs-block hook, rule 1307)

When asking a Claude Code session to record state, give it the block to append, not tool-call steps:

    ```dibs
    claim <id>
    note <id>: <one checkpoint>
    append <id> ## <Section>
      <text>
    done <id> sha=<sha> tests="<command>" docs=<files> :: <summary>
    atlas <subsystem>: <change>
    ```

Codex, opencode and agy have no hook: ask them to use the MCP tools or CLI instead.

## Worker and manager checkpoint State

Both use this fixed block in their living checkpoint; see `work-tracking.md` for values and an
example. Workers refresh it at each milestone and heartbeat. Managers also maintain the plan
checkpoint described in `plans-and-state.md`.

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
