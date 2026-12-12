import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "filament-claude-code/hooks/session-start.sh"

# Stands in for ~/.filament/bin/filament-watch: records its calls, and says
# what `start` and `status --json` would.
FAKE_WATCH = r'''#!/bin/sh
printf '%s\n' "$*" >> "$HOME/watch-calls"
case $1 in
  start) [ -n "$FAKE_START_FAILS" ] && { echo "filament-watch: needs jq" >&2; exit 1; }
         echo "filament-watch for x started (pid 4242); log: /log" ;;
  status) printf '{"running": true, "pid": 4242, "log": "%s/log", "desktop_app": false}\n' "$HOME" ;;
  migrate) [ -n "$FAKE_MIGRATE_SLEEP" ] && sleep "$FAKE_MIGRATE_SLEEP" ;;
esac
'''


def legacy_agent_file(home, name, server, folder, extra=""):
    agents = home / ".filament/agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{name}.md").write_text(
        "---\n"
        f"server: {server}\n"
        f"dir: {folder}\n"
        f'backchannel: "!room:example.org"\n'
        f"{extra}"
        "---\n"
        f"# {name}\n"
    )


def home_agent_file(home, agent_id, folder, extra=""):
    agent_home = home / ".filament/agents" / agent_id
    agent_home.mkdir(parents=True, exist_ok=True)
    (agent_home / "filament-agent.md").write_text(
        "---\n"
        f"id: {agent_id}\n"
        f"server: filament-{agent_id}\n"
        "engine: claude\n"
        f"dir: {folder or agent_home}\n"
        f"{extra}"
        "---\n"
        "# Sprocket\n"
    )
    return agent_home


class SessionStartHookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.folder = base / "agent folder"
        self.folder.mkdir()
        self.other = base / "elsewhere"
        self.other.mkdir()
        self.watch = self.home / ".filament/bin/filament-watch"
        self.watch.parent.mkdir(parents=True)
        self.watch.write_text(FAKE_WATCH)
        self.watch.chmod(0o755)

    def run_hook(self, cwd, **env):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], **env}
        result = subprocess.run(
            ["sh", str(HOOK)],
            cwd=cwd,
            env=env,
            input='{"hook_event_name": "SessionStart", "source": "startup"}',
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stderr, "")
        return result.stdout

    def watch_calls(self):
        path = self.home / "watch-calls"
        return path.read_text().splitlines() if path.exists() else []

    def assert_listener_rules(self, out, server):
        self.assertIn(f"`mcp__{server}__*` tools freely", out)
        self.assertIn("Never call `poll_work` or `get_wake_url`", out)
        self.assertIn("never start a waiter", out)
        self.assertNotIn("this session runs it", out)

    def test_hooks_json_runs_the_script_on_session_start(self):
        path = ROOT / "filament-claude-code/hooks/hooks.json"
        (group,) = json.loads(path.read_text())["hooks"]["SessionStart"]
        self.assertEqual(group["matcher"], "startup|resume|clear")
        (hook,) = group["hooks"]
        self.assertEqual(
            hook["command"], 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/session-start.sh"'
        )

    def test_silent_outside_an_agent_folder(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        self.assertEqual(self.run_hook(self.other), "")
        self.assertEqual(self.watch_calls(), [])

    def test_silent_without_any_agents(self):
        self.assertEqual(self.run_hook(self.folder), "")

    def test_the_agents_folder_starts_its_watcher_and_does_not_poll(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        out = self.run_hook(self.folder)
        self.assertEqual(self.watch_calls(), [f"start {self.folder}", f"status --json {self.folder}"])
        self.assertIn("Filament agent `Sprocket`", out)
        self.assertIn(f"(pid 4242, log {self.home}/log)", out)
        self.assert_listener_rules(out, "filament-k7q2m9xd")

    def test_the_agents_home_starts_its_watcher(self):
        agent_home = home_agent_file(self.home, "k7q2m9xd", None)
        out = self.run_hook(agent_home)
        self.assertEqual(self.watch_calls()[0], f"start {agent_home}")
        self.assert_listener_rules(out, "filament-k7q2m9xd")

    def test_an_older_agent_file_starts_its_watcher_too(self):
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", self.folder)
        out = self.run_hook(self.folder)
        self.assertEqual(self.watch_calls()[0], f"start {self.folder}")
        self.assertIn("Filament agent `sprocket`", out)
        self.assert_listener_rules(out, "filament-sprocket")

    def test_quoted_dir_and_symlinked_cwd_match(self):
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", f'"{self.folder}"')
        link = self.other / "link"
        link.symlink_to(self.folder)
        out = self.run_hook(link)
        self.assertIn("Filament agent `sprocket`", out)
        self.assertEqual(self.watch_calls()[0], f"start {self.folder}")

    def test_autostart_off_is_silent(self):
        for value in ("off", "false", "No"):
            home_agent_file(self.home, "k7q2m9xd", self.folder, extra=f"autostart: {value}\n")
            self.assertEqual(self.run_hook(self.folder), "", value)
        self.assertEqual(self.watch_calls(), [])

    def test_a_watcher_session_is_left_alone(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        self.assertEqual(self.run_hook(self.folder, FILAMENT_WATCH_SESSION="1"), "")
        self.assertEqual(self.watch_calls(), [])

    def test_a_refused_agent_is_not_started(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder, extra="refused: 2026-11-30T10:00:00Z\n")
        out = self.run_hook(self.folder)
        self.assertEqual(self.watch_calls(), [])
        self.assertIn("refused its sign-in on 2026-11-30T10:00:00Z", out)
        self.assertIn("If the agent still exists, they can use Reconnect", out)
        self.assertIn(f'`{self.watch} start "{self.folder}"`', out)
        self.assertIn("fresh Connect request", out)
        self.assertIn("create a separate home and start a new device sign-in", out)
        self.assert_listener_rules(out, "filament-k7q2m9xd")

    def test_a_watcher_that_does_not_start_is_reported(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        out = self.run_hook(self.folder, FAKE_START_FAILS="1")
        self.assertIn("didn't start: filament-watch: needs jq", out)
        self.assertIn("`/filament:filament-agent`", out)

    def test_a_folder_copy_is_used_when_there_is_no_canonical_one(self):
        self.watch.unlink()
        copy = self.folder / "filament-watch"
        copy.write_text(FAKE_WATCH + 'WATCH_VERSION="2026-11-30.1"\n')
        copy.chmod(0o755)
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        out = self.run_hook(self.folder)
        self.assertEqual(self.watch_calls()[0], f"start {self.folder}")
        self.assertIn("pid 4242", out)

    def wait_for_call(self, call, seconds=10):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if call in self.watch_calls():
                return True
            time.sleep(0.1)
        return False

    def test_older_agents_anywhere_move_into_homes_once_the_hook_is_done(self):
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", self.other)
        began = time.time()
        self.assertEqual(self.run_hook(self.folder, FAKE_MIGRATE_SLEEP="5"), "")
        # In the background: the session doesn't wait for it.
        self.assertLess(time.time() - began, 4)
        self.assertTrue(self.wait_for_call("migrate"), self.watch_calls())

    def test_the_sweep_follows_the_hooks_own_start(self):
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", self.folder)
        self.run_hook(self.folder)
        self.assertTrue(self.wait_for_call("migrate"), self.watch_calls())
        self.assertEqual(self.watch_calls()[:2], [f"start {self.folder}", f"status --json {self.folder}"])

    def test_no_sweep_without_older_agents_or_in_a_watcher_session(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        self.run_hook(self.folder)
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", self.other)
        self.run_hook(self.folder, FILAMENT_WATCH_SESSION="1")
        time.sleep(1)
        self.assertNotIn("migrate", self.watch_calls())

    def test_first_run_uses_the_name_file(self):
        (self.folder / ".filament-agent-name").write_text("Irena's agent\n")
        out = self.run_hook(self.folder)
        self.assertIn("sent `/filament:filament-agent`.", out)
        self.assertIn("has not had its first session", out)


@unittest.skipUnless(shutil.which("jq") and shutil.which("curl"), "needs jq and curl")
class HookAndWatcherTests(unittest.TestCase):
    """The hook with the real watcher, on an older agent."""

    def test_the_hook_moves_an_older_agent_into_a_home_and_starts_it(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        home = base / "home"
        folder = base / "agent folder"
        folder.mkdir(parents=True)
        watch = home / ".filament/bin/filament-watch"
        watch.parent.mkdir(parents=True)
        shutil.copy(ROOT / "filament-watch/filament-watch", watch)
        legacy_agent_file(home, "sprocket", "filament-sprocket", folder)
        agents = home / ".filament/agents"
        (agents / "sprocket.md").write_text((agents / "sprocket.md").read_text() + "\nA test agent.\n")
        claude = base / "claude"
        claude.write_text("#!/bin/sh\nsleep 30\n")
        claude.chmod(0o755)
        env = {"HOME": str(home), "PATH": os.environ["PATH"], "FILAMENT_WATCH_CLAUDE": str(claude)}
        # Stopped without a session that would release its lease.
        stop_env = {**env, "FILAMENT_WATCH_CLAUDE": "/usr/bin/false"}
        self.addCleanup(lambda: subprocess.run([str(watch), "stop", str(folder)], env=stop_env,
                                               capture_output=True, timeout=120))
        out = subprocess.run(["sh", str(HOOK)], cwd=folder, env=env, capture_output=True,
                             text=True, check=True, timeout=60).stdout
        (agent_home,) = [p.parent for p in agents.glob("*/filament-agent.md")]
        self.assertRegex(agent_home.name, r"^[a-z0-9]{8}$")
        self.assertFalse((agents / "sprocket.md").exists())
        self.assertIn("Its watcher, filament-watch (pid ", out)
        self.assertIn(str(agent_home / ".filament-watch/log"), out)
        self.assertIn("Never call `poll_work`", out)


if __name__ == "__main__":
    unittest.main()


CODEX_HOOK = ROOT / "filament-codex/hooks/session-start.sh"


class CodexSessionStartHookTests(SessionStartHookTests.__base__):
    """Codex runs the same hook, handing it the chat's folder as JSON on stdin
    (from wherever) and taking the context back as JSON."""

    setUp = SessionStartHookTests.setUp
    watch_calls = SessionStartHookTests.watch_calls

    def run_codex_hook(self, cwd):
        result = subprocess.run(
            ["sh", str(CODEX_HOOK)],
            cwd=self.other,
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd)}),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_the_plugin_declares_the_hook(self):
        plugin = json.loads((ROOT / "filament-codex/.codex-plugin/plugin.json").read_text())
        hooks = json.loads((ROOT / "filament-codex" / plugin["hooks"]).read_text())
        (group,) = hooks["hooks"]["SessionStart"]
        (hook,) = group["hooks"]
        self.assertEqual(hook["command"], 'sh "${PLUGIN_ROOT}/hooks/session-start.sh"')

    def test_the_agents_folder_starts_its_watcher_and_answers_in_json(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        out = json.loads(self.run_codex_hook(self.folder))
        self.assertEqual(self.watch_calls(), [f"start {self.folder}", f"status --json {self.folder}"])
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("Filament agent `Sprocket`", context)
        self.assertIn("`filament-k7q2m9xd` server's tools freely", context)
        self.assertIn("Never call `poll_work` or `get_wake_url`", context)

    def test_silent_outside_an_agent_folder(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder)
        self.assertEqual(self.run_codex_hook(self.other), "")
        self.assertEqual(self.watch_calls(), [])

    def test_refused_agent_allows_a_fresh_connect_in_the_same_folder(self):
        home_agent_file(self.home, "k7q2m9xd", self.folder, extra="refused: 2026-11-30T10:00:00Z\n")
        out = json.loads(self.run_codex_hook(self.folder))
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(self.watch_calls(), [])
        self.assertIn("If the agent still exists, they can use Reconnect", context)
        self.assertIn("fresh Connect request", context)
        self.assertIn("create a separate home and start a new device sign-in", context)

    def test_older_agents_move_into_homes_after_a_codex_chat_opens_too(self):
        legacy_agent_file(self.home, "sprocket", "filament-sprocket", self.other)
        began = time.time()
        self.assertEqual(self.run_codex_hook(self.folder), "")
        self.assertLess(time.time() - began, 4)
        self.assertTrue(SessionStartHookTests.wait_for_call(self, "migrate"), self.watch_calls())
