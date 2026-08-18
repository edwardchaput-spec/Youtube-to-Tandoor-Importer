from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from config import Settings
from storage import Storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        path = os.path.join(self.tempdir.name, "dedupe.sqlite")
        with patch.dict(os.environ, {"DEDUPE_DB": path}, clear=True):
            self.settings = Settings.from_env()
        self.storage = Storage(self.settings)
        self.storage.initialize()

    def tearDown(self):
        self.tempdir.cleanup()

    def test_preserves_dedupe_and_matches_legacy_url_forms(self):
        self.storage.dedupe_store("https://youtu.be/abcdefghijk", 42)
        self.assertEqual(
            self.storage.dedupe_lookup(
                "https://www.youtube.com/watch?v=abcdefghijk",
                video_id="abcdefghijk",
            ),
            42,
        )

    def test_claim_prevents_concurrent_creation(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        self.assertTrue(self.storage.claim_import(url, "first"))
        self.assertFalse(self.storage.claim_import(url, "second"))
        self.storage.release_claim(url, "first")
        self.assertTrue(self.storage.claim_import(url, "third"))

    def test_claim_can_only_be_released_by_its_owner(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        self.assertTrue(self.storage.claim_import(url, "current-owner"))
        self.storage.release_claim(url, "old-owner")
        self.assertFalse(self.storage.claim_import(url, "other"))
        self.storage.release_claim(url, "current-owner")
        self.assertTrue(self.storage.claim_import(url, "other"))

    def test_logs_safe_bounded_errors_and_stats(self):
        self.storage.log_import_event(
            user="alice",
            url="https://www.youtube.com/watch?v=abcdefghijk",
            status="error",
            error="x" * 2000,
        )
        recent = self.storage.get_recent_imports()
        self.assertEqual(len(recent[0]["error"]), 500)
        self.assertEqual(self.storage.get_stats()["total_imports"], 1)

    def test_job_lifecycle(self):
        job_id = self.storage.create_job(user="alice", url="https://youtube.com/watch?v=abcdefghijk")
        self.storage.update_job(job_id, status="running", phase="Captions", progress=25)
        job = self.storage.get_job(job_id)
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["progress"], 25)


if __name__ == "__main__":
    unittest.main()
