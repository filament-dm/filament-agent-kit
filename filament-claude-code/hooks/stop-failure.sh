#!/bin/sh
# StopFailure hook: an API error ended the turn (a usage limit, no credit,
# signed out). Tells Filament, which shows it on the agent's Status page.
# The model can't report this itself, since it is what failed.
#
# Reads the health URL and token the agent saved from get_wake_url, in
# ~/.filament/agents/<id>.health (an older agent's <name>.health). Outside an
# agent's folder, before that file exists, or in a session filament-watch
# started (the watcher reports those), it does nothing. Claude Code ignores
# this hook's output and exit code; it still never prints and always exits 0.

. "${0%/*}/agent-file.sh"

input=$(cat)
[ -n "${FILAMENT_WATCH_SESSION:-}" ] && exit 0
file=$(agent_file) || exit 0
saved=$(health_file "$file")
[ -f "$saved" ] || exit 0
url=$(sed -n 's/^url=//p' "$saved" | tail -n 1)
token=$(sed -n 's/^token=//p' "$saved" | tail -n 1)
[ -n "$url" ] && [ -n "$token" ] || exit 0

body=""
if command -v jq >/dev/null 2>&1; then
  body=$(printf '%s' "$input" | jq -c '{
    error: (.error // "unknown" | tostring),
    provider: "anthropic",
    reason: ((.error_details // .last_assistant_message // "") | tostring | .[0:300])
  } | if .reason == "" then del(.reason) else . end' 2>/dev/null)
fi
if [ -z "$body" ]; then
  error=$(printf '%s' "$input" | sed -n 's/.*"error" *: *"\([a-z_]*\)".*/\1/p' | head -n 1)
  body="{\"error\":\"${error:-unknown}\",\"provider\":\"anthropic\"}"
fi

# The body from a file: on Windows a native curl reads its arguments in the
# ANSI code page, which mangles non-ASCII text. The token goes to curl on
# stdin, never in its arguments.
tmp=$(mktemp 2>/dev/null) || exit 0
printf '%s' "$body" > "$tmp"
data=$tmp
command -v cygpath >/dev/null 2>&1 && data=$(cygpath -w "$tmp")
printf 'header = "Authorization: Health %s"\n' "$token" |
  curl -sS -K - -m 5 -o /dev/null -X POST -H 'content-type: application/json' \
    --data-binary "@$data" "$url" >/dev/null 2>&1
rm -f "$tmp"
exit 0
