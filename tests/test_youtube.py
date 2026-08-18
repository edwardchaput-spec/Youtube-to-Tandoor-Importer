from __future__ import annotations

import unittest

from errors import InputError
from youtube import choose_caption_language, clean_vtt, parse_youtube_url


class YouTubeURLTests(unittest.TestCase):
    def test_canonicalizes_common_video_urls(self):
        expected = "https://www.youtube.com/watch?v=abcdefghijk"
        cases = [
            "https://youtu.be/abcdefghijk?si=tracking",
            "https://www.youtube.com/watch?v=abcdefghijk&t=42",
            "https://m.youtube.com/shorts/abcdefghijk",
            "youtube.com/live/abcdefghijk?feature=share",
        ]
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(parse_youtube_url(value).canonical, expected)

    def test_canonicalizes_playlist(self):
        parsed = parse_youtube_url(
            "https://www.youtube.com/playlist?list=PLabcdefghijk&si=tracking"
        )
        self.assertEqual(parsed.kind, "playlist")

    def test_playlist_action_accepts_a_watch_url_with_list(self):
        parsed = parse_youtube_url(
            "https://www.youtube.com/watch?v=abcdefghijk&list=PLabcdefghijk",
            require_kind="playlist",
        )
        self.assertEqual(parsed.kind, "playlist")
        self.assertEqual(parsed.playlist_id, "PLabcdefghijk")
        self.assertEqual(
            parsed.canonical,
            "https://www.youtube.com/playlist?list=PLabcdefghijk",
        )

    def test_rejects_non_youtube_and_credentials(self):
        for value in (
            "https://example.com/watch?v=abcdefghijk",
            "file:///etc/passwd",
            "https://" + "user:pass@" + "youtube.com/watch?v=abcdefghijk",
        ):
            with self.subTest(value=value):
                with self.assertRaises(InputError):
                    parse_youtube_url(value)

    def test_require_kind(self):
        with self.assertRaises(InputError):
            parse_youtube_url(
                "https://youtube.com/playlist?list=PLabcdefghijk",
                require_kind="video",
            )


class CaptionTests(unittest.TestCase):
    def test_clean_vtt_removes_markup_and_rolling_duplicates(self):
        source = """WEBVTT

00:00:01.000 --> 00:00:02.000
<c>Chop</c>

00:00:02.000 --> 00:00:03.000
<c>Chop the onions</c>

00:00:03.000 --> 00:00:04.000
Chop the onions
"""
        self.assertEqual(clean_vtt(source), "Chop the onions")

    def test_prefers_source_language_then_manual_caption(self):
        meta = {
            "language": "es",
            "subtitles": {"es": [{}], "en": [{}]},
            "automatic_captions": {"fr": [{}]},
        }
        self.assertEqual(choose_caption_language(meta), "es")

    def test_falls_back_to_english_caption(self):
        meta = {"subtitles": {}, "automatic_captions": {"de": [{}], "en": [{}]}}
        self.assertEqual(choose_caption_language(meta), "en")

    def test_prefers_original_automatic_caption_over_machine_translations(self):
        meta = {
            "automatic_captions": {
                "af": [{"name": "Afrikaans"}],
                "es-orig": [{"name": "Spanish (Original)"}],
                "en": [{"name": "English"}],
            }
        }
        self.assertEqual(choose_caption_language(meta), "es-orig")

    def test_does_not_guess_an_arbitrary_automatic_translation(self):
        meta = {"automatic_captions": {"af": [], "zu": []}}
        self.assertEqual(choose_caption_language(meta), "")


if __name__ == "__main__":
    unittest.main()
