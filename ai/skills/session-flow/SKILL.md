---
name: session-flow
description: The one state machine for continuing, parking, rotating and cleaning up sessions, with the thresholds file, how to choose the receiving agent, how to ask and how to clear spawned sessions. Use at every step boundary, near quota or a big context, before launching or replacing a session, and before a final status line.
---

# Session flow

One decision for "continue here or somewhere else". Numbers live only in `thresholds.conf` in this
directory: read it, do not restate them elsewhere. Rules: 728 (the state table), 930 (questions),
1226 (status line), and the spawned-session cleanup rule.

## Inputs

`sessioneer --next` decides: it reads this session's context size, idle time and quota readings and
returns the state, `why`, `trigger`, `receiver`, `reset_at`, `prompt_kind`, `needs_approval` and any
threshold warnings. Add `--json` for those fields, a target when the session is not the one
deciding, and `--intent step-end|wait|done` when the next step is already known. The session is
never woken and no model runs.

Fall back to measuring yourself only when the binary is missing or the call fails, and say that you
did:

- Context size in tokens (status line or transcript) and minutes idle (cache warm or cold).
- `sessioneer --usage`: `session` and `week_all` percent and reset time, per agent and Claude profile
  (`personal` is `~/.claude`, `work` is `~/.claude-work`).
- Whether work waits on Andres or another session, and whether a plan has more steps.

Check before a long step, at step boundaries and before expensive tool batches. Claude's
`quota-check` tool hook also warns during a turn; agents without that hook make these checks
themselves. Do not wait for an exhausted session to write its first useful checkpoint.

## States

| State | When | Do |
| --- | --- | --- |
| GO | Context below `CTX_GO_MAX`, quota below `QUOTA_GO_MAX`, cache warm | Continue here. |
| WARM_TIGHT | Context or quota between the GO and park/rotate limits, or account burn headroom below `BURN_HEADROOM_MULTIPLIER` steps | Finish the current step, then CHECKPOINT. Start no large step. |
| CHECKPOINT | A step ends while running tight (`--intent step-end`), or before any leaving | Write the checkpoint, update the plan and records, release claims. |
| PARK | Quota at `QUOTA_PARK` or account burn headroom below `BURN_PARK_MULTIPLIER`, and no other agent or profile has room | File the handoff, release, say when quota resets. Offer `sessioneer --schedule-reset AGENT[:PROFILE] --approve` with exactly one of `--wake TARGET`, `--handoff ID`, or `--plan ID` when parking for quota and a future reset is available; schedule only with approval. |
| ROTATE | A trigger fired (context at `CTX_ROTATE`, cold cache with big context, quota) and another agent or profile has room | File the handoff and launch the receiver; Sessioneer archives this session as soon as it is idle and holds no claim. |
| WAIT | Waiting on Andres or another session (`--intent wait`), or the session is blocked | Session and relevant plan lines, then the status phrase; the claim may stay. When the wait is on other sessions, run `sessioneer --waiting-on NAMES` (tracked session names, never conversation ids) (comma separated session names) so the dashboard shows it; `sessioneer --waiting-on none` when you resume. |
| WAIT on a session | The wait is on another session (a worker, receiver or peer) | Never wait silently. (1) Send it a `--send` asking it to message you when it finishes, parks or blocks. (2) Pick your own recheck time from when the other session is expected to finish (its own estimate, its task size, or the quota reset time), and schedule it with `schedule_wake` (`schedule_reset` when the wait is on a quota reset). The recheck runs `sessioneer --list`/`--show` on it and answers a blocked prompt only by relaying it to Andres. Each recheck that finds the wait still open schedules the next one. Do not use `CronCreate`: it dies with the process. (3) A peer `--wake` cannot target your own session. Waiting on a blocked or dead session counts as stuck: tell Andres. |
| DONE | This session's work is finished (`--intent done`) and every leftover has an owner | Closer checks, clear spawned sessions, then the session and plan lines below, ending "Safe to archive this session." |
| DONE_PLAN_OPEN | This session's scope is finished but its plan still has open steps | Still DONE when each step has an owner or NEXT action. Follow "Done with open plan steps" below; no receiver launch is required. |
| UNKNOWN | No facts could be read | Measure by hand (Inputs) and decide from those. |

Output of a decision: state, why, trigger, the receiver's agent and profile, the reset time, the
prompt kind, whether approval is needed, and any warnings. Say the state and its reason in two lines
before acting; the model, effort and workdir follow "Choose the receiver".

## Questions

Quota-driven continuation of already authorized work has standing authorization. Follow
"Automatic quota handoffs" below without asking the routine launch question again. Other
rotation reasons and unresolved work decisions still use the question procedure here.

Every unresolved question, and every rotation offer outside that authorization, goes through the agent's question
tool (Claude: AskUserQuestion; in Sessioneer it appears as a prompt band), one decision per question,
recommended option first. Never leave "waiting for you to pick" as plain text. Only an agent with no
question tool uses a numbered list at the end of the reply.

Every session Sessioneer launches, headless or tmux, can ask Andres and block on the prompt; it can also hand the
question to another session. Being headless or non-interactive is never a reason to skip asking, and the stop gate
rejects it. Only a subagent started with the Agent tool cannot ask: it returns its questions to the session that
started it, which asks them.

A proposal outside that authorization offers to launch it (recommended: launch now); on yes, release
claims and run `sessioneer --rotate` ("Handoff and prompt"). Claude's stop gate blocks a "Continue in a
different session" ending that has neither the question nor a launch.

Collect questions before the handoff when quota is under `QUOTA_CARRY`. Answers already given go in
the handoff under Decisions made. At or above `QUOTA_CARRY`, carry the open ones under Open questions
and the receiver asks them. The receiver asks only what Decisions made does not cover.

## Choose the receiver

Used by ROTATE, `/rotate` and `/orchestrate`.

- **Agent and model:** the highest-ranked entry that fits the work in `orchestrator-worker`,
  `model-routing.md` ("Model routing by work type"), installed, listing the model, and with quota
  room. Rank order is a preference: pick a lower entry when it fits better or spreads load. Skip an
  agent or profile at `QUOTA_PARK` or more. Record the remaining step's required tier and effort
  before choosing: never downgrade advanced work to balanced or mechanical because quota is free.
  An already authorized advanced step may continue on a capable advanced model. Frontier and new
  advanced planning or judgment work still need Andres's approval.
- **`--next` receiver:** it carries the model and effort of the source's own tier (`model`,
  `effort`, `tier`, `auto_start`), never a lower tier. `auto_start: false` (the source tier is
  unknown, or it is frontier) means ask Andres before launching it.
- **Profile (Claude only):** the account the work belongs to, `work` for the Work area or a repo of
  the current job, else `personal`. Pass `--profile` explicitly for a handoff so an inherited
  `CLAUDE_CONFIG_DIR` cannot select the wrong account.
- **Effort:** the tier's supported effort. **Mode:** preserve or narrow the source's permissions
  while retaining the tools the step needs. Codex uses workspace-write with on-request approvals
  when `--mode` is omitted, `plan` for read-only work, and `full` only with separate authorization.
  Claude accepts its own modes; `auto` is not a Codex mode. **Workdir:** the repo or worktree the
  step names, else this one.
- Pushes, real-world actions and frontier tiers still need Andres's approval before launching.

## Automatic quota handoffs

Andres authorized automatic continuation between agents and eligible profiles when quota is low,
exhausted or the current provider cannot serve the work. This covers the existing workload and
successive receivers, not new tasks, paid fallback, frontier escalation or wider permissions.
An explicit instruction to wait, stop, use a particular provider/account, or disable continuation
takes precedence. A plan's explicit `Auto-continue: off` also disables automatic launching.
Absence of that setting does not revoke this quota-specific authorization. The plan line
`Auto-continue agents: <agent>[, <agent>]` limits which agents may receive the work; the `--next`
receiver respects it. Receivers stay in the source's tier, never a downgrade. Context-only
rotations keep the normal question procedure unless separately authorized.
The CLI's legacy `needs_approval: true` on quota rotations describes a routine launch offer;
standing authorization satisfies that offer only. It never overrides a separate work/action gate.
Context can win the CLI's `trigger` when quota is also high: inspect current quota before treating
a context-triggered decision as context-only.

1. When quota is WARM_TIGHT, finish only a safely bounded action and checkpoint. Do not start a
   large step. At the park threshold or a confirmed provider quota failure, start no new work:
   prepare the handoff while tools still run. Unknown or stale quota is not proof of exhaustion
   or availability; refresh it or park with the uncertainty recorded. A code failure is not a
   reason to retry work on another provider.
2. Read the next work order and choose its required tier, persona, model effort, tools and
   project/account eligibility using `model-routing.md`. Keep the original goal, accepted
   decisions, workdir and branch/worktree. Verify the agent's model listing and live quota;
   the `--next` receiver already holds the same-tier model and effort; check it still fits the
   remaining work. Skip unavailable models and capped accounts. A stronger permitted non-frontier model is preferable to a
   downgrade; when no capable eligible receiver remains, file the handoff and PARK.
3. Write the `session-handoff` comment before releasing claims. Include the required tier,
   effort, permission constraints, failed provider/model and any unresolved questions. Record
   automatic continuation authorization for the receiver. Finish or reconcile in-flight tools;
   do not replay uncertain external effects. Complete or release all source claims, and check
   for live claims or an existing replacement before starting anything. Only the source or one
   designated takeover session launches its successor; peer observers do not race it.
4. Use the exact-model launch path below. Announce the receiver's agent, model, effort, account,
   workdir and reason, then launch without another routine approval question. Unanswered work
   questions travel with the handoff; the receiver asks before any work that depends on them.
   Permission/tool restrictions must be reproducible or stricter, and the receiver must still
   be able to perform the step. Do not map Claude `auto` to Codex `full`: the latter removes the
   sandbox and approval prompts. No permission setting or action approval is expanded by a handoff.
5. Verify the launch result and replacement link, record the receiver, and stop editing the
   transferred work. A successful process exit alone is insufficient. If the call times out or
   the link fails after a receiver may have started, inspect `--list --json` and `--show` before
   doing anything else. Never blindly launch again. If no safe outcome can be established, park
   and report it. Do not retry a failed candidate repeatedly or bounce back to an exhausted account.

The receiver reads the newest handoff, verifies actual model/effort and permissions before making
changes, claims the task and re-verifies its state. If the running model is weaker than required,
it stops before substantive work and chooses a capable receiver. It inherits this same quota
procedure and keeps the checkpoint current so another hop can continue cold.

Automatic early wake: on a quota-triggered `WARM_TIGHT`, `CHECKPOINT`, `ROTATE` or `PARK`,
`quota-check.sh` runs `sessioneer --auto-wake "$SESSIONEER_SELF"`, which keeps one reset wake queued
for the session's tightest window (repeats are safe; a turn end with a Status other than "Waiting on
other work:", a rotation or archiving cancels it). When the hook reports that the wake was not
scheduled, schedule one with `--schedule-reset` before stopping. The wake's prompt, "The quota
window has reset. Continue where you left off.", is the one prompt `context-budget.sh` lets past its
cold-cache block; any other prompt after a long idle is still blocked once.

Park gate (Claude): at PARK, `quota-check.sh` denies new work: file edits, subagents, claims, MCP
tools outside Dibs, test runs and any Bash command off its read-only list. Reads, read-only Bash,
`git add`/`git commit` of finished work, every `sessioneer` command and the other Dibs tools still
run, which is what the PARK row needs. When Andres wants the session to keep working anyway, ask
him through the question tool; only after he approves, run the `--lift-park` command the deny
message names. The lift lasts until a check leaves PARK.

An already exhausted or unavailable source cannot run a hook or prepare a new handoff. An active
replacement uses `takeover` to recover the saved checkpoint and complete source conversation;
never seize a verified live claim or assume the source's tools stopped with its model. These
dotfiles provide agent-driven proactive handoffs, not a background watchdog for dead sessions.

### Exact-model launch

A cross-agent `--rotate` accepts `--model` and `--effort` only for a model listed in
`model-routing.md`. Built-in plan auto-continue keeps the same-tier model and effort and starts
only when the receiver's `auto_start` is true. Do not use a path that would lose the required
capability. After the checks and claim release above, use a fresh Sessioneer launch with an
explicit receiver model and supported effort:

```bash
sessioneer --agent <receiver> --model <verified-model> --effort <supported-effort> \
  --workdir <repo-or-worktree> --replaces <source-conversation-id> \
  --set-name <receiver-name> --tag "handoff receiver,project <name>" \
  "Continue from the newest handoff in Dibs task <id>. Read it, verify your model/effort and permissions against its Work requirements, claim the task, re-verify State, then follow Next steps. Quota continuation of this workload is authorized under session-flow. Ask its unresolved work questions before dependent actions."
```

Pass a Claude profile explicitly. Supply the source's permission mode and tool rules only when
the receiver can enforce them. For Codex, omitting `--mode` deliberately chooses its documented
workspace-write sandbox with on-request approvals; `--mode plan` is read-only. `--mode full`
requires separate authorization for that permission scope. OpenCode exposes no `--effort` or
permission-mode flags here: omit unsupported flags only when its verified capabilities still meet
the work requirements; otherwise skip it. Do not replace a required effort with a prompt hint.

Direct launch records `--replaces` after starting the receiver, so the verification and uncertain
launch handling above are required. Sessioneer archives only an idle, claim-free source without a
pending question; do not kill it manually to make a handoff succeed.

## Handoff and prompt

- Plan with more steps: `--plan <id>`. The receiver is told to `todo_next` on the plan, claim the
  step it returns (agentName `<agent>:<session name>:<conversation id>`) and follow its work order,
  so the step carries every answer it needs; an answer it lacks goes into the step first.
- Anything parked or half done: `--handoff <id>` for the task that carries the handoff (`session-handoff`
  owns where it goes and the template). The receiver reads it, claims it, re-verifies its state with
  commands, and checks that the source's claims are free before working.
- Small work with nothing to carry: `--prompt "<text>"`, one self-contained prompt with goal, repo,
  branch, decisions, files, commands, out of scope.
- The handoff holds Goal, Decisions made, State, Next steps and Don't, not narrative or the old
  session's claims about its own work. The receiver re-verifies State with commands (git, tests,
  Dibs) and does not trust the description. Substantial work keeps the rule 1468 personas, with a
  different agent or model verifying where possible.
- Launch: `sessioneer --rotate (--plan <id> | --handoff <id> | --prompt "<text>") [--agent <a>]
  [--model <m>] [--effort <level>] [--profile <p>] [--workdir <dir>] [--set-name "<name>"]
  --tag "handoff receiver,project <name>"`, with `--dry-run` first when the prompt matters. The
  receiver does not inherit the source's tags, so `--tag` sets them (rule 2302). The target defaults to this session; name one when the
  receiver replaces another session. Without the shaping options the receiver keeps the source's
  agent, workdir, effort and profile, and it must be Claude or Codex, so name `--agent` for any
  other agent. A cross-agent rotate refuses `--model` and `--effort`, a tool-less session cannot
  rotate, and the call refuses while the source holds a Dibs claim, so release claims first. Report
  the receiver's name, agent, model, effort, profile and workdir. Do not keep working on the same
  step afterwards: Sessioneer archives this session once it is idle and holds no claim (see
  "Archive a replaced session"). A push still needs Andres's explicit confirmation.
- Name the source so a hand-started receiver can be linked to it. The handoff's `Session:` field
  does this for `--handoff`. For a plan, put `Session: <agent> <conversation id>` (from `sessioneer
  --whoami`) in the step's checkpoint comment; for a prompt, in the prompt text. `--rotate` itself
  records the link, and so does a plain launch with `--replaces <this session>`.
- Built-in plan auto-continue: a plan body with its own line `Auto-continue: on` (case-insensitive; `online` or a
  mention in a sentence is off) lets the session start the receiver itself instead of posting an
  offer. Run `sessioneer --next --plan <id> --post --no-gates`; `--no-gates` is your affirmation that
  the plan's gates are met (checkpoint written, records current, no claims held). Only a ROTATE with
  a receiver starts one; the output then has `auto-continued: <receiver name>`. If it did not start,
  `auto_continue_note` (`--json`) says why and the normal offer is posted. The plan text comes from
  `SESSIONEER_PLAN_CMD`; unset or failing means off. The parse is strict: every `Auto-continue:` line
  outside ``` fences must say exactly `on` (an `off` or other value anywhere turns it off). It also
  needs `SESSIONEER_CLAIMS_CMD` set, and starts one receiver per source; a second call reports the
  existing receiver and posts no offer.
  This opt-in path is separate from standing quota authorization. Its account-only receiver
  selection is not proof of model/effort suitability; use "Exact-model launch" when needed.
- Offer path: `sessioneer --offer --handoff <id>`, `--offer --plan <id>` or `--offer "<text>"` posts
  the same rotation as a band on the dashboard for Andres to tap, and `--offer --clear` withdraws
  it. Hooks that post it themselves do so with `sessioneer --next --post`; do not duplicate an
  offer that is already live.

## Clean up before leaving

Before continuing past a step boundary, launching a receiver or parking, do all of these even if they
"should already be done", and report in one line what was already clean.

- **Claims:** complete (`todo_complete` with evidence) or release (`todo_release` with what is left
  and the exact next step) every claim this session holds.
- **Records:** update the plan body and the finished step (commit SHA, what is next, what blocks
  it), file follow-ups, close finished tasks, update the `lesson` and `research` records the work
  changed.
- **Lessons:** if an error, a correction, a blocked action or a better way came up, search Dibs, then
  add a recurrence comment to the match or file one record labelled `lesson` and `draft` (format and
  trigger labels: Dibs guide 2272). Drafts are never injected. Claude's stop gate asks this once per
  session; other agents ask it themselves here.
- **Docs, tests and atlas:** anything the committed work makes wrong is fixed in the repo; touched
  atlas subsystems get a hint, stamped with the SHA on the default branch.
- **Files:** delete scratch files, temp scripts, `/tmp` outputs, stray state files and temporary
  branches or worktrees this session created. Look at each before deleting; leave anything that is
  not yours.
- **Peers:** `sessioneer --peers`; tell any peer working on the same repo what changed.
- **Pushes:** commits that are unpushed are reported and asked about, never pushed without Andres.

## Archive a replaced session

One procedure for every case where a session is replaced: a rotate receiver, a takeover, a parked
coordinator or worker, a session whose quota ran out. Sessioneer does it, with no prompt, as soon as
the receiver has started and the source is idle, holds no Dibs claim and has no pending question
(the `sessioneer-flow-reap` timer, every 30 seconds, plus an attempt at once when the link is
recorded). It never forces a working or blocked source, and an archived session stays resumable with
its transcript readable, so a receiver that still has to read the source loses nothing.

What links a receiver to its source:

- `sessioneer --rotate` (the CLI, `/rotate`, the dashboard band and auto-continue) records it.
- A plain launch with `sessioneer --workdir <dir> --replaces <source> "<prompt>"` records it.
- In Claude, the `continuation-link` prompt hook finds the source in a prompt: `/takeover
  <agent> [profile] <id>`, a `Source session:` or `Session: <agent> <id>` line, and in the first
  prompt only the `Session:` field of a handoff the prompt names or the `Session:` line of the plan
  comment it names ("resume plan N from comment M"). It runs `sessioneer --replaces` and says so in the session's context.
- Anywhere else (Codex, OpenCode, no hook): run `sessioneer --replaces <source name or conversation
  id>` as the first step, before any other work.

The receiver does not archive the source by hand and does not wait for its own claim. A source that
still holds a claim or is working stays until it is idle and claim-free: transfer or release the
claim (takeover) and it is archived on the next pass. `--replaces` refuses the receiver's own
launcher (the launcher uses `--rotate` or `--replaces` at launch instead), the receiver itself and a
source already replaced by another live session. Without Sessioneer:
recheck the source (`sessioneer --show`, `todo_claim_status`) and `sessioneer --kill` it only when it
is idle and claim-free, never with `--force`, never another agent's session.

## Done with open plan steps

"Safe to archive this session." describes this session only. State plan completion separately;
"All planned work is done." is retired as a status phrase. Before every final reply, read the
plan's children (`todo_show` on the plan) when the work belongs to a plan. A session may end once
every step it worked on is closed or has a recorded owner. An open plan step can own a session
leftover without a live claim, but its next actor must be named.

1. Every tracked final reply puts `This session: nothing left` or
   `This session: <leftover> (owner: <who>); <leftover> (owner: <who>)` before its status phrase.
   Each leftover needs its own owner: a plan step, live claim or named person. Then put one line
   per relevant plan: `Plan <id>: closed` or
   `Plan <id>: N open steps: <step id> (owner: <who>), <step id> (NEXT: <actor and action>)`.
   List every open direct child exactly once, including blocked steps. An open plan with no open
   children says `Plan <id>: 0 open steps:`. Omit Plan lines only when the work belongs to no plan (a parent task without the `plan` label is not one).
   An optional `Now: <activity>` precedes `This session:`; the status phrase stays last, inside
   `## Status`. These lines replace `Done covers:` and also apply to `Format: plain` replies.
   The stop gate checks plan state, open count and ids against Dibs at every stop; an unavailable
   Dibs check warns and allows, so verify manually when possible. Owner text is required but is
   not verified against Dibs.
2. With leftover work and a live manager, the worker's result block names the open steps and the
   worker is not archived until the manager takes them (see `orchestrator-worker`, "Manager role").
3. Open, unclaimed plan steps need no receiver: name them in the closing comment and keep the plan's
   `NEXT:` handoff line current (rule 729 item 4). Launch a receiver only when Andres asks (rule 930),
   then follow ROTATE: handoff, release, launch, archive; the status is
   `Continue in a different session: plan <id> steps <ids>`.
4. Release every claim before the final status; the stop gate still blocks a status that holds claims.
   Work that no plan step or claim owns must be recorded as a plan step first.

## Clear what you spawned

Before "Safe to archive this session.", archive every session or worker
this session launched: idle, claim-free ones with `sessioneer --kill <name or conversation id>` (add
`--agent <agent>`; no `--force` on a working or blocked one). Record each launch (name and
conversation id) in the task checkpoint at launch, because `--list` does not yet show who spawned
a session. A session that is still working is not archived; the status is then Waiting on other work,
and you run `sessioneer --waiting-on NAMES` for it first (`--waiting-on none` once you resume).
A session you replaced is archived by Sessioneer (above); kill it yourself only when no link exists.
Never archive another agent's session.

## Sessioneer commands every agent should know

`sessioneer --usage`, `--whoami`, `--peers`, `--list [--json]`, `--show TARGET`, `--send TARGET "msg"`,
`--kill TARGET`, `--replaces SOURCE`, `--waiting-on NAMES|none`, `--next [TARGET] [--json]`, `--rotate (...)`, `--offer [--clear]`, `--take-over TARGET`,
and the launch form in "Handoff and prompt". Read `peer-sessions` before messaging another session.

Account burn is measured from recent account-wide quota snapshots. Its next-step cost is the observed rate multiplied by `BURN_STEP_MINUTES`, a time-budget proxy rather than a per-session measurement. Model and effort are context only. The `burn` object in `--next --json` shows the estimate and limiting window; insufficient or stale history leaves the fixed percentage limits in force. Snapshots start accumulating on flow evaluations.
