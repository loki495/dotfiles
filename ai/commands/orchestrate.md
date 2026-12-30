---
description: Run a whole Dibs plan: launch a worker per task, verify each one's evidence, loop until the plan is finished.
disable-model-invocation: true
---

Run a whole Dibs plan (from any agent; each worker's agent is chosen by tier and remaining quota): launch a worker session per task (right agent, model, effort), in parallel where tasks don't block each other, verify each one's evidence against its done requirements, send it back until it is really done, archive it, and loop until the plan is finished. `/rotate` decides one next step; this does the whole plan.

**Arguments:** $ARGUMENTS (a plan id; with none, the plan of a task this session holds a claim on, else ask)

---

## 1. Read the plan and check there is room

- `todo_show` the plan and every open child (`todo_list`, batch `todo_show`). Note for each task: its work order, `tier`, `repos`, dependencies/blockers, `decision needed` flags, and its **step Contract** (skill `orchestrator-worker`, `plans-and-state.md`, "Step Contract": Done-when, Evidence, Files likely, Repo, Branch/worktree, Model/effort, Blocked by) and the done requirements it implies (tests, docs, atlas, evidence expected). A task missing a Contract field: derive it from the rules (docs and tests with the change, atlas stamp, closed tasks) and write it into the task before launching.

You are the manager: you size, write the Contracts, launch one worker per step, review and ask Andres. You do not implement plan steps; small edits and read-only questions are exempt.
- Decide like `/rotate` step 1: `sessioneer --next --json`, falling back to context size and `sessioneer --usage` for every agent and profile.
- **Not GO** (skill `session-flow` state table, numbers in its `thresholds.conf`): do not start the loop here. Clean up as `session-flow`, "Clean up before leaving", then ROTATE: launch a new orchestrator with the prompt `/orchestrate <id>. Answers already given: <decisions>`, receiver chosen under "Choose the receiver" from the **balanced** tier at medium effort, as `personas.md` and `model-routing.md` say (the orchestrator routes and checks evidence against the step Contract; judging code goes to the interpreter and reviewer). End with **"Safe to archive this session."** only once nothing is held. When every agent that could run the work is in PARK, stop, say when quota resets, and do not launch.

## 2. Ask before assuming (once, up front)

Collect every open question across the whole plan: `decision needed` tasks, ambiguous repos or branches, pushes, anything frontier-tier. Ask every one with the question tool (Claude: AskUserQuestion; Codex: its user-input tool, else a numbered list at the end of the reply), one explanation each, recommended option first. There is no limit on questions per batch or on batches: if the tool caps a call, make several and repeat until nothing is left to assume. Workers are told not to ask Andres anything the plan already answers, so decide here.

## 3. Schedule

Build the dependency graph from the plan (explicit blockers, plus implicit ones: two tasks editing the same files, same repo checkout, a migration or shared config one of them changes, a task that consumes another's output). A task is **ready** when everything it depends on is verified done. Launch the ready set in parallel only when they:

- touch disjoint files (give each its own worktree if they share a repo and could overlap; the live-deployment rule still applies),
- don't compete for the same live claim, container, port or database,
- fit the quota (cap concurrent workers at 3 unless Andres says otherwise).

Otherwise serialize. Say the graph and the first wave in a few lines before launching.

## 4. Launch each worker

Per task pick **agent, model, effort** (a code-changing step never uses the lightweight no-claim worker; give it the worktree and branch from its Contract) as `session-flow` "Choose the receiver" says: the task's `tier` if set, else by work type. Re-read `sessioneer --usage` before each wave and weigh the models the whole wave asks for, so one agent isn't drained while another sits idle. Name agent, model, effort and reason before launching, and record each launched worker's name and conversation id in the plan checkpoint so it can be archived ("Clear what you spawned").

`sessioneer --workdir <repo or worktree> --agent <a> --model <m> --effort <e> --mode auto [--profile <p>] --task <tid> --tag "worker,project <name>" "<prompt>"`

`--task <tid>` (Claude workers) binds the session to its step: the Dibs block hook claims `<tid>` at the first prompt, so the prompt does not need a text claim, and the session is refused `[work <other id>]` and `[work new]` lines (`[work none]` stays allowed).

Prompt (small, self-contained):
`You are a worker for plan <id>. As soon as you have read your task, rename yourself with `sessioneer --session <own name or conversation id> --set-name "[worker] <plain words on what you work on, no record ids>"`, then use the new name in claim identity and peer messages. Your task <tid> is claimed for you by the launch (`--task`); claim it yourself (agentName <agent>:<session name>:<conversation id>) only when the work order says it is unclaimed, and follow its work order and step Contract (Done-when, Evidence, Files likely, Repo <path>, Branch/worktree <branch and path>, Blocked by <ids or none>, Cost <size, tier>). You take this one step: one claim, one worktree, one branch (a PR when the repo's delivery mode says so) for code; touch only Files likely. Done means every Done-when check holds, with the Evidence in a todo_comment: commit SHA, test command and its output, doc/atlas changes. Do not push. Do not ask Andres anything the task does not leave open; message the orchestrator (<my session name>) with sessioneer --send for blockers. When finished, complete the task with that evidence and release the claim. <decisions from step 2 that apply>.`

Wait without polling: run each launch's completion in the background (`sessioneer --wait --timeout 3600 ...` as a background Bash command, which re-invokes you when the worker goes idle), or answer peer messages as they arrive. A worker that is `blocked` on a prompt only Andres can answer: tell him which session and why.

## 5. Verify, never trust the report

When a worker reports done, check it yourself against the task's done requirements, cheaply (read-only):

- `todo_show` the task: evidence comment present, status, claim released.
- The commit exists and touches what the task said (`git log`, `git show --stat`); diff matches the work order, nothing out of scope.
- Re-run the stated tests or checks, or at least the one that proves the claim; docs, atlas and follow-up tasks updated as required.
- Anything the worker said it could not do is recorded, not silently dropped.

**Not met:** `sessioneer --resume <conversation id> "Not done: <each unmet requirement, what you checked, what is expected>. Finish it and report evidence."` and wait again. Repeat until verified. If a worker fails the same requirement twice, raise effort, then tier (not frontier without Andres), or take it over; if still stuck, release it, file the blocker in Dibs and tell Andres.

**Met:** make sure its claim is released and the task closed with the evidence, then archive the worker as `session-flow`, "Clear what you spawned", says. Update the plan body (task done, SHA, what unblocked), recompute the ready set and launch the next wave. Back to step 4.

## 6. Finish

When every task is verified done, or the rest are blocked on Andres: check the plan's own done requirements (docs, atlas, closed tasks, leftover worktrees and branches this run created), complete or update the plan in Dibs, release your claims (`todo_claim_status`), and report: tasks done with SHAs, anything blocked and why, unpushed commits (ask before pushing, naming remote and branch), quota used. Inside `## Status`, put `This session: nothing left` or each leftover with `(owner: <who>)`, then `Plan <id>: closed` or the current open count and every step with an owner or NEXT action. End with **"Safe to archive this session."** only after claims are released and every leftover has an owner. The Plan line describes plan completion separately; see `session-flow`, "Done with open plan steps".

Keep Dibs current as you go: if this session dies mid-run, a fresh `/orchestrate <id>` must be able to resume from the plan, the task states and the live `sessioneer --list` alone.
