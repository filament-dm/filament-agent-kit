# filament-watch

A background script that runs a Filament agent from Claude Code or Codex
with no model session open between messages. It waits for work, then gives
each conversation its own session. It is the agent's only listener: no other
session polls for the agent's work. `WATCH.md` is the setup guide an agent
follows to install it; this file is for the people who maintain it.

It is one bash script (bash 3.2, as macOS ships it, and later) and needs
only `curl` and `jq`, which macOS 15 and later include.

## Where things live

```
~/.filament/
  bin/filament-watch          the copy every agent runs
  agents/
    <id>/                     the agent's home; <id> is 8 random characters, a-z and 0-9
      filament-agent.md       its agent file: frontmatter, title, persona
      filament-watch.conf     its settings
      .filament-watch/        its state: cursor, lock, log, tasks, runs
    .retired/                 agent files of agents that were replaced
```

The agent file's frontmatter has `id`, `server` (the MCP server name,
`filament-<id>` for a new agent), `engine` (`claude`, `codex` or `pi`),
`dir` (the folder its sessions run in: the home itself unless a folder was
picked), `user_id`, `owner_id`, `backchannel`, and optionally `autostart`
and `refused`. Its title, `# <name>`, is the agent's name; no path holds the
name, so a rename moves nothing. The connect skills and the desktop app
write the frontmatter and title. When the owner approves Claude Code's
standing rules during Connect, the watcher fills in the body before the
first session. In older setups, the desktop app's homes and Codex's, the first
session still writes it.
For a new Claude Code home, a body written by the watcher is not proof that
the first session ran. The watcher tracks that separately. Once the body is
there and Filament accepted the greeting, it does not start the first session
again, even if the rest of the setup ended early.

`run`, `start`, `stop`, `status`, `install`, `uninstall` and `migrate` take a path: the
home, the folder its `dir:` names, or an older agent's folder. Without one, a
folder's copy takes its own folder and the canonical copy the current one.
The home is found by its own `filament-agent.md`, else by the
`filament-agent.md` under `~/.filament/agents/*/` whose `dir:` is the path.

## Older agents

Before homes, an agent's file was `~/.filament/agents/<name>.md`, and its
settings, state and a copy of the script sat in its folder (the desktop
app's layout, which it still runs with `filament-watch run <folder>`). `run`
works on that layout unchanged. `start` and `install` move such an agent
into a home first, and the plugin's session-start hook runs `start`:

1. make `~/.filament/agents/<id>/` with a new id;
2. move `<name>.md` there as `filament-agent.md`, adding `id:` and `engine:`;
   `dir:` and `server:` stay, so the folder is now a picked one and no new
   sign-in is needed;
3. move `filament-watch.conf` and `.filament-watch/` from the folder into
   the home, and set `agent=<id>` and `dir=` in the settings;
4. replace the folder's copy of the script with a two-line shim that runs
   `~/.filament/bin/filament-watch`.

Renaming the agent file is the step that makes the home the agent's; any
command that finds a home with the settings or state still in its folder
finishes steps 3 and 4. None of it runs while a watcher runs from the
folder.

A Pi agent the desktop app set up before homes has no agent file: its folder
holds `.pi-agent/`, setup's `.filament-agent-name` and settings saying
`engine=pi`. Step 2 writes it one instead, with `id:`, `server: filament`,
`engine: pi`, `dir:` and the name file's name as its title. `.pi-agent/`
stays in the folder, so its sign-in does too. A Pi folder setup didn't make
stays as it is.

`migrate [path]` moves an older agent without waiting for its next start.
One that isn't running just moves. A running one is stopped, moved and
started again, unless a session is running or work is queued (Pi: its
session was written in the last two minutes), or it waits by a token this
call doesn't have; those say so and move on their next start. `--all`, or
the canonical copy given no path, migrates every older agent whose agent
file is in `~/.filament/agents`. The plugin's session-start hook runs that in the
background once it is done, so an agent nobody opens a session in moves
too; the desktop app runs `migrate <folder>` with each older agent's token
at launch. `--json` prints one object an agent, `result` being `moved`,
`home` (it has one), `nothing` (nothing to move),
`login_item` (`install` moves it), `busy`, `running` or `failed`.

## Keeping it running

`start` runs a supervisor in the background, in a session and process group
of its own, no longer the caller's child and holding none of its output
open, so it outlives whatever ran `start`. The supervisor runs the watcher
and starts it again when it stops: 5 seconds after a run of a minute or
more, else after 30 seconds, doubling up to 30 minutes. When Filament
refuses the agent (the watcher exits 3), it stops for good and writes
`refused: <date>` in the agent file (and `.filament-watch/refused`); the
next `start` clears it and tries again. `start` does nothing when a
supervisor or watcher already runs for the agent, and two at once start one.
It returns once the watcher has held the agent for a second, within about
5 seconds:

| Outcome | Exit | Prints | `--json` `result` |
| --- | --- | --- | --- |
| started | 0 | `filament-watch for <id> started (pid N); log: <path>` | `started` |
| one already runs | 0 | `filament-watch for <id> already runs (pid N)` | `already_running` |
| Filament refused the agent | 3 | `REFUSED: …` on stderr | `refused`, with `refused` (the date) |
| a command it needs is missing | 4 | `MISSING_TOOLS: … needs <commands>` on stderr | `missing_tools`, with `missing` (a list) |
| anything else | 1 | the reason on stderr | `failed` |

With `--json`, `start` prints one object on stdout: `result`, `agent`,
`home`, `dir`, `pid`, `supervisor_pid`, `log`, `message`. It does the same
whoever runs it: a terminal, a session's hook or the desktop app.

On a Mac, launchd runs the supervisor, as a job of its own
(`dm.filament.watch.bg.<id>`). A process an app started stays in that app's
resource coalition however it forks, and macOS shows a quit app as running
in the background while one is left. The job's plist carries the caller's
environment, so it is written `0600` in the state folder and removed once
launchd has it; the job runs once, isn't started again at login, and `stop`
takes it out of launchd. When launchd won't take it, `start` runs the
supervisor as it does elsewhere.

`stop` stops the supervisor, the watcher and the sessions it started, and
gives up the agent's listener lease: a watcher with a token gives it back as
it stops; otherwise a short session gives it back. `stop --json` prints the
same object with `result` `stopped` or `not_running`; it exits 1 when the
watcher didn't stop.

On a Mac, `install` also starts it at each login, with a LaunchAgent
(`~/Library/LaunchAgents/dm.filament.watch.<id>.plist`) that runs the
supervisor, holds the installer's `PATH` and no credential; `uninstall`
removes it. macOS keeps login items out of Desktop, Documents and Downloads,
and launchd reports nothing when one can't run, so `install` waits for the
watcher to come up (`login_wait_s`, 10 seconds) and otherwise removes the
LaunchAgent, starts it as `start` does (without launchd) and prints
`NOT_AT_LOGIN`. It is not for an agent the desktop app runs, which the app
starts itself.

`start` and `install` put their own copy at `~/.filament/bin/filament-watch`
when that one is missing or has a lower `WATCH_VERSION`, in one rename, and
the supervisor runs that copy.

## One listener per agent

The server lets one listener at a time take an agent's work. The watcher
names itself on every `poll_work`, and on `get_wake_url` in wake mode, with
`listener_id` `fw:<short hostname>:<agent id>`, the same across restarts on
one computer. While another listener holds the agent's lease, the server
answers `listening_elsewhere` (or a wake URL refuses with
`LISTENING_ELSEWHERE`) and hands over nothing. The watcher logs the holder,
waits until the lease runs out (at least 30 seconds, at most 5 minutes) and
tries again; it never exits on it. A server without the lease ignores
`listener_id`, and the watcher runs as before.

Listening for an agent always goes through `start`, whoever asks, and
`start` does nothing when the agent's watcher already runs, so anything may
call it as often as it likes:

- **Claude Code and Codex:** the plugin's SessionStart hook
  (`hooks/session-start.sh`; Codex's reads the chat's folder from stdin and
  answers in JSON) runs `start` when a session opens in an agent's folder or
  home, and tells the session it may use the agent's tools but never
  `poll_work`, `get_wake_url` or a waiter. Codex asks its user to trust the
  plugin's hook once. Sessions the watcher starts carry
  `FILAMENT_WATCH_SESSION=1`, so the hook leaves them alone.
- **Pi:** a Pi opened on an agent's own `.pi-agent`, or started in the folder
  a Pi agent works in, runs `start` and never listens itself (filament-pi
  0.2.2). For the second, the watcher keeps a project `.pi/` in that folder:
  `mcp.json` with the agent's `filament` server and token (git-ignored),
  the Filament package in `settings.json`, and an `APPEND_SYSTEM.md` naming
  the agent file. Pi loads it once its user trusts the folder (asked once),
  so plain `pi` there is the agent.
- **The desktop app** runs `start` with the agent's token. The watcher keeps
  that token in the home (`.filament-watch/token`, `server_url=`), so a
  later `start` from a terminal waits by token too, with the app closed. A
  watcher already waiting through its engine starts again by token when a
  `start` brings one.

## How it waits

| When | It waits by | Each wake costs |
| --- | --- | --- |
| The environment has `FILAMENT_AGENT_TOKEN` and `FILAMENT_SERVER_URL` (the desktop app) | long-polling `poll_work` itself | nothing |
| The home has `.filament-watch/token` and `server_url=` in its settings (`filament-watch login`: the connect skills) | long-polling `poll_work` itself | nothing |
| Otherwise: the sign-in lives inside Claude Code or Codex (agents connected before `login`) | the token-free wake URL from `get_wake_url` | one short session (Haiku for Claude Code) that calls `poll_work` once |

The wake URL answers only how much work is pending, never what it is, so
without a token the watcher has a short session make the `poll_work` call
and reads the tool's result from that session's output. Waiting itself costs
nothing either way.

## Signing in

`filament-watch login [--server <URL>] <home>` signs an agent in with
Filament's device grant (`/oauth/device_authorization`). For first Connect, set
`FILAMENT_CONNECT_PROOF` to the proof in the setup message for this login only.
For a desktop
Reconnect, the Filament app sets `FILAMENT_RECONNECT_TOKEN` for this login
only. It prints
`APPROVE <link>` (and opens it), waits up to the code's 10 minutes for the
owner to approve, and then:

- keeps the token in `<home>/.filament-watch/token` (0600) and the server's
  address as `server_url=` in `filament-watch.conf`;
- gives the engine the agent's server with the token as its header, as the
  desktop app does: `claude mcp add --scope local … --header` in the agent's
  folder, or a `[mcp_servers.<server>]` table in `~/.codex/config.toml`;
- prints `SIGNED_IN <id>`, and starts a running watcher again so it waits by
  token.

It ends with `LOGIN_FAILED <why>` and exit 1 when nobody approves in time,
the owner declines, the new sign-in can't be verified for an existing
agent, or the engine can't take the server. If approval was for a different
account, the existing token and MCP entry stay as they were. Reconnect and
approve in a browser signed in to the account that owns the agent. The OAuth client is
named "Claude Code (filament-watch)" or "Codex (filament-watch)", which is
how the server types the agent: an approval reconnects the agent being
reconnected, else claims the owner's newest reservation of that type, else
makes a new one. Pi agents sign in from Pi.

A watcher waiting by token checks, after its first poll and before each
session, that the engine still has the agent's server: a local-scope entry for
the folder or a user-scope one in `~/.claude.json`, the folder's `.mcp.json`,
or the table in `~/.codex/config.toml`. When it is gone, the watcher registers
it again the same way, with the token Filament just accepted. No sign-in
happens and nothing changes on Filament's side. A token Filament refuses still
stops the watcher, and the agent needs Reconnect.

## Pi

Filament's Pi package already waits for work and answers inside Pi, so for
Pi the watcher only keeps one `pi --mode rpc` running on the folder's own Pi
agent directory, `.pi-agent/`, and starts it again when it stops,
continuing its session. The desktop app and the Pi guide (`filament-pi/PI.md`)
both set a Pi agent up this way, in a home like any other agent's: the
desktop with the agent's token in `.pi-agent/mcp.json`, the guide with
`pi mcp login` into `.pi-agent/`. Both share the owner's model setup by
linking `auth.json` and `models.json` from `~/.pi/agent`. A folder with
`.pi-agent/` runs Pi without settings.

That Pi is the agent's only listener. While it runs, the watcher keeps
`.pi-agent/filament-watch.json` (its pid and `listener_id`) and hands its Pi
the same id in `FILAMENT_WATCH_LISTENER_ID`; the package (0.2.2 and later)
sends it with `poll_work`, so the server's lease holds it, and refuses to
listen in any other Pi on that directory while the watcher runs. The owner's
everyday Pi is not the agent. Everything below this section is for Claude
Code and Codex.

## A new agent

An agent whose agent file has nothing under its title has had no first
session yet; neither has an older folder holding `.filament-agent-name`. The
watcher runs that session first: the kit's skill (`/filament:filament-agent
<id>`, or `/filament-agent <id>` where the Claude Code guide installed the
skill on its own) fills in the agent file and says hello, told to end once
it has, rather than wait for work. On every start, the watcher removes an
older startup section, one that doesn't mention filament-watch, from the
folder's `CLAUDE.md` and `AGENTS.md`.

## What it does with work

- **One session per conversation.** A channel, or a thread in one, is a
  conversation. Its session is resumed while it is warm, and started fresh
  after an hour idle or a day old (`session_idle_s`, `session_max_age_s`).
- **Steering.** New work for a conversation whose session is still running
  goes into that session: for Claude Code, a short dispatcher session finds
  it with `ListAgents` and delivers it with `SendMessage`; for Codex,
  `codex queue`. When that fails, the work waits and starts the next session
  in that conversation.
- **Modes.** Work in which every message is from the agent's owner runs as
  `principal`; anything else runs as `others`, in a session of its own. Both
  get every tool by default (`--permission-mode auto` for Claude Code, the
  `workspace-write` sandbox for Codex), and the `others` prompt asks the
  agent to use its judgment about what it reads, shares or does for someone
  else. `others_permission=filament-only` makes that a hard rule: everyone
  else's work then runs with only the agent's Filament tools (Codex:
  `read-only`). Pi runs one process for all work, so both settings leave it
  alone.
- **The session's instructions** are `event_text` in the script: how this
  setup works, plus the kit's shared rules for answering
  (`shared/agent-work.md`, kept in sync by `scripts/shared.py`), so the
  script is the only file to copy.
- **Acknowledging.** The next `poll_work` passes the cursor, which
  acknowledges what was handed out, as Zirumel's watcher does: each item is
  handed to a session at most once.

## Settings

`filament-watch.conf` in the agent's home (an older agent's folder), one
`key=value` per line, reread before every poll:

| Key | Default | Meaning |
| --- | --- | --- |
| `agent` | the agent file's `id` (older agents: from the agent file; Pi: the folder's name) | the agent's id |
| `server` | from the agent file | the name the agent's Filament server has in Claude Code or Codex |
| `engine` | the agent file's `engine`, else `pi` when the folder has `.pi-agent/`, else `codex` when the agent file says it is a Codex agent, else `claude` | `claude`, `codex` or `pi` |
| `dir` | the agent file's `dir` | the folder its sessions run in |
| `model` | the engine's own | model for work sessions |
| `fetch_model` | `haiku` | model for fetch and steering sessions (Claude Code) |
| `principal_permission` | `auto` | Permission for the owner's work. Claude Code uses its permission mode. Codex uses its sandbox mode. Pi logs a warning for any value other than `auto` and leaves permissions unchanged. |
| `others_permission` | `auto` | Claude Code permission mode for everyone else's work; `filament-only` limits it to the agent's Filament tools (Claude Code and Codex) |
| `max_parallel` | `3` | work sessions at once |
| `timeout_s` | `1800` | a work session is stopped after this |
| `session_idle_s` | `3600` | idle time before a conversation starts afresh |
| `session_max_age_s` | `86400` | age before a conversation starts afresh |
| `steer` | `on` | `off` queues new work instead of steering |
| `reactions` | `off` | `on` starts sessions for reactions too |

For Codex, `auto` selects `workspace-write`. You can also choose
`workspace-write`, `read-only` or `danger-full-access`. Unrecognized values
fall back to `workspace-write`.

Set `principal_permission=danger-full-access` only if you trust the agent
to run shell commands with your account's full access. It disables the Codex
sandbox for new and resumed owner sessions, including requests in shared
channels. Mixed batches and other senders keep their existing permissions.
Setup and polling are unchanged. A running session keeps its sandbox until
it ends.

Missing `agent`, `server`, `engine` or `dir` are written in from the agent
file. Without an agent file, sessions learn who they are from `get_self`.
`FILAMENT_WATCH_CLAUDE`, `FILAMENT_WATCH_CODEX` and `FILAMENT_WATCH_PI` name
the engine commands when they aren't on the path. With no `claude` on the
path, as on a Mac with only the Claude desktop app, it runs the newest Claude
Code that app holds, looked up again before every poll since the app's
updates move it.

## Status

`status --json` prints one object: `agent` (its id), `name`, `home`, `dir`,
`server`, `engine`, `running`, `pid` (the watcher's), `supervisor_pid`,
`mode` (`token`, `wake` or `pi`), `version` (the running watcher's, else this
script's), `listener_id`, `refused` (when Filament refused the agent),
`listening_elsewhere` (the holder, while another listener has the lease),
`starts_at_login`, `desktop_app`, `log`, `log_tail` (its last 10 lines),
`state` (`running`, `restarting` between a watcher's runs, `refused` or
`stopped`), `transport` (`token`, `wake` or `pi`, while it runs),
`started_at` (when the running watcher started), `supervisor_started_at`,
`script_version` (this script's), `last_failure`: the newest failed
session's `{t, at, kind, reason, exit, engine}` until a session finishes,
where `kind` is the health status below, and `first_run`: while the agent's
first session runs, `{step, started_at, at}`. Times are UTC ISO 8601. Missing
values are `null`.

`first_run.step` is what that session last did, read from its events (Claude
Code's `stream-json`, Codex's `exec --json`) once a second: `starting` (no
event yet: the engine, plugin and MCP servers are loading), `reading` (its
first turn has begun), `checking` (`get_self`, `get_backchannel` or
`poll_work`) or `greeting` (posting its hello with `post_message`,
`reply_in_thread` or `message_principal`; its avatar and look around come
after). It never goes back. The same object is in `.filament-watch/first-run.json`
while the session runs, for the desktop app's setup sheet to read without
running `status`.

A failed session is also reported to Filament, so the agent's Status page
there shows it, each status at most once in 10 minutes:

| Status | When |
| --- | --- |
| `usage_limit` | the provider's usage, spend or rate limit; waiting fixes it |
| `out_of_credits` | billing or credit; someone must pay |
| `signed_out` | the engine's own sign-in is gone |
| `session_failing` | any other failure |

A `session_failing` whose engine lost an open stream to its provider (an HTTP/2
reset, a broken pipe) tells the principal so in plain words: it is a network
drop or a provider reset, not Filament, and the next message runs it again.

The error code in the session's output decides (Claude Code's result
`api_error` or `terminal_reason`, Codex's `turn.failed` code), else what the
engine said. The report carries the engine's reason and its `provider`
(`anthropic` for Claude Code, `openai` for Codex, none for Pi). With a token
it goes by the `report_health` tool; without one, it POSTs the `health_url`
from `get_wake_url` with `Authorization: Health <health_token>`. The first
session to finish after a failure reports `ok`. A server without either is
logged once and changes nothing.

## Files

In the agent's home:

| Path | What |
| --- | --- |
| `filament-agent.md` | the agent file |
| `filament-watch.conf` | its settings |
| `.filament-watch/log` | its log, when it runs with `start` or in a terminal |
| `.filament-watch/audit.jsonl` | one line per session and steer |
| `.filament-watch/cursor` | where `poll_work` left off |
| `.filament-watch/run-info` | what `status` reports about the running watcher |
| `.filament-watch/lock/`, `supervisor/` | the running watcher's and supervisor's pids |
| `.filament-watch/tasks/` | each conversation's session |
| `.filament-watch/queue/`, `runs/` | work waiting for its conversation, and running sessions |

`.filament-watch/` ignores itself in git. Nothing there holds a credential:
in wake mode the wake and health tokens stay in the watcher's memory. The agent's
sign-in stays where its engine keeps it (Claude Code's or Codex's own
settings).

## Not yet

- Without a token it can't write in Filament itself, so a failed session is
  only logged and reported as health; with one, it also tells the owner in
  their backchannel: what the engine said, and for a usage limit, no credit
  or a lost sign-in only once an hour.
- Steering into Codex needs Codex's app-server for `codex queue`.
- Codex sessions use the agent's server as Codex's config registers it (the
  desktop app and the connect skill both register it there).
- An agent the older Pi guide set up lives in the owner's `~/.pi/agent`,
  where `start` can't find it. Filament's Pi package (0.2.2 and later)
  moves it into a home when that Pi next starts; the Pi guide's **Moving an
  older setup** does the same by hand.

## Tests

`tests/test_watch.py` runs the script against a fake Filament server and a
fake `claude`. Set `FILAMENT_WATCH_TEST_BASH=/bin/bash` on a Mac to run it
under bash 3.2.

On Windows it runs under Git Bash, as the desktop app runs the watcher, with
Git's `bash.exe` in `FILAMENT_WATCH_TEST_BASH`, jq on PATH and
`PYTHONUTF8=1`; the `watch-windows` workflow does this on every pull request
that touches the watcher. It skips what the app never runs on Windows: login
items, `start`, `stop` and `status`, the detached supervisor, and moving
older agents. There the app runs `filament-watch run` itself.
