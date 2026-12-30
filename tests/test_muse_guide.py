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

    def test_fresh_listener_and_recovery_targets(self):
        setup, update = GUIDE.read_text().split("## Updating")
        self.assertIn("`context_mode: fresh`", setup)
        self.assertIn("every 15 minutes", setup)
        self.assertIn("job and hook both target the selected `chat_id`", setup)
        self.assertIn("**Part C** steps 1–3 in order", update)

    def test_update_confirmation_names_the_connector(self):
        updating = GUIDE.read_text().split("## Updating")[1].split("## Standing rules")[0]
        self.assertIn(
            "Answer exactly `Updated to Filament muse connector <version>`", updating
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
        setup = GUIDE.read_text().split("## Part C:")[1].split("## Updating")[0]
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
