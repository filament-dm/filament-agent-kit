import os
import re
import subprocess
import unittest
from pathlib import Path


GUIDE = Path(__file__).resolve().parents[1] / "filament-pi" / "PI.md"


class PiGuideTests(unittest.TestCase):
    def test_reconnect_logs_out_only_the_matched_profile(self):
        reconnect = GUIDE.read_text().split("## Reconnect\n", 1)[1].split("\n## ", 1)[0]
        command = re.search(r"`([^`]*pi mcp logout filament)`", reconnect).group(1)
        result = subprocess.run(
            ["bash", "-c", 'pi() { printf "%s\\n" "$PI_CODING_AGENT_DIR" "$*"; }\n'
             + command.replace("<home>", "/matched agent")],
            env={**os.environ, "PI_CODING_AGENT_DIR": "/everyday profile"},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.splitlines(), ["/matched agent/.pi-agent", "mcp logout filament"])

    def test_reconnect_uses_native_verification_before_restart(self):
        guide = GUIDE.read_text()
        reconnect = guide.split("## Reconnect\n", 1)[1].split("\n## ", 1)[0]
        native = guide.split("## Part D:", 1)[1].split("\n## ", 1)[0]
        sign_in = next(line for line in reconnect.splitlines() if line.startswith("3. "))
        self.assertIn("built-in Pi sign-in and verification", sign_in)
        self.assertIn("go to step 4", sign_in)
        self.assertNotIn("SIGNED_IN", reconnect)
        self.assertNotIn("Reconnect token", reconnect)
        self.assertRegex(native, r'filament: connected[^\n]+return to \*\*Reconnect\*\* step 4')
