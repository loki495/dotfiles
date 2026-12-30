#!/usr/bin/env bash
# Stop: block ending a turn whose last 3 non-empty lines lack the rule-1226 status line (one of the fixed
# phrases), once per turn (stop_hook_active), failing open when the message is absent.
# Every problem found (status, plain question, launch offer, structure, dibs block, claims, idle sessions, lesson)
# is collected and emitted as ONE block asking for the complete reply again; dibs-block.py stop runs before the claims check.
# Structure (stop-structure.py, tracked sessions only): STOP_GATE_FORMAT=block|log|off, default block; accepted or refused
# "Format: plain" replies are appended to format-bypass.jsonl and style notes to format-notes.jsonl in STOP_GATE_STATE_DIR
# (default ~/.local/state/stop-gate). Tracked = SESSIONEER_SELF set; peer = last user prompt starts "[sessioneer peer:".
# A repeated stop allows with a warning. DIBS_STOP_GATE=off skips the gate; Dibs outages warn and allow.
# A session whose exact cwd is registered in STOP_GATE_SKIP_DIR (fresh, user-owned entry) is skipped entirely.
# DIBS_CLAIMS_CMD overrides the command (tests); it receives --held-by=<session id> appended.
# Questions: a reply that waits on Andres to decide (or the older "Waiting on Andres:", or a last paragraph ending in "?")
# blocks once per turn unless the turn called AskUserQuestion (stop-gate-launch.py --asked; an unreadable transcript allows).
# Waiting for him to run or review something is not a question. A tracked reply that gives being headless or
# non-interactive as the reason for not asking blocks the same way (stop-structure.py, no_ask_excuse).
# Launch offer: "Continue in a different session" blocks once unless this turn called AskUserQuestion or the
# session already launched one with sessioneer (stop-gate-launch.py; an unreadable transcript allows).
# Checkpoint: an unfinished status (Continue or Waiting) of a session holding a claim blocks once when the transcript's
# last successful git commit, cherry-pick, revert, am, merge or rebase has no Dibs checkpoint after it
# (stop-gate-launch.py --checkpoint).
# Lesson check: the first completion status of a session whose transcript shows work (an edit, a Dibs claim or
# completion, a failed tool call) asks once for a draft lesson. Marker in STOP_GATE_STATE_DIR; if it cannot be
# written nothing is asked. DIBS_LESSON_PROMPT=off disables it.
input=$(cat)
# One-off sessions that must return exactly what they were asked (e.g. a bridge extraction) opt out by
# registering their exact working directory in a private runtime dir, never inside the directory itself
# (a repo cannot ship the opt-out). The entry must be owned by this user and touched in the last 30 minutes.
cwd=$(jq -r '.cwd // empty' <<<"$input")
if [ -n "$cwd" ]; then
  skip="${STOP_GATE_SKIP_DIR:-${XDG_RUNTIME_DIR:-$HOME/.cache}/dibs-stop-gate-skip}/$(printf %s "$cwd" | sha256sum | cut -c1-32)"
  [ -f "$skip" ] && [ -O "$skip" ] && [ -n "$(find "$skip" -mmin -30 2>/dev/null)" ] && exit 0
fi
here=$(dirname "$0")
session=$(jq -r '.session_id // empty' <<<"$input")
msg=$(jq -r '.last_assistant_message // empty' <<<"$input")
active=$(jq -r '.stop_hook_active // false' <<<"$input")
transcript=$(jq -r '.transcript_path // empty' <<<"$input")
tail3=$(grep -v '^[[:space:]]*$' <<<"$msg" | tail -n 3)
status=$(grep -oE 'Safe to archive this session\.|Continue in this session:|Continue in a different session:|Waiting on (Andres( to (run|review|decide))?|other work):' <<<"$tail3" | tail -n 1)
off=false; [ "${DIBS_STOP_GATE:-}" = off ] && off=true
checking=false; [ "$off" = false ] && [ "$active" != true ] && [ -n "$msg" ] && checking=true

reasons=()
sysmsgs=()
emit() {
  local sm="" r="" p
  for p in "${sysmsgs[@]}"; do sm="${sm:+$sm | }$p"; done
  if [ "${#reasons[@]}" -gt 0 ]; then
    for p in "${reasons[@]}"; do r="${r:+$r$'\n'}- $p"; done
    r="Stop gate found ${#reasons[@]} problem(s):"$'\n'"$r"$'\n'"Fix all of them in one pass. Re-send the complete reply in the same section format (## Result first), with all the original content plus whatever is asked above, with any dibs block or [complete ...] line repeated verbatim, and ending with ## Status."
    jq -n --arg r "$r" --arg m "$sm" '{decision: "block", reason: $r} + (if $m == "" then {} else {systemMessage: $m} end)'
  elif [ -n "$sm" ]; then
    jq -n --arg m "$sm" '{systemMessage: $m}'
  fi
  exit 0
}

state_dir=${STOP_GATE_STATE_DIR:-$HOME/.local/state/stop-gate}
log_line() { # file, jq args...
  local file=$1; shift
  mkdir -p "$state_dir" 2>/dev/null && jq -cn --arg time "$(date -u +%FT%TZ)" --arg session "$session" "$@" >>"$state_dir/$file" 2>/dev/null
}

# Section format of a tracked session's reply; a bypass or note is logged, a problem blocks only in mode block.
if [ "$off" = false ] && [ -n "$msg" ] && [ -n "$session" ] && [ -n "${SESSIONEER_SELF:-}" ]; then
  mode=${STOP_GATE_FORMAT:-block}
  case "$mode" in block|log|off) ;; *) mode=log ;; esac
  asked=true; peer=false
  if [ -f "$transcript" ]; then
    [ "$("$here/stop-gate-launch.py" --asked "$transcript" 2>/dev/null)" = none ] && asked=false
    [ "$("$here/stop-gate-launch.py" --peer "$transcript" 2>/dev/null)" = peer ] && peer=true
  fi
  res=$(jq -n --arg message "$msg" --argjson peer "$peer" --argjson asked "$asked" --arg mode "$mode" \
    '{message: $message, tracked: true, peer: $peer, asked_question: $asked, mode: $mode}' | "$here/stop-structure.py" 2>/dev/null)
  if [ -n "$res" ] && jq -e . >/dev/null 2>&1 <<<"$res"; then
    if [ "$active" != true ]; then
      while IFS= read -r line; do [ -n "$line" ] && [[ $line != *AskUserQuestion* ]] && reasons+=("$line"); done < <(jq -r '.problems[]?' <<<"$res")
    else
      while IFS= read -r line; do [ -n "$line" ] && sysmsgs+=("$line"); done < <(jq -r '.problems[]?' <<<"$res")
    fi
    [ -z "$status" ] && status=$(jq -r '.status // empty' <<<"$res")
    if [ "$mode" != off ]; then
      bypass=$(jq -c '.bypass // empty' <<<"$res")
      [ -n "$bypass" ] && log_line format-bypass.jsonl --argjson b "$bypass" --argjson lines "$(grep -vc '^[[:space:]]*$' <<<"$msg")" \
        '{time: $time, session: $session, lines: $lines, reason: $b.reason, accepted: $b.accepted}'
      [ "$(jq '.notes | length' <<<"$res")" -gt 0 ] && log_line format-notes.jsonl --argjson n "$(jq -c .notes <<<"$res")" '{time: $time, session: $session, notes: $n}'
    fi
  fi
fi

if [ "$checking" = true ] && [ -n "$session" ] && [ -z "$status" ]; then
  reasons+=("Rule 1226: the reply has no valid status line. If waiting on the user, ask it with AskUserQuestion first. If you handed this session over, use Safe to archive. If your message included a dibs block or [complete ...] line, repeat those lines too.")
fi
if [ "$checking" = true ]; then
  body=$(printf '%s' "$msg" | python3 -I -c '
import re, sys
lines = sys.stdin.read().splitlines()
plain = bool(lines and lines[0].strip().startswith("Format: plain"))
if plain and sys.argv[1] == "true":
    # Only remove a complete trailing inventory, leaving earlier prose visible.
    end = len(lines)
    while end and not lines[end - 1].strip(): end -= 1
    i = end - 2
    while i >= 0 and re.fullmatch(r"Plan [1-9][0-9]*: .+", lines[i].strip()): i -= 1
    if i >= 0 and lines[i].strip().startswith("This session:"):
        if i and lines[i - 1].strip().startswith("Now:"): i -= 1
        lines = lines[:i] + lines[end - 1:]
else:
    kept, in_status, fenced = [], False, False
    for line in lines:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"^## \S", line):
            in_status = bool(re.fullmatch(r"## Status\s*", line))
            if in_status: continue
        if not in_status: kept.append(line)
    lines = kept
status = re.compile(r"^(Safe to archive this session\.|Continue in (this|a different) session:|Waiting on (Andres( to (run|review|decide))?|other work):)")
print(next((line for line in reversed(lines) if line.strip() and not status.match(line)), ""))
' "$(jq -r '.bypass.accepted // false' <<<"${res:-null}" 2>/dev/null)")
  if [[ $status =~ ^Waiting\ on\ Andres(\ to\ decide)?:$ ]] || grep -q '^## Decisions for Andres[[:space:]]*$' <<<"$msg" || [[ "$body" =~ \?[[:space:]*_\`\)\"]*$ ]]; then
    if [ -f "$transcript" ] && [ "$("$here/stop-gate-launch.py" --asked "$transcript" 2>/dev/null)" = none ]; then
      reasons+=("Rule 930: this reply waits on Andres or ends with a question, but the turn called no AskUserQuestion. Ask it with AskUserQuestion now: Decide, Context, Why and Risk lines, a (Recommended) option first, each option description starting Next:.")
    fi
  fi
fi

block=$("${DIBS_BLOCK_CMD:-$here/dibs-block.py}" stop <<<"$input" 2>/dev/null)
block_msg=$(jq -r '.systemMessage // empty' <<<"$block" 2>/dev/null)
[ -n "$block_msg" ] && sysmsgs+=("$block_msg")
if [ "$(jq -r '.decision // empty' <<<"$block" 2>/dev/null)" = block ]; then
  reasons+=("$(jq -r '.reason // "Dibs block step refused the reply."' <<<"$block")")
fi
[ "$off" = true ] && emit
[ -n "$session" ] || emit

if [ -n "${SESSIONEER_SELF:-}" ] && [ "${mode:-off}" != off ] && [ -n "$res" ]; then
  task=null
  [[ ${SESSIONEER_TASK:-} =~ ^[1-9][0-9]*$ ]] && task=$SESSIONEER_TASK
  plan_result=$(jq -cn --argjson plans "$(jq -c '.plans // []' <<<"$res")" --argjson task "$task" '{plans:$plans, task:$task}' | "$here/stop-plan-check.py" 2>/dev/null)
  while IFS= read -r line; do [ -n "$line" ] && sysmsgs+=("$line"); done < <(jq -r '.notes[]?' <<<"$plan_result" 2>/dev/null)
  if [ "$active" = true ]; then
    while IFS= read -r line; do [ -n "$line" ] && sysmsgs+=("$line"); done < <(jq -r '.problems[]?' <<<"$plan_result" 2>/dev/null)
  elif [ "$mode" = block ]; then
    while IFS= read -r line; do [ -n "$line" ] && reasons+=("$line"); done < <(jq -r '.problems[]?' <<<"$plan_result" 2>/dev/null)
  elif [ "$mode" = log ] && [ "$(jq '.problems | length' <<<"$plan_result" 2>/dev/null)" -gt 0 ]; then
    log_line format-notes.jsonl --argjson n "$(jq -c '[.problems[] | "would block: " + .]' <<<"$plan_result")" '{time: $time, session: $session, notes: $n}'
  fi
fi

offer=""
if [ "$status" = 'Continue in a different session:' ] && [ "$active" != true ]; then
  if [ -f "$transcript" ] && [ "$("$here/stop-gate-launch.py" "$transcript" 2>/dev/null)" = missing ]; then
    offer='ask with AskUserQuestion whether to launch the next session (recommended option: launch now), and on yes launch it with sessioneer --rotate, which needs every claim released first'
    reasons+=("A proposal to continue in a different session must offer to launch it (rule 930): $offer.")
  fi
fi

read -r -a cmd <<<"${DIBS_CLAIMS_CMD:-docker exec -u www-data dibs-app php artisan todo:agent:claims}"
claims_state=""  # "", ok or failed; the claims query runs at most once per stop
fetch_claims() {
  [ -n "$claims_state" ] && { [ "$claims_state" = ok ]; return; }
  claims_state=unreachable
  out=$(timeout 8 "${cmd[@]}" --held-by="$session" 2>/dev/null) || return 1
  claims_state=unreadable
  count=$(jq 'length' <<<"$out" 2>/dev/null) || return 1
  claims_state=ok
}

# Unfinished claimed work committed since the session's last Dibs checkpoint: ask for one, once (a repeated stop only
# warns). Claim-free small edits are not asked, and a Dibs outage skips the check.
case "$status" in
  'Continue in this session:'|'Continue in a different session:'|'Waiting on Andres'*|'Waiting on other work:')
    if [ -n "$msg" ] && [ -f "$transcript" ] \
      && [ "$(printf '%s' "$msg" | "$here/stop-gate-launch.py" --checkpoint "$transcript" 2>/dev/null)" = missing ] \
      && fetch_claims && [ "$count" -gt 0 ]; then
      if [ "$active" = true ]; then
        sysmsgs+=("Stopped with unfinished work committed since the last Dibs checkpoint; write a checkpoint or handoff.")
      else
        reasons+=("This session committed since its last Dibs checkpoint and ends with unfinished work. Write a checkpoint or handoff comment on the claimed task or plan (todo_comment, or a \`\`\`dibs block with a note <id>: line) with the commit SHA, the state and the next step, so a cold session can continue.")
      fi
    fi ;;
esac

case "$status" in
  'Continue in this session:'|'Waiting on Andres'*|'Waiting on other work:') emit ;;
esac

if ! fetch_claims; then
  if [ "$claims_state" = unreachable ]; then
    sysmsgs+=("Stop gate skipped: Dibs unreachable or errored, so open claims were not checked.")
  else
    sysmsgs+=("Stop gate skipped: unreadable answer from Dibs, so open claims were not checked.")
  fi
  emit
fi
held=$(jq -r 'map("task \(.issueId)") | join(", ")' <<<"$out")

# Idle, unarchived sessions this session launched. Only completion statuses care; an unreachable or refused
# lookup (no tracked caller, host agent down) adds nothing so the gate never blocks on missing data.
idle=""
case "$status" in
  'Safe to archive this session.')
    read -r -a scmd <<<"${SESSIONEER_SPAWNED_CMD:-sessioneer --spawned --json}"
    sout=$(timeout 8 "${scmd[@]}" 2>/dev/null) || sout=""
    idle=$(jq -r 'if .ok == true then [.sessions[]? | select(.status == "idle" and (.archived // false) != true) | .name] | join(", ") else "" end' <<<"$sout" 2>/dev/null) || idle="" ;;
esac

# True at most once per session: claiming the marker is part of the test, so ask only when about to block.
lesson_due() {
  [ "${DIBS_LESSON_PROMPT:-}" != off ] && [ -n "$status" ] || return 1
  local dir marker
  [ -f "$transcript" ] && [ -r "$transcript" ] || return 1
  dir=${STOP_GATE_STATE_DIR:-${XDG_RUNTIME_DIR:-$HOME/.cache}/dibs-stop-gate}
  marker="$dir/lesson-$(printf %s "$session" | tr -c 'A-Za-z0-9_-' _)"
  [ ! -e "$marker" ] || return 1
  grep -qE '"name":"(Edit|Write|MultiEdit|NotebookEdit|mcp__dibs__todo_claim|mcp__dibs__todo_complete)"|"is_error":true' "$transcript" || return 1
  mkdir -p "$dir" 2>/dev/null && : 2>/dev/null >"$marker"
}
lesson="Lesson check (asked once per session): did an error, a correction, a blocked or failed action, or a better way come up that would prevent a repeat? If yes, search Dibs first (todo_search, one or two keywords, then a synonym, open and closed); add a recurrence comment to a match, else file a draft with todo_create: title 'Lesson: <do or avoid>', labels lesson, draft and fitting 'trigger <key>' labels, an idempotency key, the project's Area and Group, and body lines Summary (max 120 characters), Symptom, Cause, Do instead, Evidence, Confidence, Hits and Last seen, Expires (Dibs guide 2272). Keep the draft label and mention the id. Skip one-off facts that code or git history already record. If there is nothing, say 'No lesson to file.' in the reply, which still ends with its status line"

parts=()
[ "$count" -gt 0 ] && parts+=("holds $held")
[ -n "$idle" ] && parts+=("has idle sessions it launched that are not archived ($idle)")
if [ "${#parts[@]}" -gt 0 ]; then
  problem=$(IFS=';'; printf '%s' "${parts[*]}" | sed 's/;/ and /')
  if [ "$active" = true ]; then
    sysmsgs+=("Stopped while this session $problem; release, complete or archive them.")
    emit
  fi
  steps=()
  if [ "$status" = 'Continue in a different session:' ]; then
    [ "$count" -gt 0 ] && steps+=("write the handoff as a comment on the main claimed task and label that task handoff (session-handoff skill), give Andres its id, then release with todo_release")
  else
    [ "$count" -gt 0 ] && steps+=("only if the final status is Safe to archive this session., output [complete <id> | sha=... tests=\"...\" | notes] or release with todo_release and a comment saying what is left")
  fi
  [ -n "$idle" ] && steps+=("run sessioneer --reap to archive the idle claim-free ones, or archive them as the session-flow skill describes")
  reasons+=("This session $problem. Fix everything in one pass: $(IFS=';'; printf '%s' "${steps[*]}" | sed 's/;/; and /').")
fi
lesson_due && reasons+=("$lesson.")
emit
