from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from config import Settings


class SettingsTests(unittest.TestCase):
    def test_invalid_integer_falls_back_without_crashing(self):
        with patch.dict(os.environ, {"ASR_MIN_CHARS": "not-a-number"}, clear=True):
            self.assertEqual(Settings.from_env().asr_min_chars, 800)

    def test_limits_unsafe_extreme_values(self):
        with patch.dict(
            os.environ,
            {"MAX_CONCURRENT_IMPORTS": "0", "MAX_PLAYLIST_ITEMS": "999999"},
            clear=True,
        ):
            settings = Settings.from_env()
            self.assertEqual(settings.max_concurrent_imports, 1)
            self.assertEqual(settings.max_playlist_items, 500)

    def test_readiness_does_not_expose_secrets(self):
        with patch.dict(
            os.environ,
            {
                "TANDOOR_BASE_URL": "http://tandoor.example",
                "TANDOOR_API_TOKEN": "super-secret",
                "TANDOOR_EXTERNAL_BASE": "https://recipes.example",
            },
            clear=True,
        ):
            readiness = Settings.from_env().readiness()
        self.assertTrue(readiness["tandoor_configured"])
        self.assertTrue(readiness["tandoor_external_configured"])
        self.assertNotIn("super-secret", repr(readiness))


if __name__ == "__main__":
    unittest.main()
