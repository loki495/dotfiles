#!/usr/bin/env bash
# Quota check for work tools. Advises on tight quota states and, at PARK, denies calls that change anything;
# every other error leaves the tool call alone.
umask 077

secure_base() {
  base=${XDG_RUNTIME_DIR:-$HOME/.cache}/agent-quota-check
  mkdir -p "$base" || return 1
  [[ -d $base && ! -L $base && -O $base ]] || return 1
  chmod 700 "$base" || return 1
}

if [[ ${1-} == --lift-park ]]; then
  if [[ $# -ne 2 || ! $2 =~ ^[0-9a-f]{64}$ ]]; then
    echo "usage: quota-check.sh --lift-park <64 lowercase hex session key>" >&2
    exit 2
  fi
  secure_base 2>/dev/null || { echo "quota-check: the state directory is missing or unsafe" >&2; exit 1; }
  : > "$base/$2.lift" || { echo "quota-check: could not write the lift file" >&2; exit 1; }
  echo "PARK gate lifted for session key $2 until a check reports a state other than PARK."
  exit 0
fi

exec 2>/dev/null
input=$(cat) || exit 0
session=$(jq -er 'select(.hook_event_name == "PreToolUse") | .session_id | select(type == "string" and length > 0)' <<<"$input") || exit 0

thresholds=${SESSION_FLOW_THRESHOLDS:-$(dirname "$(readlink -f "$0")")/../skills/session-flow/thresholds.conf}
interval=${QUOTA_CHECK_SECONDS-}
quota_go=${QUOTA_GO_MAX-}
if [[ -r $thresholds ]]; then
  while IFS= read -r line; do
    if [[ -z ${QUOTA_CHECK_SECONDS+x} && $line =~ ^[[:space:]]*QUOTA_CHECK_SECONDS[[:space:]]*=[[:space:]]*([^[:space:]#]*) ]]; then
      interval=${BASH_REMATCH[1]}
    elif [[ -z ${QUOTA_GO_MAX+x} && $line =~ ^[[:space:]]*QUOTA_GO_MAX[[:space:]]*=[[:space:]]*([^[:space:]#]*) ]]; then
      quota_go=${BASH_REMATCH[1]}
    fi
  done < "$thresholds"
fi
[[ $interval =~ ^[0-9]{1,8}$ ]] || interval=30
interval=$((10#$interval))
[[ $quota_go =~ ^[0-9]{1,3}$ ]] || quota_go=80
quota_go=$((10#$quota_go))
(( quota_go <= 100 )) || quota_go=80

secure_base || exit 0
key=$(printf '%s' "$session" | sha256sum) || exit 0
key=${key%% *}
lock=$base/$key.lock
marker=$base/$key
gate_note=

# The marker holds "<timestamp> <state>"; a timestamp alone reads as UNKNOWN.
read_marker() {
  previous=
  cached=UNKNOWN
  [[ -f $marker ]] || return 0
  local rest=
  read -r previous rest < "$marker" || true
  [[ $previous =~ ^[0-9]{1,12}$ ]] || previous=
  [[ $rest =~ ^[A-Z_]+$ ]] && cached=$rest
  return 0
}

write_marker() {
  local tmp
  tmp=$(mktemp "$base/.$key.XXXXXX") || return 0
  if printf '%s %s\n' "$now" "$1" > "$tmp"; then
    mv -f "$tmp" "$marker" || rm -f "$tmp"
  else
    rm -f "$tmp"
  fi
}

note=
wake_done=
# A quota-tight session keeps one wake queued for its reset, so a hard cutoff still gets resumed. The wake runs
# through Sessioneer; a failure is reported in the advisory because nothing else would warn the session.
auto_wake() {
  wake_done=1
  [[ $trigger == quota && -n ${SESSIONEER_SELF-} ]] || return 0
  local wake reason
  if ! wake=$(timeout 3 "${SESSIONEER_BIN:-sessioneer}" --auto-wake "$SESSIONEER_SELF" --json 2>&1) || ! jq -e '.ok == true' <<<"$wake" >/dev/null; then
    reason=$(jq -er '.message | select(type == "string" and length > 0)' <<<"$wake") ||
      reason="no reply${wake:+ ($(head -n 1 <<<"$wake" | cut -c 1-200))}"
    note=" Automatic reset wake not scheduled: ${reason}. Schedule one yourself with sessioneer --schedule-reset before stopping."
  fi
}

# Exits after printing a deny when the classifier refuses the call. A broken classifier allows the call and says so.
park_gate() {
  [[ -e $base/$key.lift ]] && return 0
  local gate verdict decision why
  gate=$(dirname "$(readlink -f "$0")")/park-gate.py
  if ! verdict=$(python3 "$gate" <<<"$input") || ! decision=$(jq -er '.decision | select(. == "allow" or . == "deny")' <<<"$verdict"); then
    gate_note=" The park gate failed to classify this call (python3 or park-gate.py is unusable), so it was allowed."
    return 0
  fi
  [[ $decision == deny ]] || return 0
  why=$(jq -r '.why | strings' <<<"$verdict")
  jq -n --arg why "$why" --arg note "$note" --arg cmd "$(readlink -f "$0") --lift-park $key" '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: ("Quota flow state PARK: new work is blocked (" + $why + "). Allowed while parked: Read, Grep and Glob, read-only Bash, git add and git commit, every sessioneer command, and Dibs records except claims. Do now: checkpoint your work, file the handoff, release your claims and schedule the reset wake (skill session-flow, PARK). To lift this block, run: " + $cmd + " (only after Andres approves it through the question tool)." + $note)}}'
  exit 0
}

cached_gate() {
  read_marker
  if [[ $cached == PARK ]]; then
    park_gate
    if [[ -n $gate_note ]]; then
      jq -n --arg note "$gate_note" '{hookSpecificOutput: {hookEventName: "PreToolUse", additionalContext: ("Quota flow state PARK." + $note)}}'
    fi
  fi
  exit 0
}

if ! mkdir "$lock"; then
  # A killed hook can leave a lock behind. A normal check ends within 3 seconds.
  now=$(date +%s) || cached_gate
  lock_time=$(stat -c %Y "$lock") || cached_gate
  [[ $lock_time =~ ^[0-9]+$ ]] && (( now - lock_time > 10 )) || cached_gate
  rmdir "$lock" || cached_gate
  mkdir "$lock" || cached_gate
fi
trap 'rmdir "$lock"' EXIT
now=$(date +%s) || exit 0
read_marker
if [[ -n $previous ]] && (( now >= previous && now - previous < interval )); then
  cached_gate
fi
decision=$(timeout 3 "${SESSIONEER_BIN:-sessioneer}" --next "${SESSIONEER_SELF:-$session}" --json) || { write_marker UNKNOWN; exit 0; }
state=$(jq -er 'select(.ok == true) | .state | select(type == "string" and test("^[A-Z_]+$"))' <<<"$decision") || { write_marker UNKNOWN; exit 0; }
trigger=$(jq -er '.trigger | select(type == "string")' <<<"$decision") || { write_marker UNKNOWN; exit 0; }
if [[ $state == PARK && $trigger != quota ]]; then
  write_marker OTHER
  rm -f "$base/$key.lift"
  exit 0
fi
write_marker "$state"
if [[ $state == PARK ]]; then
  auto_wake
  park_gate
else
  rm -f "$base/$key.lift"
fi
[[ $state == WARM_TIGHT || $state == CHECKPOINT || $state == ROTATE || $state == PARK ]] || exit 0
if [[ $trigger != quota ]]; then
  [[ $state != PARK && ( $trigger == context || $trigger == cold_cache ) ]] || exit 0
  agent=$(jq -er '.source.agent | select(type == "string" and test("^[A-Za-z0-9_.@-]+$"))' <<<"$decision") || exit 0
  profile=$(jq -er '.source.profile | select(type == "string" and test("^[A-Za-z0-9_.@-]+$"))' <<<"$decision") || exit 0
  usage=$(timeout 3 "${SESSIONEER_BIN:-sessioneer}" --usage) || exit 0
  jq -e --arg agent "$agent" --arg profile "$profile" --argjson threshold "$quota_go" '
    .agents[$agent].profiles[$profile] | select(.ok == true) |
    [ .quota.session.pct, .quota.week_all.pct ] | any(type == "number" and . >= $threshold)
  ' <<<"$usage" >/dev/null || exit 0
fi
if [[ -z $wake_done ]]; then
  auto_wake
fi
jq -n --arg state "$state" --arg note "$note$gate_note" '{hookSpecificOutput: {hookEventName: "PreToolUse", additionalContext: ("Quota flow state " + $state + ". Follow skill session-flow for an automatic quota handoff; do not repeat the launch permission question. Determine the required model tier and effort for the remaining work and choose a receiver capable of both. Checkpoint and record the handoff, then release claims before launching the receiver. If no capable receiver is available, park the work. Stay in the same model tier (model-routing.md) with its effort; never downgrade; a higher tier, frontier or new work needs Andres. This advisory does not authorize substantive actions beyond the user’s existing instructions." + $note)}}'
exit 0
