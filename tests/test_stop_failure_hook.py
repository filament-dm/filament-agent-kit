import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "filament-claude-code/hooks/stop-failure.sh"

INPUT = {
    "hook_event_name": "StopFailure",
    "error": "billing_error",
    "error_details": "Credit balance is too low · Add funds",
    "last_assistant_message": "API Error",
}


class Recorder(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        self.server.calls.append(
            {
                "path": self.path,
                "auth": self.headers.get("authorization"),
                "body": json.loads(self.rfile.read(length).decode("utf-8")),
            }
        )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok": true, "health": {"status": "out_of_credits"}}')

    def log_message(self, *args):
        pass


class StopFailureHookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.base = base
        self.home = base / "home"
        self.agents = self.home / ".filament/agents"
        self.agents.mkdir(parents=True)
        self.folder = base / "agent folder"
        self.folder.mkdir()
        self.other = base / "elsewhere"
        self.other.mkdir()
        self.agent_home = self.agents / "abcd1234"
        self.agent_home.mkdir()
        (self.agent_home / "filament-agent.md").write_text(
            f"---\nid: abcd1234\nserver: filament-abcd1234\ndir: {self.folder}\n---\n# Sprocket\n"
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        self.server.calls = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp/agents/health"

    def save_health(self, name="abcd1234", url=None):
        (self.agents / f"{name}.health").write_text(
            f"url={url or self.url}\ntoken=tok.en\n"
        )

    def run_hook(self, cwd, payload=INPUT, path=None, **env):
        env = {"HOME": str(self.home), "PATH": path or os.environ["PATH"], **env}
        result = subprocess.run(
            ["sh", str(HOOK)],
            cwd=cwd,
            env=env,
            input=json.dumps(payload).encode(),
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"")

    def test_hooks_json_runs_the_script_on_provider_errors(self):
        path = ROOT / "filament-claude-code/hooks/hooks.json"
        (group,) = json.loads(path.read_text())["hooks"]["StopFailure"]
        reasons = group["matcher"].split("|")
        self.assertIn("billing_error", reasons)
        self.assertIn("rate_limit", reasons)
        self.assertIn("authentication_failed", reasons)
        self.assertNotIn("max_output_tokens", reasons)
        (hook,) = group["hooks"]
        self.assertEqual(
            hook["command"], 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/stop-failure.sh"'
        )

    def test_reports_the_error_with_the_saved_token(self):
        self.save_health()
        self.run_hook(self.folder)
        (call,) = self.server.calls
        self.assertEqual(call["path"], "/mcp/agents/health")
        self.assertEqual(call["auth"], "Health tok.en")
        self.assertEqual(
            call["body"],
            {
                "error": "billing_error",
                "provider": "anthropic",
                "reason": "Credit balance is too low · Add funds",
            },
        )

    def test_reports_from_the_agents_home_too(self):
        self.save_health()
        self.run_hook(self.agent_home)
        (call,) = self.server.calls
        self.assertEqual(call["body"]["error"], "billing_error")

    def test_an_older_agent_reads_its_name_health_file(self):
        shutil.rmtree(self.agent_home)
        (self.agents / "sprocket.md").write_text(
            f"---\nserver: filament-sprocket\ndir: {self.folder}\n---\n# sprocket\n"
        )
        self.save_health("sprocket")
        self.run_hook(self.folder, payload={"error": "rate_limit"})
        (call,) = self.server.calls
        self.assertEqual(call["body"], {"error": "rate_limit", "provider": "anthropic"})

    def test_the_reason_is_cut_to_300_characters(self):
        self.save_health()
        self.run_hook(self.folder, payload={"error": "server_error", "error_details": "x" * 500})
        (call,) = self.server.calls
        self.assertEqual(len(call["body"]["reason"]), 300)

    def test_without_jq_it_still_reports_the_error(self):
        self.save_health()
        tools = self.base / "tools"
        tools.mkdir()
        for name in ["sh", "cat", "sed", "awk", "tail", "head", "curl", "mktemp", "rm",
                     "basename", "dirname", "printf"]:
            found = shutil.which(name)
            if found:
                os.symlink(found, tools / name)
        self.run_hook(self.folder, path=str(tools))
        (call,) = self.server.calls
        self.assertEqual(call["body"], {"error": "billing_error", "provider": "anthropic"})

    def test_silent_in_a_session_filament_watch_started(self):
        self.save_health()
        self.run_hook(self.folder, FILAMENT_WATCH_SESSION="1")
        self.assertEqual(self.server.calls, [])

    def test_silent_outside_the_agent_folder(self):
        self.save_health()
        self.run_hook(self.other)
        self.assertEqual(self.server.calls, [])

    def test_silent_before_the_token_is_saved(self):
        self.run_hook(self.folder)
        self.assertEqual(self.server.calls, [])

    def test_an_unreachable_server_does_not_fail(self):
        self.save_health(url="http://127.0.0.1:9/mcp/agents/health")
        self.run_hook(self.folder)


if __name__ == "__main__":
    unittest.main()
