import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


CLAUDE = Path(__file__).resolve().parents[1] / "filament-claude-code"


def login_snippet(guide):
    section = guide.read_text().split("2. Fetch filament-watch and start the sign-in", 1)[1]
    return section.split("```bash\n", 1)[1].split("```", 1)[0]


@unittest.skipUnless(shutil.which("curl") and shutil.which("jq"), "needs curl and jq")
class ClaudeConnectTests(unittest.TestCase):
    def test_fresh_connect_waits_for_a_delayed_approval_link(self):
        command = login_snippet(CLAUDE / "skills/connect/SKILL.md")
        self.assertEqual(command, login_snippet(CLAUDE / "CLAUDE-CODE.md"))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "new agent"
            home.mkdir()
            watcher = Path(tmp) / "watcher"
            watcher.write_text(
                'test -z "${FILAMENT_RECONNECT_TOKEN:-}" || exit 10\n'
                'test "$1 $2 $3" = "login --server http://localhost:1234/mcp/agents" || exit 11\n'
                'test -d "$4" || exit 12\n'
                'sleep 5\n'
                'echo "APPROVE http://localhost:1234/device?user_code=BCDF-GHJK"\n'
            )
            command = (command.replace("<home>", str(home))
                       .replace("<watcher URL>", watcher.as_uri())
                       .replace("<server URL>", "http://localhost:1234/mcp/agents"))
            result = subprocess.run(
                ["bash", "-c", command],
                env={**os.environ, "FILAMENT_RECONNECT_TOKEN": "old-proof"},
                capture_output=True,
                text=True,
                timeout=15,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "http://localhost:1234/device?user_code=BCDF-GHJK")
