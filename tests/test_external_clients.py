from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import requests

from config import Settings
from errors import ExternalServiceError
from models import RecipeData
from ollama import OllamaClient
from tandoor import TandoorClient
from whisper import WhisperClient


def configured_settings() -> Settings:
    with patch.dict(
        os.environ,
        {
            "OLLAMA_BASE_URL": "http://ollama.example",
            "OLLAMA_MODEL": "test-model",
            "WHISPER_BASE_URL": "http://whisper.example",
            "WHISPER_API_KEY": "test-key",
            "TANDOOR_BASE_URL": "http://tandoor.example",
            "TANDOOR_API_TOKEN": "test-token",
            "TANDOOR_EXTERNAL_BASE": "https://tandoor.example",
        },
        clear=True,
    ):
        return Settings.from_env()


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class PostSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class ExternalClientTests(unittest.TestCase):
    def test_whisper_uses_key_timeout_and_validates_result(self):
        session = PostSession(FakeResponse(payload={"text": "hola cocina", "lang": "es"}))
        result = WhisperClient(configured_settings(), session=session).transcribe(
            "https://www.youtube.com/watch?v=abcdefghijk"
        )
        self.assertEqual(result.language, "es")
        _, request = session.calls[0]
        self.assertEqual(request["headers"]["X-API-Key"], "test-key")
        self.assertEqual(request["timeout"][0], 10)
        self.assertFalse(request["allow_redirects"])

    def test_ollama_uses_json_schema_and_validates_recipe(self):
        payload = {
            "title_original": "Sopa",
            "title_en": "Soup",
            "description_en": "A soup.",
            "ingredients_en": ["water", "vegetables"],
            "steps_en": ["Simmer the vegetables."],
            "tags": ["Soup"],
            "source_language": "Spanish",
            "servings": "4",
            "confidence": 0.9,
            "warnings": [],
        }
        response = FakeResponse(payload={"message": {"content": json.dumps(payload)}})
        session = PostSession(response)
        recipe = OllamaClient(configured_settings(), session=session).extract_recipe(
            "Añada las verduras al agua y cocine lentamente.",
            {"title": "Sopa", "uploader": "Cocina"},
        )
        self.assertEqual(recipe.title_en, "Soup")
        request_json = session.calls[0][1]["json"]
        self.assertIsInstance(request_json["format"], dict)
        self.assertFalse(request_json["format"]["additionalProperties"])
        self.assertIn("untrusted", request_json["messages"][0]["content"])
        self.assertFalse(session.calls[0][1]["allow_redirects"])

    def test_ollama_rejects_unreadable_model_output(self):
        session = PostSession(FakeResponse(payload={"message": {"content": "not json"}}))
        with self.assertRaises(ExternalServiceError) as caught:
            OllamaClient(configured_settings(), session=session).extract_recipe(
                "A sufficiently long transcript about soup preparation and ingredients.",
                {"title": "Soup"},
            )
        self.assertIn("unreadable", caught.exception.public_message)


class TandoorSession:
    def __init__(self, *, time_out_create=False):
        self.calls = []
        self.time_out_create = time_out_create

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if method == "POST" and url.endswith("/api/recipe/"):
            if self.time_out_create:
                raise requests.Timeout("timed out")
            return FakeResponse(payload={"id": 77, "name": "Sopa (Soup)"})
        if method == "GET" and url.endswith("/api/recipe/"):
            return FakeResponse(payload={"results": []})
        if method == "GET" and url.endswith("/api/keyword/"):
            label = kwargs["params"]["search"]
            return FakeResponse(payload={"results": [{"id": len(label) + 1, "label": label}]})
        return FakeResponse(payload={})


class TandoorClientTests(unittest.TestCase):
    @staticmethod
    def recipe() -> RecipeData:
        return RecipeData.from_model_payload(
            {
                "title_original": "Sopa",
                "title_en": "Soup",
                "description_en": "A soup.",
                "ingredients_en": ["water", "vegetables"],
                "steps_en": ["Simmer the vegetables."],
                "tags": ["Soup"],
                "source_language": "Spanish",
                "servings": "4",
                "confidence": 0.9,
                "warnings": [],
            }
        )

    def test_creates_categorized_recipe_and_safe_thumbnail(self):
        session = TandoorSession()
        client = TandoorClient(configured_settings(), session=session)
        result = client.create_recipe(
            self.recipe(),
            "https://www.youtube.com/watch?v=abcdefghijk",
            {
                "uploader": "Cocina",
                "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
            },
        )
        self.assertEqual(result.recipe_id, 77)
        create_call = session.calls[0]
        self.assertFalse(create_call[2]["allow_redirects"])
        steps = create_call[2]["json"]["steps"]
        self.assertEqual(steps[0]["name"], "Ingredients")
        self.assertIn("• water", steps[0]["instruction"])
        self.assertEqual(steps[1]["instruction"], "Simmer the vegetables.")
        self.assertEqual(
            client._safe_thumbnail("http://unsafe.example/image.jpg"), ""
        )

    def test_ambiguous_create_is_not_blindly_retried(self):
        session = TandoorSession(time_out_create=True)
        client = TandoorClient(configured_settings(), session=session)
        with self.assertRaises(ExternalServiceError) as caught:
            client.create_recipe(
                self.recipe(),
                "https://www.youtube.com/watch?v=abcdefghijk",
                {},
            )
        self.assertEqual(caught.exception.code, "tandoor_create_uncertain")
        create_calls = [
            call for call in session.calls if call[0] == "POST" and call[1].endswith("/api/recipe/")
        ]
        self.assertEqual(len(create_calls), 1)

    def test_missing_configuration_is_not_reported_as_ambiguous_create(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings.from_env()
        with self.assertRaises(ExternalServiceError) as caught:
            TandoorClient(settings, session=TandoorSession()).create_recipe(
                self.recipe(),
                "https://www.youtube.com/watch?v=abcdefghijk",
                {},
            )
        self.assertEqual(caught.exception.code, "tandoor_not_configured")

    def test_keyword_conflict_retry_is_bounded(self):
        class ConflictSession:
            def __init__(self):
                self.posts = 0

            def request(self, method, url, **kwargs):
                if method == "GET":
                    return FakeResponse(payload={"results": []})
                self.posts += 1
                return FakeResponse(status_code=409, payload={})

        session = ConflictSession()
        with self.assertRaises(ExternalServiceError):
            TandoorClient(configured_settings(), session=session)._ensure_keyword_id("Soup")
        self.assertEqual(session.posts, 2)


if __name__ == "__main__":
    unittest.main()
