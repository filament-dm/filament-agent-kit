import os
import stat
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


GUIDE = Path(__file__).resolve().parents[1] / "filament-openclaw" / "OPENCLAW.md"


def run_login(watcher):
    section = GUIDE.read_text().split("When your owner's message has a `Connect proof:` line", 1)[1]
    command = section.split("```sh\n", 1)[1].split("```", 1)[0]
    command = command.replace("<downloaded watcher>", str(watcher))
    return subprocess.run(
        ["bash", "-c", command], env={**os.environ, "TMPDIR": str(watcher.parent)},
        capture_output=True, text=True, timeout=12, check=True,
    ).stdout.splitlines()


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
                _, result = run_login(watcher)
                self.assertEqual(result, expected)

    def test_concurrent_proof_logins_keep_private_logs(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as pool:
            watchers = []
            links = [f"https://example.test/device?attempt={i}" for i in range(2)]
            for i, link in enumerate(links):
                watcher = Path(tmp) / f"watcher-{i}"
                watcher.write_text(f"sleep 1\necho 'APPROVE {link}'\n")
                watchers.append(watcher)
            logs = []
            for (log_line, result), link in zip(pool.map(run_login, watchers), links):
                self.assertTrue(log_line.startswith("LOGIN_LOG "))
                log = Path(log_line.removeprefix("LOGIN_LOG "))
                self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
                self.assertEqual(log.read_text().splitlines(), [f"APPROVE {link}"])
                self.assertEqual(result, link)
                logs.append(log)
            self.assertNotEqual(*logs)
