#!/usr/bin/env bash
# Advisory quota check for work tools; all errors leave the tool call alone.
exec 2>/dev/null
umask 077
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

base=${XDG_RUNTIME_DIR:-$HOME/.cache}/agent-quota-check
mkdir -p "$base" || exit 0
[[ -d $base && ! -L $base && -O $base ]] || exit 0
chmod 700 "$base" || exit 0
key=$(printf '%s' "$session" | sha256sum) || exit 0
key=${key%% *}
lock=$base/$key.lock
if ! mkdir "$lock"; then
  # A killed hook can leave a lock behind. A normal check ends within 3 seconds.
  now=$(date +%s) || exit 0
  lock_time=$(stat -c %Y "$lock") || exit 0
  [[ $lock_time =~ ^[0-9]+$ ]] && (( now - lock_time > 10 )) || exit 0
  rmdir "$lock" || exit 0
  mkdir "$lock" || exit 0
fi
trap 'rmdir "$lock"' EXIT
now=$(date +%s) || exit 0
marker=$base/$key
if [[ -f $marker ]]; then
  read -r previous < "$marker" || true
  if [[ $previous =~ ^[0-9]{1,12}$ ]] && (( now >= previous && now - previous < interval )); then
    exit 0
  fi
fi
printf '%s\n' "$now" > "$marker" || exit 0
decision=$(timeout 3 "${SESSIONEER_BIN:-sessioneer}" --next "${SESSIONEER_SELF:-$session}" --json) || exit 0
state=$(jq -er 'select(.ok == true) | .state | select(. == "WARM_TIGHT" or . == "CHECKPOINT" or . == "ROTATE" or . == "PARK")' <<<"$decision") || exit 0
trigger=$(jq -er '.trigger | select(type == "string")' <<<"$decision") || exit 0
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
# A quota-tight session keeps one wake queued for its reset, so a hard cutoff still gets resumed. The wake runs
# through Sessioneer; a failure is reported in the advisory because nothing else would warn the session.
note=
if [[ $trigger == quota && -n ${SESSIONEER_SELF-} ]]; then
  if ! wake=$(timeout 3 "${SESSIONEER_BIN:-sessioneer}" --auto-wake "$SESSIONEER_SELF" --json 2>&1) || ! jq -e '.ok == true' <<<"$wake" >/dev/null; then
    reason=$(jq -er '.message | select(type == "string" and length > 0)' <<<"$wake") ||
      reason="no reply${wake:+ ($(head -n 1 <<<"$wake" | cut -c 1-200))}"
    note=" Automatic reset wake not scheduled: ${reason}. Schedule one yourself with sessioneer --schedule-reset before stopping."
  fi
fi
jq -n --arg state "$state" --arg note "$note" '{hookSpecificOutput: {hookEventName: "PreToolUse", additionalContext: ("Quota flow state " + $state + ". Follow skill session-flow for an automatic quota handoff; do not repeat the launch permission question. Determine the required model tier and effort for the remaining work and choose a receiver capable of both. Checkpoint and record the handoff, then release claims before launching the receiver. If no capable receiver is available, park the work. This advisory does not authorize substantive actions beyond the user’s existing instructions." + $note)}}'
exit 0
