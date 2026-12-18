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

    def test_skill_downloads_use_the_connector_host(self):
        guide = GUIDE.read_text()
        install = guide.split("## Part B:")[1].split("## Part C:")[0]
        self.assertIn("`https://api.filament.im/_filament/muse/skill/<file>`", install)
        self.assertNotIn("raw.githubusercontent.com", guide)
        self.assertEqual(
            [line.strip(" -`") for line in install.splitlines() if line.startswith("   - `")],
            ["SKILL.md", "bin/filament", "references/protocol.md", "hooks/filament-boot.sh"],
        )

    def test_messages_before_and_after_authorization(self):
        guide = GUIDE.read_text()
        connect = guide.split("## Part A:")[1].split("## Part B:")[0]
        before, after = connect.split("Muse confirms successful authorization")
        self.assertIn('"Open this link, sign in to Filament and approve."', before)
        self.assertNotIn("3 minutes", before)
        self.assertEqual(guide.count("Connected!"), 1)
        launch, resume = after.split("When that background exec returns")
        self.assertIn("`sleep 10 && echo filament-setup-resume`", launch)
        self.assertIn("`background: true`", launch)
        self.assertIn(
            "Immediately end the turn with exactly \"Connected! It'll take around 3 minutes, "
            "go touch grass and we'll let you know when we're ready.\"",
            launch,
        )
        self.assertIn("`filament-setup-resume` in a new turn", resume)
        self.assertIn("without waiting for a reply", resume)
        self.assertIn("go to **Part B**", resume)
        self.assertIn("For **Updating**, return to step 4", resume)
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
