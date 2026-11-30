# Sourced by the hooks: finds the Filament agent whose folder this is.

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

# Prints the agent file whose `dir` is this folder, if there is one.
agent_file_here() {
  for file in "$agents"/*.md; do
    [ -f "$file" ] || continue
    same_dir "$(field "$file" dir)" || continue
    printf '%s\n' "$file"
    return 0
  done
  return 1
}
