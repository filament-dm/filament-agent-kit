import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = "https://custom.test/device?user_code=BCDF-GHJK"
SERVER = "https://custom.test/mcp/agents"


@unittest.skipUnless(shutil.which("curl") and shutil.which("jq"), "needs curl and jq")
class WatcherGuideLoginTests(unittest.TestCase):
    def run_login(self, snippet, proof, absent, inherited):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "agent home"
            cached = root / ".filament/bin/filament-watch"
            cached.parent.mkdir(parents=True)
            cached.write_text("echo LOGIN_FAILED stale watcher\n")
            home.mkdir()
            watcher = root / "custom watcher"
            watcher.write_text(
                f'test "${proof}" = "value+bound" || exit 10\n'
                f'test -z "${{{absent}:-}}" || exit 11\n'
                f'test "$1 $2 $3" = "login --server {SERVER}" || exit 12\n'
                f'test "$4" = "{home}" || exit 13\n'
                f"sleep 5\necho 'APPROVE {LINK}'\n"
            )
            snippet = (
                snippet.replace("<watcher URL>", watcher.as_uri())
                .replace("<server URL>", SERVER)
                .replace("<home>", str(home))
                .replace("<agent directory>", str(home))
                .replace("<Reconnect token>", "value+bound")
            )
            result = subprocess.run(
                ["bash", "-c", snippet],
                cwd=home,
                capture_output=True,
                text=True,
                timeout=15,
                env={**os.environ, "HOME": tmp, "TMPDIR": tmp, absent: inherited},
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            path, output = result.stdout.splitlines()
            log = Path(path.removeprefix("Login log: "))
            self.assertEqual(output, LINK, log.read_text())
            self.assertEqual(log.read_text(), f"APPROVE {LINK}\n")
            self.assertEqual(log.parent.stat().st_mode & 0o777, 0o700)

    def test_codex_connect_delivers_the_proof_to_the_downloaded_watcher(self):
        guide = (ROOT / "filament-codex/skills/connect/SKILL.md").read_text()
        section = guide.split("2. Fetch filament-watch and start the sign-in", 1)[1]
        snippet = section.split("```bash\n", 1)[1].split("```", 1)[0]
        snippet = snippet.replace(
            "env -u FILAMENT_RECONNECT_TOKEN ",
            'env -u FILAMENT_RECONNECT_TOKEN FILAMENT_CONNECT_PROOF="value+bound" ',
        )
        self.run_login(
            snippet, "FILAMENT_CONNECT_PROOF", "FILAMENT_RECONNECT_TOKEN", "old-token"
        )

    def test_agent_reconnect_uses_the_message_watcher_and_token(self):
        for provider in ("claude-code", "codex"):
            with self.subTest(provider=provider):
                guide = (
                    ROOT / f"filament-{provider}/skills/filament-agent/SKILL.md"
                ).read_text()
                section = guide.split("| Token and `Watcher:` |", 1)[1]
                snippet = section.split("```bash\n", 1)[1].split("```", 1)[0]
                self.run_login(
                    snippet,
                    "FILAMENT_RECONNECT_TOKEN",
                    "FILAMENT_CONNECT_PROOF",
                    "old-proof",
                )
