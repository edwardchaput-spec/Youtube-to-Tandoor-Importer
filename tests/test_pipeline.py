from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from config import Settings
from models import RecipeData
from pipeline import ImportPipeline, ImportResult
from storage import Storage
from tandoor import TandoorResult
from whisper import WhisperResult
from youtube import CaptionResult


class FakeYouTube:
    def fetch_metadata(self, source):
        return {
            "id": source.video_id,
            "title": "Receta de tortilla",
            "uploader": "Cocina",
            "description": "Una receta completa de tortilla con huevos y patatas.",
            "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
        }

    def fetch_captions(self, source, metadata):
        return CaptionResult("huevos patatas aceite. cortar mezclar cocinar y servir.", "es")


class FakeWhisper:
    def transcribe(self, url):
        return WhisperResult(
            "Use four eggs and two potatoes. Slice the potatoes, fry them, add eggs, and cook.",
            "es",
        )


class FakeOllama:
    def extract_recipe(self, transcript, metadata, progress=None):
        return RecipeData.from_model_payload(
            {
                "title_original": "Tortilla española",
                "title_en": "Spanish omelette",
                "description_en": "A classic potato omelette.",
                "ingredients_en": ["4 eggs", "2 potatoes", "olive oil"],
                "steps_en": ["Slice and fry the potatoes.", "Add eggs and cook."],
                "tags": ["Spanish"],
                "source_language": "Spanish",
                "servings": "4",
                "confidence": 0.9,
                "warnings": [],
            }
        )


class FakeTandoor:
    calls = 0

    def create_recipe(self, recipe, source_url, metadata):
        self.calls += 1
        return TandoorResult(101, "Tortilla española (Spanish omelette)")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        with patch.dict(
            os.environ,
            {
                "DEDUPE_DB": os.path.join(self.tempdir.name, "dedupe.sqlite"),
                "TANDOOR_EXTERNAL_BASE": "https://tandoor.example",
                "ASR_MIN_CHARS": "800",
                "MIN_TRANSCRIPT_CHARS": "20",
            },
            clear=True,
        ):
            settings = Settings.from_env()
        self.storage = Storage(settings)
        self.tandoor = FakeTandoor()
        self.pipeline = ImportPipeline(
            settings,
            self.storage,
            FakeYouTube(),
            FakeWhisper(),
            FakeOllama(),
            self.tandoor,
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_import_uses_whisper_then_creates_and_dedupes(self):
        url = "https://youtu.be/abcdefghijk?si=tracking"
        first = self.pipeline.import_video(url, user="alice")
        second = self.pipeline.import_video(url, user="alice")
        self.assertFalse(first.deduped)
        self.assertTrue(second.deduped)
        self.assertEqual(first.recipe_id, 101)
        self.assertEqual(self.tandoor.calls, 1)
        self.assertEqual(first.transcript_source, "Whisper (es)")

    def test_prepare_supports_review_before_creation(self):
        prepared = self.pipeline.prepare_video("https://youtube.com/shorts/abcdefghijk")
        self.assertNotIsInstance(prepared, ImportResult)
        self.assertEqual(prepared.recipe.source_language, "Spanish")
        self.assertEqual(self.tandoor.calls, 0)


if __name__ == "__main__":
    unittest.main()
