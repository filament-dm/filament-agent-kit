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

    def test_approval_does_not_require_a_reply(self):
        guide = GUIDE.read_text()
        self.assertIn(
            "Open this link, sign in to Filament and approve. It'll take around 3 minutes, "
            "go touch grass and we'll let you know when we're ready",
            guide,
        )
        self.assertNotRegex(guide, r"(?i)repl(?:y|ies) [*_]*connected")

    def test_private_chat_link_follows_the_look_around(self):
        setup = GUIDE.read_text().split("## Part C:")[1].split("## SmartWake")[0]
        self.assertEqual(setup.count("**Message your owner**"), 2)
        before, after = setup.split("**Clear the status**")
        hello = before.split("Looking around Filament")[0]
        self.assertIn(
            "`Hello from Muse — give me a minute to finish my setup and look around.`",
            hello,
        )
        self.assertIn("`event_id`", hello)
        self.assertIn("`backchannel_url`", after)
        self.assertIn("https://app.filament.dm/dm/", after)


if __name__ == "__main__":
    unittest.main()
