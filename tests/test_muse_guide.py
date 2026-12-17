import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "filament-muse" / "MUSE.md"
SETUP = ROOT / "filament-muse" / "SETUP.md"

# The user pastes the whole guide into Muse, whose message box keeps only the
# first 20,000 characters. The paste carries only what must come from the user
# (connect, install, follow SETUP.md); SETUP.md, fetched with the skill files,
# carries the rest. In the Dec 16 2026 lab a short paste onboarded a fresh Muse
# as fully as the 19K guide, with the same user steps.
PASTE_LIMIT = 4_000

SETUP_URL = (
    "https://raw.githubusercontent.com/filament-dm/filament-agent-kit/main/"
    "filament-muse/SETUP.md"
)


def frontmatter(path: Path) -> dict[str, str]:
    head = path.read_text().split("---\n")[1]
    return dict(re.findall(r'^(\w+): "?([^"\n]+)"?$', head, re.M))


class MuseGuideTests(unittest.TestCase):
    def test_guide_fits_in_a_short_paste(self):
        self.assertLess(len(GUIDE.read_text()), PASTE_LIMIT)

    def test_setup_carries_the_guide_version(self):
        # SETUP.md reports the version from its own header.
        self.assertEqual(frontmatter(SETUP), frontmatter(GUIDE))

    def test_both_files_fetch_setup_from_this_repo(self):
        self.assertIn(SETUP_URL, GUIDE.read_text())
        self.assertIn(SETUP_URL, SETUP.read_text())

    def test_updates_go_through_setup_not_the_paste(self):
        # The paste is for a first connect only. `/filament update` and the
        # Updating section fetch the newest SETUP.md directly.
        self.assertNotIn("## Updating", GUIDE.read_text())
        setup = SETUP.read_text()
        self.assertNotIn("guide.update.url", setup)
        self.assertGreaterEqual(setup.count(SETUP_URL), 3)

    def test_setup_has_the_sections_the_guide_names(self):
        text = SETUP.read_text()
        for heading in ("## Part A", "## Part B", "## Part C", "## Filament commands", "## Updating"):
            self.assertIn(heading, text)


if __name__ == "__main__":
    unittest.main()
