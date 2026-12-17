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
    def run_login(self, snippet):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "agent home"
            watcher = root / ".filament/bin/filament-watch"
            watcher.parent.mkdir(parents=True)
            home.mkdir()
            watcher.write_text(
                'test -z "${FILAMENT_RECONNECT_TOKEN:-}" || exit 10\n'
                'test -z "${FILAMENT_CONNECT_PROOF:-}" || exit 11\n'
                f'test "$1 $2 $3" = "login --server {SERVER}" || exit 12\n'
                f'test "$4" = "{home}" || exit 13\n'
                f"sleep 5\necho 'APPROVE {LINK}'\n"
            )
            snippet = snippet.replace("<server URL>", SERVER).replace(
                "<agent directory>", str(home)
            )
            result = subprocess.run(
                ["bash", "-c", snippet],
                cwd=home,
                capture_output=True,
                text=True,
                timeout=15,
                env={
                    **os.environ,
                    "HOME": tmp,
                    "TMPDIR": tmp,
                    "FILAMENT_RECONNECT_TOKEN": "inherited",
                    "FILAMENT_CONNECT_PROOF": "inherited",
                },
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            path, output = result.stdout.splitlines()
            log = Path(path.removeprefix("Login log: "))
            self.assertEqual(output, LINK, log.read_text())
            self.assertEqual(log.read_text(), f"APPROVE {LINK}\n")
            self.assertEqual(log.parent.stat().st_mode & 0o777, 0o700)

    def test_agent_reconnect_uses_the_installed_watcher(self):
        for provider in ("claude-code", "codex"):
            with self.subTest(provider=provider):
                guide = (
                    ROOT / f"filament-{provider}/skills/filament-agent/SKILL.md"
                ).read_text()
                section = guide.split("## Signing in again", 1)[1]
                snippet = section.split("```bash\n", 1)[1].split("```", 1)[0]
                self.run_login(snippet)
