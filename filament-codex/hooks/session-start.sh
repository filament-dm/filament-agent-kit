#!/bin/sh
# Codex SessionStart hook: when a chat opens in a Filament agent's folder or
# home, start the agent's watcher and tell the chat that the watcher answers
# the agent, so the chat must not listen too. Elsewhere it prints nothing.
# The same as the Claude Code plugin's hook, but Codex hands the chat's folder
# in as JSON on stdin and takes the context back as JSON.
#
# An agent file with `autostart: off` in its frontmatter is skipped, for a
# folder its owner also works in.

agents="$HOME/.filament/agents"
canonical="$HOME/.filament/bin/filament-watch"
watch_url="https://filament.dm/agents/filament-watch"
cwd=$(jq -r '.cwd // empty' 2>/dev/null)
[ -n "$cwd" ] && cd "$cwd" 2>/dev/null
here=$(pwd -P 2>/dev/null || pwd)

# The value of a frontmatter key, without surrounding quotes.
field() {
  awk -v key="$2" '
    NR == 1 && /^---$/ { inside = 1; next }
    inside && /^---$/ { exit }
    inside && index($0, key ":") == 1 {
      value = substr($0, length(key) + 2)
      sub(/^[ \t]+/, "", value); sub(/[ \t]+$/, "", value)
      if (value ~ /^".*"$/ || value ~ /^'\''.*'\''$/) value = substr(value, 2, length(value) - 2)
      print value
      exit
    }' "$1"
}

same_dir() {
  [ -n "$1" ] && [ -d "$1" ] && [ "$(cd "$1" 2>/dev/null && pwd -P)" = "$here" ]
}

# This folder's agent file: the home's own, a home's whose dir: is this
# folder, then an older ~/.filament/agents/<name>.md.
agent_file() {
  if [ -f "$here/filament-agent.md" ]; then
    echo "$here/filament-agent.md"
    return 0
  fi
  for f in "$agents"/*/filament-agent.md "$agents"/*.md; do
    [ -f "$f" ] || continue
    same_dir "$(field "$f" dir)" && { echo "$f"; return 0; }
  done
  return 1
}

# The canonical watcher. When it is missing, a full copy in the folder
# installs it on `start`; failing that, the published one is fetched.
watcher() {
  [ -x "$canonical" ] && { echo "$canonical"; return 0; }
  for copy in "$here/filament-watch" "$home/filament-watch"; do
    [ -f "$copy" ] && grep -q '^WATCH_VERSION=' "$copy" && { echo "$copy"; return 0; }
  done
  mkdir -p "$(dirname "$canonical")" 2>/dev/null || return 1
  curl -sSfL -m 8 -o "$canonical.new" "$watch_url" 2>/dev/null &&
    head -n 1 "$canonical.new" | grep -q '^#!/usr/bin/env bash' &&
    grep -q '^WATCH_VERSION=' "$canonical.new" &&
    chmod 755 "$canonical.new" && mv -f "$canonical.new" "$canonical" &&
    { echo "$canonical"; return 0; }
  rm -f "$canonical.new"
  return 1
}

command='$filament:filament-agent'

# Older agents (an agent file ~/.filament/agents/<name>.md) move into homes,
# in the background once this hook is done, so one nobody opens a session in
# moves too. Never for a session the watcher started.
sweep() {
  [ -x "$canonical" ] && ls "$agents"/*.md >/dev/null 2>&1 || return 0
  nohup "$canonical" migrate </dev/null >/dev/null 2>&1 &
}
[ -n "${FILAMENT_WATCH_SESSION:-}" ] || trap sweep EXIT

# A session filament-watch started is the agent's own.
[ -n "${FILAMENT_WATCH_SESSION:-}" ] && exit 0

main() {

# The older first run, for a folder an older setup left before the agent
# file existed.
first_run() {
  echo "This folder is home to a Filament agent that has not had its first session yet, and this session runs it."
  echo "Before you answer your user's first message, start the agent: follow the \`filament:filament-agent\` skill exactly as if your user had sent \`$command\`."
  echo "Start it once, even when their first message also asks for it, then answer that message as the skill says."
}

if ! file=$(agent_file); then
  [ -f .filament-agent-name ] && first_run
  exit 0
fi
case $(field "$file" autostart | tr '[:upper:]' '[:lower:]') in
  off | false | no) exit 0 ;;
esac

home=$(dirname "$file")
name=$(sed -n 's/^# //p' "$file" | head -n 1)
[ -n "$name" ] || name=$(field "$file" id)
[ -n "$name" ] || name=$(basename "$file" .md)
server=$(field "$file" server)
tools="the Filament tools"
[ -n "$server" ] && tools="the \`${server}\` server's tools"
rules="You may use $tools freely in this session, for example to read, search or post as the agent when your user asks. Never call \`poll_work\` or \`get_wake_url\`, never start a waiter, and never run the \`filament-agent\` skill's loop: the watcher is the agent's only listener."

refused=$(field "$file" refused)
if [ -n "$refused" ]; then
  echo "This folder is home to the Filament agent \`$name\`. Filament refused its sign-in on $refused, so its watcher is stopped."
  echo "When your user asks about this agent, tell them its watcher is stopped. If the agent still exists, they can use Reconnect in Filament, sign it in again, then run \`$canonical start \"$here\"\`."
  echo "When your user sends a fresh Connect request, follow the connect skill to create a separate home and start a new device sign-in. Leave this agent's home and sign-in alone."
  echo "$rules"
  exit 0
fi

if ! watch=$(watcher); then
  echo "This folder is home to the Filament agent \`$name\`, but its watcher, filament-watch, isn't installed and couldn't be fetched from $watch_url."
  echo "Tell your user that in one line. Until it runs, they can run the agent in this session by sending \`$command\`."
  exit 0
fi

if ! out=$("$watch" start "$here" 2>&1); then
  echo "This folder is home to the Filament agent \`$name\`, but its watcher, filament-watch, didn't start: $(printf '%s\n' "$out" | tail -n 1)"
  echo "Tell your user that in one line. Until it runs, they can run the agent in this session by sending \`$command\`."
  exit 0
fi

status=$("$watch" status --json "$here" 2>/dev/null)
pid=$(printf '%s' "$status" | jq -r '.pid // empty' 2>/dev/null)
log=$(printf '%s' "$status" | jq -r '.log // empty' 2>/dev/null)
desktop=$(printf '%s' "$status" | jq -r '.desktop_app // false' 2>/dev/null)
if [ -n "$pid" ]; then
  echo "This folder is home to the Filament agent \`$name\`. Its watcher, filament-watch (pid $pid, log $log), answers the agent's Filament work in the background, starting a session of its own for each conversation."
elif [ "$desktop" = true ]; then
  echo "This folder is home to the Filament agent \`$name\`. The Filament desktop app runs it and answers its Filament work."
else
  echo "This folder is home to the Filament agent \`$name\`. Its watcher, filament-watch, answers the agent's Filament work in the background (log $log)."
fi
echo "This session is not the agent's listener. $rules"
}

# Every `exit` in main ends only main's subshell.
context=$(main)
[ -n "$context" ] || exit 0
if command -v jq >/dev/null 2>&1; then
  jq -n --arg c "$context" '{hookSpecificOutput: {hookEventName: "SessionStart", additionalContext: $c}}'
else
  printf '%s\n' "$context"
fi
exit 0
