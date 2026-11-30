import json
import os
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
    "error_details": "Your credit balance is too low",
    "last_assistant_message": "API Error",
}


class Recorder(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        self.server.calls.append(
            {
                "path": self.path,
                "auth": self.headers.get("authorization"),
                "body": json.loads(self.rfile.read(length)),
            }
        )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"kind": "out_of_credits"}')

    def log_message(self, *args):
        pass


class StopFailureHookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "home"
        self.agents = self.home / ".filament/agents"
        self.agents.mkdir(parents=True)
        self.folder = base / "agent folder"
        self.folder.mkdir()
        self.other = base / "elsewhere"
        self.other.mkdir()
        (self.agents / "sprocket.md").write_text(
            f"---\nserver: filament-sprocket\ndir: {self.folder}\n---\n# sprocket\n"
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        self.server.calls = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp/agents/trouble"

    def save_trouble(self, url=None):
        (self.agents / "sprocket.trouble").write_text(
            f"url={url or self.url}\ntoken=tok.en\n"
        )

    def run_hook(self, cwd, payload=INPUT, path=None):
        env = {"HOME": str(self.home), "PATH": path or os.environ["PATH"]}
        result = subprocess.run(
            ["sh", str(HOOK)],
            cwd=cwd,
            env=env,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")

    def test_hooks_json_runs_the_script_on_provider_errors(self):
        path = ROOT / "filament-claude-code/hooks/hooks.json"
        (group,) = json.loads(path.read_text())["hooks"]["StopFailure"]
        reasons = group["matcher"].split("|")
        self.assertIn("billing_error", reasons)
        self.assertIn("authentication_failed", reasons)
        self.assertNotIn("max_output_tokens", reasons)
        (hook,) = group["hooks"]
        self.assertEqual(
            hook["command"], 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/stop-failure.sh"'
        )

    def test_reports_the_error_with_the_saved_token(self):
        self.save_trouble()
        self.run_hook(self.folder)
        (call,) = self.server.calls
        self.assertEqual(call["path"], "/mcp/agents/trouble")
        self.assertEqual(call["auth"], "Trouble tok.en")
        self.assertEqual(
            call["body"],
            {
                "reason": "billing_error",
                "provider": "anthropic",
                "detail": "Your credit balance is too low",
            },
        )

    def test_silent_outside_the_agent_folder(self):
        self.save_trouble()
        self.run_hook(self.other)
        self.assertEqual(self.server.calls, [])

    def test_silent_before_the_token_is_saved(self):
        self.run_hook(self.folder)
        self.assertEqual(self.server.calls, [])

    def test_an_unreachable_server_does_not_fail(self):
        self.save_trouble(url="http://127.0.0.1:9/mcp/agents/trouble")
        self.run_hook(self.folder)


if __name__ == "__main__":
    unittest.main()
