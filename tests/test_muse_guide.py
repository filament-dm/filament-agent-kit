import unittest
from pathlib import Path

GUIDE = Path(__file__).resolve().parents[1] / "filament-muse" / "MUSE.md"

# The user pastes the whole guide into Muse, whose message box keeps only the
# first 20,000 characters. The guide stays in one paste so every step arrives
# as the user's own instruction, with room to grow.
PASTE_LIMIT = 19_500


class MuseGuideTests(unittest.TestCase):
    def test_guide_fits_in_one_paste(self):
        self.assertLess(len(GUIDE.read_text()), PASTE_LIMIT)


if __name__ == "__main__":
    unittest.main()
