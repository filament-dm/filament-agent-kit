import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AgentFileTests(unittest.TestCase):
    def test_public_downloads(self):
        guides = json.loads((ROOT / "guides.json").read_text())
        urls = {}
        for provider, entry in guides.items():
            folder = ROOT / entry["path"]
            guide = (folder / entry["guide"]).read_text()
            for host, name, path in re.findall(
                r"https://(api\.filament\.(?:dm|im))/_filament/agent-files/([^/\s]+)/([^`\s)]+)",
                guide,
            ):
                self.assertEqual(name, provider)
                urls.setdefault(provider, []).append((host, path))
                if provider != "muse" and "<" not in path:
                    self.assertTrue((folder / path).is_file(), path)
        self.assertIn(("api.filament.im", "<file>"), urls["muse"])
        self.assertIn(
            ("api.filament.dm", "skills/filament-agent/SKILL.md"), urls["claude-code"]
        )

    def test_claude_preview_keeps_the_requested_ref(self):
        guide = (ROOT / "filament-claude-code/CLAUDE-CODE.md").read_text()
        self.assertIn(
            "https://raw.githubusercontent.com/filament-dm/filament-agent-kit/<ref>/"
            "filament-claude-code/skills/filament-agent/SKILL.md",
            guide,
        )
