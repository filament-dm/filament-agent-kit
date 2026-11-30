#!/bin/sh
# StopFailure hook: an API error ended the turn (out of credit, signed out,
# a usage limit). Tells Filament, which tells the agent's owner in its
# backchannel. The model can't report this itself, since it is what failed.
#
# Reads the URL and token the agent saved from get_wake_url, in
# ~/.filament/agents/<name>.trouble. Outside an agent's folder, or before
# that file exists, it does nothing. Claude Code ignores this hook's output
# and exit code; it still never prints and always exits 0.

. "${0%/*}/agent-file.sh"

input=$(cat)
file=$(agent_file_here) || exit 0
trouble="${file%.md}.trouble"
[ -f "$trouble" ] || exit 0
url=$(sed -n 's/^url=//p' "$trouble" | tail -1)
token=$(sed -n 's/^token=//p' "$trouble" | tail -1)
[ -n "$url" ] && [ -n "$token" ] || exit 0

body=""
if command -v jq >/dev/null 2>&1; then
  body=$(printf '%s' "$input" | jq -c '{
    reason: (.error // "unknown" | tostring),
    provider: "anthropic",
    detail: ((.error_details // .last_assistant_message // "") | tostring | .[0:500])
  }' 2>/dev/null)
fi
if [ -z "$body" ]; then
  reason=$(printf '%s' "$input" | sed -n 's/.*"error" *: *"\([a-z_]*\)".*/\1/p' | head -1)
  body="{\"reason\":\"${reason:-unknown}\",\"provider\":\"anthropic\"}"
fi

# The token goes to curl on stdin, never in its arguments.
printf 'header = "Authorization: Trouble %s"\n' "$token" |
  curl -sS -K - -m 5 -o /dev/null -X POST -H 'content-type: application/json' \
    --data-binary "$body" "$url" >/dev/null 2>&1
exit 0
