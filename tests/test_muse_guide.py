import re
import unittest
from pathlib import Path

DIR = Path(__file__).resolve().parents[1] / "filament-muse"
GUIDE = DIR / "MUSE.md"
RUNNING = DIR / "RUNNING.md"

# Muse's message box keeps the first 20,000 characters of a paste. The user
# pastes the whole guide, so it stays under that with room to grow.
PASTE_LIMIT = 19_500


class MuseGuideTests(unittest.TestCase):
    def setUp(self):
        self.text = GUIDE.read_text()

    def test_guide_fits_in_one_paste(self):
        self.assertLess(len(self.text), PASTE_LIMIT)

    def test_setup_installs_running_md(self):
        url = "https://raw.githubusercontent.com/filament-dm/filament-agent-kit/main/filament-muse/RUNNING.md"
        self.assertIn(f"`~/workspace/skills/filament/references/running.md` | `{url}` |", self.text)
        self.assertIn(url, re.split(r"(?m)^## Updating", self.text)[1])

    def test_sections_named_from_running_md_exist_there(self):
        running = RUNNING.read_text()
        for name in ("SmartWake", "Look around", "Filament commands", "Updating", "Standing rules"):
            with self.subTest(name=name):
                self.assertRegex(running, rf"(?m)^## {name}")
        for name in ("SmartWake", "Look around", "Filament commands", "Standing rules"):
            with self.subTest(name=name):
                self.assertNotRegex(self.text, rf"(?m)^## {name}")


if __name__ == "__main__":
    unittest.main()
