# Model tiering and routing by work type

Reference for the `orchestrator-worker` skill; read it when the decision tree in `SKILL.md` points here.

## Agent priorities

Prefer Claude for planning, architecture and mid/high-level coding; Codex is the close
second choice. Apply the ranked lists below to new sessions and bounded workers. Keep an
active session on its current model while it can finish its step; this preference alone is
not a reason to restart or move its context. Quota, an unavailable model/tool or an authorized
account boundary can require the next capable entry in the same tier.

Use OpenCode, Luna, Haiku and agy for bounded mechanical work so the planning and coding
models retain capacity for judgment. Their existing mechanical order below is unchanged.
Examples include running established test/lint commands and summarizing results, enumerating
files or catalog entries, applying a specified rename, and formatting known content. Choosing
what behavior should change, diagnosing an unfamiliar failure, interpreting an ambiguous
review finding and checking process/security races remain judgment work.

Delegate mechanical work when either existing cost gate applies: roughly 10k or more tokens
of expected tool output, or more than about 15 repetitive records. Treat this as a required
routing decision, not a suggestion to consider after doing the work yourself. Reuse an
available cheap runner for a fixed verification batch when that avoids another cold start.
For a small task needing up to three calls, work inline when launching a worker would cost
more than it saves. A large batch does not lower the reasoning tier its decisions require.

## Model Tiering

The orchestrator and the worker do fundamentally different work and should normally
run different-cost models — this is the point of the split, not an incidental detail:

- **Orchestrator**: plans, decomposes, resolves ambiguity, reviews correctness. Stay
  on whatever model the orchestrating session was already launched with — don't
  switch up to the strongest/most expensive model available "just because" the
  session is now acting as an orchestrator. The split isn't "orchestrator must be
  the priciest model"; it's "workers should be cheaper than the orchestrator."
- **Worker**: executes one already-decomposed, bounded task. Use the **cheapest
  model, in any available tool, that's capable of doing it satisfactorily** — not
  just the orchestrating tool's own cheap tier. Workers run more often, and
  sometimes in parallel, so their per-token cost is what actually compounds; this is
  where token spend is controlled, and it's controlled better by actually comparing
  options than by defaulting to whatever's already open. See
  [In-Process vs Cross-Tool](launching-workers.md#in-process-vs-cross-tool) for how to compare across
  tools without making the comparison itself expensive.

**A fork is not a lever for model cost.** A fork always runs on the orchestrating
session's own model and reasoning effort. In Codex, a full-history fork cannot accept
model/effort overrides; select a fresh/no-history worker for supported overrides. Other tools
follow their declared launch capabilities; never assume an ignored override succeeded. Forking saves
tokens a different way: it inherits full context and shares the prompt cache, so
there's no cold-start re-derivation the way a fresh agent has. Choose between a fork
and a fresh/cross-tool worker based on which cost actually dominates for the task at
hand — context re-derivation (fork wins) or per-token price (a cheaper fresh
worker wins) — not out of habit. See also
[Research Delegation](plans-and-state.md#research-delegation) for this same tradeoff applied to
research specifically.

Model tier isn't the only source of savings, and for tool-call-heavy tasks it usually
isn't the dominant one. A worker that makes many tool calls builds a large context
over the course of its own run; doing that exploration in a disposable worker means
the growth gets discarded when the worker finishes, instead of becoming permanent,
repeatedly-re-read context in a long-running orchestrator session — a real audit found
one delegated task whose worker context grew past 400k tokens over ~80 tool calls, and
containing that inside a worker rather than the orchestrator was worth far more than
the model-tier difference alone, since an orchestrator's accumulated context gets
re-read on every subsequent turn for the rest of the session. A task expected to need
many tool calls or a large exploration footprint is worth delegating for this reason
by itself, even before comparing model prices — this is also why it's part of the
[escalation criteria](plans-and-state.md#when-this-applies) above.

Bump a worker to a stronger model only when the bounded task itself genuinely
requires deep reasoning (diagnosing a subtle bug, reconciling conflicting
constraints) — not by default "to be safe," and not just because it's the model
already running. Whichever model gets picked, state *why* — "cheapest capable option
available" is a real justification, but it has to have actually been checked against
the alternatives, not assumed. Record the exact worker model, which tool it ran in,
and that justification as a `todo_comment` on the plan issue. Don't assume a model's cost or availability
from its name; verify with the tool's own model listing before launching
(`opencode models`, `codex debug` / `-c model=...` docs, `agy models`, etc.).

### Model routing by work type

The canonical list for picking agent, model and reasoning effort; general sessions, workers and
`sessioneer --agent/--model` all use it. Pick the tier from the work, then take the
highest-ranked entry whose agent is installed, has quota, and lists the model. Entries are
`agent model, effort`. Effort is named even where a tool has no flag: `sessioneer --effort <level>` sets it on a
Claude launch (low, medium, high, xhigh, max; fixed at spawn) and a Codex launch (a level the model
lists; needs a prompt), other agents take it via their own setting or the prompt.
Temperature is left at each tool's default.

**mechanical**: read/search, matching (comparing code or output against a spec or a list), renames, formatting, running lint/tests, bulk edits with a clear spec. All mechanical and matching work goes to DeepSeek on opencode first: the free model, then the paid opencode-go one when the free one is out of quota. Tell every worker or session you launch the same.
1. opencode `opencode/deepseek-v4.1-flash-free` (saves Claude and Codex quota for planning and important work)
2. opencode `opencode-go/deepseek-v4.1-flash` (when the free model has no quota)
3. codex `gpt-6-luna`, low
4. claude `claude-haiku-5-5`, low
5. opencode `opencode-go/claude-haiku-5-5`, low
6. agy `gemini-3.8-flash-low`

**balanced**: the default; implementing a decided plan step, diff review, docs, discussion.
1. claude `claude-sonnet-5-5`, medium
2. codex `gpt-6.1-terra`, medium
3. opencode `openai/gpt-6.1-terra`, medium
4. agy `gemini-3.8-flash-high`
5. agy `claude-sonnet-4-6`

**advanced**: planning, architecture, audit design, subtle debugging, multi-file refactors with design choices.
1. claude `claude-opus-5-5`, high
2. codex `gpt-6.1-sol`, high
3. opencode `openai/gpt-6.1-sol`, high
4. agy `claude-opus-4-6-thinking`

**frontier**: the hardest problems only (races, security-critical design, a stuck advanced attempt).
1. codex `gpt-6-astra`, max
2. claude `claude-fable-5-2`, max
3. claude `claude-opus-5-5`, max

- **Personas**: the tier and effort for each persona (orchestrator balanced; designer and
  interpreter advanced; test builder balanced at high effort; implementer balanced or mechanical;
  runner and closer mechanical; reviewer advanced) are in the `personas.md` matrix; pick agent
  and model from the tier lists here.
- **Choosing**: rank 1 is the preferred model for the tier; lower ranks are fallbacks for no
  quota (see Quota awareness), a missing install or a model missing from the tool's listing. A
  fallback keeps the tier's listed effort. If the list runs out, move *up* one tier, never down
  for advanced or frontier work.
- **Launching without a prompt**: mechanical sessions and workers (the list above) are launched
  as needed without asking Andres, with the agent, model and reason stated. Planning, advanced
  work and any larger or longer session still need his go-ahead before launching. Quota-driven
  continuation of already authorized work follows `session-flow`'s standing launch authorization;
  this does not permit a downgrade, new work, paid/frontier escalation or wider permissions.
- **Coordinate**: sessions talk to each other. When you see changes, claims or branches that are
  not yours, run `sessioneer --peers` and `--send` the owner to split or sequence the work
  (skill `peer-sessions`) rather than editing around them silently.
- **Frontier needs Andres's approval first**, plus a `sessioneer --usage` check. Advanced is the
  ceiling for an autonomous choice. Start at the listed effort; raise it (low, medium, high,
  xhigh, max) before raising the tier when the model is right but sloppy.
- **Verify before launching**: names come from each tool's own listing (`codex debug models`,
  `opencode models`, `agy models`) as of 2026-10-26, and the luna < terra < sol ordering is
  inferred from the names. Re-check when a listing changes and edit this list, not the rule that
  points here.
- State the tier, model, effort and reason as the worker launch reporting format requires and
  record them in the plan comment.

### Cost gates and lightweight workers

Decided 2026-10-07 from a 7-day transcript audit (the full numbers and the model-by-phase
rule are in `model-routing.md`, "Model routing by work type", and rule 926): a worker's cold
start (this skill is ~15k tokens, plus the plan, task, and research/lesson lookups) and
four-plus Dibs calls per task cost more than they save on a small task, and in-process
workers were inheriting the orchestrator's Opus model.

- Delegate when the work would put roughly 10k+ tokens of tool output in the orchestrator's
  context, not because it is "multi-step". Do 3 or fewer calls inline.
- For fresh workers, set model/effort explicitly using supported parameters. Full-history forks
  inherit model/effort and cannot accept overrides in Codex; never pass unsupported parameters.
- **Lightweight worker** (the default for bounded in-process tasks that change no code: research, read-only checks, mechanical bulk reports): a self-contained
  prompt of about 400 words (goal, absolute paths, acceptance criteria, what to return in
  300 words or less). It skips this protocol, the claim/heartbeat/complete cycle, and
  the research/lesson lookups. The orchestrator checks the research cache before
  launching, reviews the result, and records the phase in one `todo_comment` and one
  `todo_complete` per task. Use the full worker template in `roles-and-workers.md` only for long-running,
  cross-tool, or parallel workers where a live claim is what prevents a collision.
  **A step that changes code never uses the lightweight worker.** It gets the full worker
  protocol: its own task, claim, worktree and branch, so a worker that dies with edits leaves a
  task trace and a branch to recover.
- The orchestrator session is short-lived: plan and dispatch, then hand off. Review of
  the result happens from the diff, in a fresh session if the orchestrator's context is
  large.

The orchestration protocol itself must not depend on a particular model's identity —
the same project should be able to swap worker models later (a free tier, a stronger
coding model, a different provider) without changing anything else.

## Standing delegation request and bounded-worker contract

Rule 926 is the standing request to use subagents for qualifying work, within the current tool's
launch constraints. Delegate expected output above roughly 10k tokens and mechanical bulk work above
about 15 records; do up to three calls inline. A task's advanced reasoning requirements still control
its tier: bulk input does not make design/review mechanical. Verify available agent/model/quota from
the tool's actual listing; follow this file's ranked lists and never downgrade advanced/frontier work.
Before every launch, state and record agent, model, effort, mechanism and why. Frontier needs Andres's
approval and a usage check; planning/larger/longer sessions keep their existing go-ahead requirement.
An already authorized launch needs no repeated permission. Compare context re-derivation against a
fresh cheaper worker; forks inherit context/model/effort and do not provide a cheaper model.
Give bounded workers self-contained briefs (goal, absolute allowed paths, acceptance, return format;
about 400 words) and returns of at most 300 words. They skip the full protocol/Dibs cycle only when they change no code; the parent
records results in one batched update. Independent cross-tool/persona workers follow their assigned
claim protocol. Verify a sample of mechanical bulk results and batch independent tool calls.
