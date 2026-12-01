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

## States

| State | When | Do |
| --- | --- | --- |
| GO | Context below `CTX_GO_MAX`, quota below `QUOTA_GO_MAX`, cache warm | Continue here. |
| WARM_TIGHT | Context or quota between the GO and park/rotate limits | Finish the current step, then CHECKPOINT. Start no large step. |
| CHECKPOINT | A step ends while running tight (`--intent step-end`), or before any leaving | Write the checkpoint, update the plan and records, release claims. |
| PARK | Quota at `QUOTA_PARK` or more and no other agent or profile has room | File the handoff, release, say when quota resets. Offer a scheduled wake-up (`at`) only when the job exists; phase 3 adds it. |
| ROTATE | A trigger fired (context at `CTX_ROTATE`, cold cache with big context, quota) and another agent or profile has room | File the handoff and launch the receiver; Sessioneer archives this session as soon as it is idle and holds no claim. |
| WAIT | Waiting on Andres or another session (`--intent wait`), or the session is blocked | Status line only; the claim may stay. When the wait is on other sessions, run `sessioneer --waiting-on NAMES` (tracked session names, never conversation ids) (comma separated session names) so the dashboard shows it; `sessioneer --waiting-on none` when you resume. |
| DONE | The plan or request is finished (`--intent done`) | Closer checks, clear spawned sessions, then "Safe to archive" or "All planned work is done". |
| UNKNOWN | No facts could be read | Measure by hand (Inputs) and decide from those. |

Output of a decision: state, why, trigger, the receiver's agent and profile, the reset time, the
prompt kind, whether approval is needed, and any warnings. Say the state and its reason in two lines
before acting; the model, effort and workdir follow "Choose the receiver".

## Questions

Every question, and every proposal to continue in a new session, goes through the agent's question
tool (Claude: AskUserQuestion; in Sessioneer it appears as a prompt band), one decision per question,
recommended option first. Never leave "waiting for you to pick" as plain text. Only an agent with no
question tool uses a numbered list at the end of the reply.

A proposal to continue in a new session offers to launch it (recommended: launch now); on yes, release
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
  agent or profile at `QUOTA_PARK` or more. Frontier, or an advanced tier that only plans or judges,
  needs Andres's approval.
- **Profile (Claude only):** the account the work belongs to, `work` for the Work area or a repo of
  the current job, else `personal`. Pass `--profile` only when it differs from this shell's
  `CLAUDE_CONFIG_DIR`.
- **Effort:** the tier's effort. **Mode:** `--mode auto` for a direct launch (Codex takes `plan` or
  `full`); `--rotate` keeps the source's mode where the receiver can reproduce it. **Workdir:** the
  repo the step names, else this one.
- Pushes, real-world actions and frontier tiers still need Andres's approval before launching.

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
- Auto-continue: a plan body with its own line `Auto-continue: on` (case-insensitive; `online` or a
  mention in a sentence is off) lets the session start the receiver itself instead of posting an
  offer. Run `sessioneer --next --plan <id> --post --no-gates`; `--no-gates` is your affirmation that
  the plan's gates are met (checkpoint written, records current, no claims held). Only a ROTATE with
  a receiver starts one; the output then has `auto-continued: <receiver name>`. If it did not start,
  `auto_continue_note` (`--json`) says why and the normal offer is posted. The plan text comes from
  `SESSIONEER_PLAN_CMD`; unset or failing means off. The parse is strict: every `Auto-continue:` line
  outside ``` fences must say exactly `on` (an `off` or other value anywhere turns it off). It also
  needs `SESSIONEER_CLAIMS_CMD` set, and starts one receiver per source; a second call reports the
  existing receiver and posts no offer.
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

## Clear what you spawned

Before "Safe to archive this session." or "All planned work is done.", archive every session or worker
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
