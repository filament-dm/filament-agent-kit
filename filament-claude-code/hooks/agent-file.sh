# Sourced by the hooks: finds the Filament agent whose folder or home this is.

agents="$HOME/.filament/agents"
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

# Where an agent file's health URL and token are saved:
# ~/.filament/agents/<id>.health for a home ~/.filament/agents/<id>/, and
# ~/.filament/agents/<name>.health beside an older <name>.md.
health_file() {
  case $1 in
    */filament-agent.md) echo "$agents/$(basename "$(dirname "$1")").health" ;;
    *) echo "${1%.md}.health" ;;
  esac
}
