---
description: Decide with `sessioneer --next`, checkpoint, automatically continue quota-limited work on a capable receiver, or ask for other rotations, park or wait.
disable-model-invocation: true
---

Take the next step by the `session-flow` state table. Quota continuation of authorized work uses
its automatic handoff and exact-model launch path; other rotations ask first. A session that
ended or died without a handoff is `/takeover`'s path instead.

**Arguments:** $ARGUMENTS (optional: a plan id, a handoff id, or a short description of the next piece of work when there is no Dibs plan)

---

## 1. Decide

Run `sessioneer --next --json`. Add the target session (`sessioneer --next <name> --json`) when this session is not the one deciding, and `--plan <id>`, `--handoff <id>` or `--intent step-end|wait|done` when the next step is already known.

Read `state` (`GO`, `WARM_TIGHT`, `CHECKPOINT`, `ROTATE`, `PARK`, `WAIT`, `DONE` or `UNKNOWN`), `why`, `trigger`, `receiver`, `reset_at`, `prompt_kind`, `needs_approval` and `warnings`, and follow skill `session-flow`'s state table. The numbers live only in its `thresholds.conf`. Say the decision in two lines before acting.

When the binary is missing or the call fails, measure context and run `sessioneer --usage` yourself, read the state from `thresholds.conf`, and say in the reply that you fell back.

## 2. Clean up (always, before continuing or launching)

Run skill `session-flow`, "Clean up before leaving", and report in one line what was already clean.

## 3. Ask before assuming

Quota-driven continuation already has launch authorization under `session-flow`. Do not ask that
routine question again. Read its "Automatic quota handoffs" procedure, including explicit opt-outs
and model, effort, account and permission checks. Ask only unresolved work questions; carry them
when the quota limit requires it, and let the receiver ask before dependent work.

Follow skill `session-flow`, "Questions": collect every question that stops the next step (leftovers of this session and anything the next step's work order leaves open; read it with `todo_next` / `todo_show` first, without claiming) and ask each one with the question tool, recommended answer first, in as many rounds as needed. Do not continue or launch until the answers are in; at the carry quota limit, carry them in the handoff instead.

## 4. Act on the state

- **GO:** continue here. For a plan, `todo_next`, `todo_claim` the step it returns, and follow its work order.
- **WARM_TIGHT / CHECKPOINT:** finish the current step, write the checkpoint, update the plan and records, and release claims. Start no large step.
- **ROTATE:** file the handoff with skill `session-handoff` unless a plan step's work order already carries everything the receiver needs, then launch under "Launch and finish" with the receiver the decision names or your own choice from `session-flow` "Choose the receiver". Add `--dry-run` first when the prompt matters. Report the receiver's name, finish what is left here, and leave this session running: Sessioneer archives it as soon as it is idle and holds no claim.
- **PARK:** file the handoff, release claims, and say when quota resets.
- **WAIT:** the session and relevant plan lines from `session-flow`, then the status phrase; the claim may stay.
- **DONE:** closer checks, clear what this session spawned, then `This session:`, relevant `Plan <id>:` lines and `Safe to archive this session.`

## 5. Offer path

With no hook, or when Andres would rather tap than wait for a launch, post the rotation with `sessioneer --offer` as `session-flow`, "Handoff and prompt", describes, and check the session's live offer first so you do not duplicate one.

## 6. Launch and finish

For quota continuation, use `session-flow`, "Exact-model launch", when `--rotate` would discard the
required model or effort. Other rotations use its `--rotate` forms, shaping options and refusals.
Tell Andres the receiver's name, agent, model, effort, profile and workdir, and that Sessioneer
archives this session once it is idle and claim-free. If the launch is refused, say why and leave
the session as it is; reconcile any uncertain launch before retrying. Nothing is pushed as part
of a rotate.

Afterwards finish anything still left (answer a peer, record a last checkpoint), clear what this session spawned ("Clear what you spawned"), and confirm no claim is held (`todo_claim_status`). After a rotate the last line is **"Waiting on other work: the receiver <name> takes over; Sessioneer archives this session once it is idle."** When you continued here instead, say **"Safe to archive this session."** only once nothing is held; if something is still open (a claim, an unanswered question, uncommitted work that is not yours), say what blocks archiving instead.
