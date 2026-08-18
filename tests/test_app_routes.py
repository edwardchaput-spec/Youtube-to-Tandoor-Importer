from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

try:
    from fastapi.testclient import TestClient
except ModuleNotFoundError as exc:  # Core tests can run without web dependencies.
    raise unittest.SkipTest("FastAPI route dependencies are not installed") from exc


_tempdir = tempfile.TemporaryDirectory()
os.environ["DEDUPE_DB"] = os.path.join(_tempdir.name, "routes.sqlite")
os.environ["TANDOOR_EXTERNAL_BASE"] = "https://tandoor.example"

import app as application  # noqa: E402
from errors import ExternalServiceError  # noqa: E402
from models import RecipeData  # noqa: E402
from pipeline import ImportResult, PreparedImport  # noqa: E402
from youtube import parse_youtube_url  # noqa: E402


AUTH = {"X-Auth-User": "alice"}
VIDEO_URL = "https://youtu.be/abcdefghijk"


def prepared_import() -> PreparedImport:
    return PreparedImport(
        source=parse_youtube_url(VIDEO_URL),
        metadata={
            "id": "abcdefghijk",
            "title": "Sopa",
            "uploader": "Cocina",
            "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
        },
        recipe=RecipeData.from_model_payload(
            {
                "title_original": "Sopa",
                "title_en": "Soup",
                "description_en": "A simple soup.",
                "ingredients_en": ["1 litre water", "vegetables"],
                "steps_en": ["Simmer until tender."],
                "tags": ["Soup"],
                "source_language": "Spanish",
                "servings": "4",
                "confidence": 0.8,
                "warnings": [],
            }
        ),
        transcript_source="captions (es)",
        warnings=[],
    )


class AppRouteTests(unittest.TestCase):
    def setUp(self):
        with application.rate_limiter._lock:
            application.rate_limiter._hits.clear()

    def test_home_has_external_script_and_security_headers(self):
        with TestClient(application.app) as client:
            response = client.get("/", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        self.assertIn('/static/app.js', response.text)
        self.assertNotIn('<script>\n', response.text)
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("script-src 'self'", response.headers["content-security-policy"])

    def test_home_exposes_playlist_import_only_when_enabled(self):
        enabled = replace(application.settings, enable_playlist_import=True)
        with patch.object(application, "settings", enabled):
            with TestClient(application.app) as client:
                response = client.get("/", headers=AUTH)
        self.assertIn('id="playlist-form"', response.text)

    def test_rate_limiter_identity_state_is_bounded(self):
        limiter = application.RateLimiter()
        for index in range(2100):
            limiter.check("preview", f"user-{index}", 5)
        self.assertLessEqual(len(limiter._hits), 2000)

    def test_rejects_non_youtube_url_before_external_call(self):
        with TestClient(application.app) as client:
            response = client.post("/api/imports", headers=AUTH, data={"url": "https://example.com/video"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "invalid_input")

    def test_rejects_cross_origin_write(self):
        headers = {**AUTH, "Origin": "https://evil.example", "Host": "importer.example"}
        with TestClient(application.app) as client:
            response = client.post("/api/imports", headers=headers, data={"url": VIDEO_URL})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "origin_rejected")

    def test_external_error_detail_is_not_returned(self):
        error = ExternalServiceError(
            "YouTube",
            "The video could not be read.",
            detail="internal topology and secret diagnostic",
        )
        with patch.object(application.youtube_client, "fetch_metadata", side_effect=error):
            with TestClient(application.app) as client:
                response = client.post("/api/preview", headers=AUTH, data={"url": VIDEO_URL})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"], "The video could not be read.")
        self.assertNotIn("topology", response.text)

    def test_background_review_and_confirm_workflow(self):
        prepared = prepared_import()
        created = ImportResult(
            recipe_id=321,
            recipe_name="Sopa (Soup)",
            recipe_url="https://tandoor.example/recipe/321",
            deduped=False,
            warnings=[],
            source_language="Spanish",
            transcript_source="captions (es)",
        )
        with patch.object(application.pipeline, "prepare_video", return_value=prepared), patch.object(
            application.pipeline, "create_prepared", return_value=created
        ):
            with TestClient(application.app) as client:
                started = client.post("/api/imports", headers=AUTH, data={"url": VIDEO_URL})
                self.assertEqual(started.status_code, 202)
                job_id = started.json()["job_id"]
                draft = client.get(f"/api/jobs/{job_id}", headers=AUTH).json()["job"]
                self.assertEqual(draft["status"], "awaiting_review")
                self.assertEqual(draft["draft"]["ingredients_en"][0], "1 litre water")

                confirmed = client.post(
                    f"/api/jobs/{job_id}/confirm",
                    headers=AUTH,
                    json={"recipe": draft["draft"]},
                )
                self.assertEqual(confirmed.status_code, 202)
                result = client.get(f"/api/jobs/{job_id}", headers=AUTH).json()["job"]
                self.assertEqual(result["status"], "success")
                self.assertEqual(result["recipe_id"], 321)

    def test_job_is_private_to_authenticated_user(self):
        job_id = application.storage.create_job(user="alice", url=VIDEO_URL)
        with TestClient(application.app) as client:
            response = client.get(f"/api/jobs/{job_id}", headers={"X-Auth-User": "bob"})
        self.assertEqual(response.status_code, 404)

    def test_dedupe_delete_requires_identity(self):
        with TestClient(application.app) as client:
            response = client.post("/dedupe/delete", data={"url": VIDEO_URL})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
