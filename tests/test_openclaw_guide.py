import subprocess
import tempfile
import unittest
from pathlib import Path


GUIDE = Path(__file__).resolve().parents[1] / "filament-openclaw" / "OPENCLAW.md"


def login_snippet(watcher, log):
    section = GUIDE.read_text().split("When your owner's message has a `Connect proof:` line", 1)[1]
    command = section.split("```sh\n", 1)[1].split("```", 1)[0]
    return command.replace("<downloaded watcher>", str(watcher)).replace("/tmp/filament-login.txt", str(log))


class OpenClawGuideTests(unittest.TestCase):
    def test_proof_login_waits_for_link_or_failure(self):
        link = "https://example.test/device?user_code=BCDF-GHJK"
        for script, expected in (
            (f"sleep 5\necho 'APPROVE {link}'\n", link),
            ("echo 'LOGIN_FAILED request expired'\nexit 1\n", "LOGIN_FAILED request expired"),
            ("exit 1\n", "LOGIN_FAILED Filament did not return a sign-in link."),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                watcher = Path(tmp) / "watcher"
                watcher.write_text(script)
                result = subprocess.run(
                    ["bash", "-c", login_snippet(watcher, Path(tmp) / "login.log")],
                    capture_output=True, text=True, timeout=12, check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)
