import os
import re
import shutil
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

    @unittest.skipUnless(shutil.which("jq"), "watcher sign-in needs jq")
    def test_proof_login_retry_uses_a_new_log(self):
        command, wait, *_ = self.shell_blocks("Part D:")
        with tempfile.TemporaryDirectory() as tmp:
            watcher = Path(tmp) / "watcher"
            watcher.write_text("echo 'APPROVE https://old.test'\necho 'LOGIN_FAILED expired'\n")
            first, _ = self.run_login(command, watcher)
            self.assertIn("LOGIN_FAILED expired", first.read_text())
            watcher.write_text(
                'test "$FILAMENT_CONNECT_PROOF" = "Connect proof" || exit 10\n'
                "sleep 5\necho 'APPROVE https://new.test'\necho SIGNED_IN\n"
            )
            second, output = self.run_login(command, watcher)
            self.assertNotEqual(first, second)
            self.assertEqual(output, ["https://new.test"])
            self.assertEqual(self.run_shell(wait.replace("<login log>", str(second))).stdout.strip(), "SIGNED_IN")

    def test_reconnect_waits_for_a_delayed_approval_link(self):
        command, = self.shell_blocks("Reconnect")
        _, wait, *_ = self.shell_blocks("Part D:")
        link = "https://example.test/device?user_code=BCDF-GHJK"
        with tempfile.TemporaryDirectory() as tmp:
            watcher = Path(tmp) / "watcher"
            watcher.write_text(
                'test "$FILAMENT_RECONNECT_TOKEN" = "Reconnect token" || exit 10\n'
                'test -z "${FILAMENT_CONNECT_PROOF:-}" || exit 11\n'
                'test "$*" = "login --server https://custom.test/mcp agent home" || exit 12\n'
                'if read -r line; then exit 13; fi\n'
                f"sleep 5\necho 'APPROVE {link}'\necho SIGNED_IN\n"
            )
            log, output = self.run_login(command, watcher)
            self.assertEqual(output, [link])
            self.assertEqual(self.run_shell(wait.replace("<login log>", str(log))).stdout.strip(), "SIGNED_IN")

    def test_proof_setup_starts_the_installed_watcher_with_saved_settings(self):
        section = self.guide_section("Part F:")
        write_files, *_ = self.shell_blocks("Part F:")
        row = next(line for line in section.splitlines() if "| Watcher with a Connect proof |" in line)
        start, = re.findall(r"`([^`]+)`", row)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "agent home"
            home.mkdir()
            self.run_shell(write_files.replace("<id>", "test-agent").replace("<home>", str(home)))
            conf = home / "filament-watch.conf"
            settings = conf.read_text() + "server_url=https://custom.test/mcp\n"
            conf.write_text(settings)
            watcher = root / ".filament/bin/filament-watch"
            watcher.parent.mkdir(parents=True)
            watcher.write_text('#!/bin/sh\ntest "$1" = start && cat "$2/filament-watch.conf"\n')
            watcher.chmod(0o700)
            result = self.run_shell(start.replace("<home>", str(home)), HOME=tmp)
            self.assertEqual(result.stdout, settings)
            self.assertEqual(conf.read_text(), settings)

    @staticmethod
    def guide_section(heading):
        return GUIDE.read_text().split(f"## {heading}", 1)[1].split("\n## ", 1)[0]

    def shell_blocks(self, heading):
        return re.findall(r"```sh\n(.*?)```", self.guide_section(heading), re.DOTALL)

    @staticmethod
    def run_shell(command, **env):
        return subprocess.run(
            ["bash", "-c", command], env={**os.environ, **env},
            capture_output=True, text=True, timeout=15, check=True,
        )

    def run_login(self, command, watcher):
        command = (command.replace("<downloaded watcher>", str(watcher))
                   .replace("<Connect proof>", "Connect proof")
                   .replace("<Reconnect token>", "Reconnect token")
                   .replace("<Server URL>", "https://custom.test/mcp")
                   .replace("<home>", "agent home"))
        result = self.run_shell(command, TMPDIR=str(watcher.parent), FILAMENT_CONNECT_PROOF="inherited")
        path, *output = result.stdout.splitlines()
        log = Path(path.removeprefix("Login log: "))
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        return log, output
