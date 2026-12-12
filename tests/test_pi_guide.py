import os
import re
import subprocess
import tempfile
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

    def test_tokenless_reconnect_uses_native_verification_before_restart(self):
        guide = GUIDE.read_text()
        reconnect = guide.split("## Reconnect\n", 1)[1].split("\n## ", 1)[0]
        native = guide.split("use Pi's built-in sign-in below.", 1)[1].split("\n## ", 1)[0]
        tokenless = next(line for line in reconnect.splitlines() if "| Has no Reconnect token |" in line)
        self.assertIn("built-in Pi sign-in and verification", tokenless)
        self.assertIn("go straight to step 4", tokenless)
        self.assertNotIn("SIGNED_IN", tokenless)
        self.assertRegex(native, r'filament: connected[^\n]+return to \*\*Reconnect\*\* step 4')

    def test_proof_login_waits_for_a_delayed_approval_link(self):
        section = GUIDE.read_text().split("## Part D:", 1)[1]
        command = section.split("```sh\n", 1)[1].split("```", 1)[0]
        link = "https://example.test/device?user_code=BCDF-GHJK"
        with tempfile.TemporaryDirectory() as tmp:
            watcher = Path(tmp) / "watcher"
            watcher.write_text(f"sleep 5\necho 'APPROVE {link}'\n")
            command = (command.replace("<downloaded watcher>", str(watcher))
                       .replace("/tmp/filament-<id>-login.txt", str(Path(tmp) / "login.log")))
            result = subprocess.run(
                ["bash", "-c", command], capture_output=True, text=True, timeout=12, check=True,
            )
        self.assertEqual(result.stdout.strip(), link)
