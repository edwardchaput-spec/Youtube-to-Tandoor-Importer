from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from config import Settings


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Storage:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.path = settings.dedupe_db
        self._initialize_lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        parent = Path(self.path).expanduser().parent
        if str(parent) not in {"", "."}:
            parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        if self._initialized:
            return
        with self._initialize_lock:
            if self._initialized:
                return
            with self._connect() as connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS imports (
                      source_url TEXT PRIMARY KEY,
                      recipe_id INTEGER,
                      created_at TEXT DEFAULT (datetime('now'))
                    );

                    CREATE TABLE IF NOT EXISTS import_log (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ts TEXT NOT NULL,
                      user TEXT,
                      url TEXT NOT NULL,
                      recipe_id INTEGER,
                      recipe_name TEXT,
                      status TEXT NOT NULL,
                      error TEXT
                    );

                    CREATE INDEX IF NOT EXISTS idx_import_log_id ON import_log(id);

                    CREATE TABLE IF NOT EXISTS import_claims (
                      source_url TEXT PRIMARY KEY,
                      owner TEXT NOT NULL,
                      claimed_at TEXT NOT NULL,
                      state TEXT NOT NULL DEFAULT 'active'
                    );

                    CREATE TABLE IF NOT EXISTS import_jobs (
                      id TEXT PRIMARY KEY,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL,
                      user TEXT NOT NULL,
                      url TEXT NOT NULL,
                      status TEXT NOT NULL,
                      phase TEXT NOT NULL,
                      progress INTEGER NOT NULL DEFAULT 0,
                      recipe_id INTEGER,
                      recipe_name TEXT,
                      recipe_url TEXT,
                      error TEXT,
                      error_code TEXT,
                      retryable INTEGER NOT NULL DEFAULT 0,
                      transcript_source TEXT,
                      source_language TEXT,
                      draft_json TEXT,
                      metadata_json TEXT,
                      warnings_json TEXT
                    );

                    CREATE INDEX IF NOT EXISTS idx_import_jobs_created_at
                      ON import_jobs(created_at);
                    """
                )
                connection.execute(
                    """
                    UPDATE import_jobs
                    SET status = 'error', phase = 'Interrupted by service restart',
                        error = 'The service restarted before this operation finished.',
                        error_code = 'interrupted', retryable = 1, updated_at = ?
                    WHERE status IN ('queued', 'running', 'saving')
                    """,
                    (_utc_now(),),
                )
                connection.commit()
            self._initialized = True

    def check(self) -> bool:
        self.initialize()
        with self._connect() as connection:
            connection.execute("SELECT 1").fetchone()
        return True

    @staticmethod
    def _video_match(video_id: str) -> tuple[str, str, str]:
        return (
            f"%youtube.com/watch%v={video_id}%",
            f"%youtu.be/{video_id}%",
            f"%youtube.com/shorts/{video_id}%",
        )

    def dedupe_lookup(self, source_url: str, *, video_id: str = "") -> int | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT recipe_id FROM imports WHERE source_url = ?", (source_url,)
            ).fetchone()
            if not row and video_id:
                row = connection.execute(
                    """
                    SELECT recipe_id FROM imports
                    WHERE source_url LIKE ? OR source_url LIKE ? OR source_url LIKE ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    self._video_match(video_id),
                ).fetchone()
        return int(row[0]) if row and row[0] is not None else None

    def dedupe_store(self, source_url: str, recipe_id: int) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO imports (source_url, recipe_id) VALUES (?, ?)",
                (source_url, int(recipe_id)),
            )
            connection.commit()

    def dedupe_delete(self, source_url: str, *, video_id: str = "") -> int:
        self.initialize()
        with self._connect() as connection:
            if video_id:
                cursor = connection.execute(
                    """
                    DELETE FROM imports
                    WHERE source_url = ? OR source_url LIKE ? OR source_url LIKE ? OR source_url LIKE ?
                    """,
                    (source_url, *self._video_match(video_id)),
                )
            else:
                cursor = connection.execute(
                    "DELETE FROM imports WHERE source_url = ?", (source_url,)
                )
            connection.commit()
            return int(cursor.rowcount)

    def claim_import(self, source_url: str, owner: str) -> bool:
        self.initialize()
        cutoff = (
            dt.datetime.now(dt.timezone.utc)
            - dt.timedelta(seconds=self.settings.claim_stale_seconds)
        ).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self._connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "DELETE FROM import_claims WHERE claimed_at < ?", (cutoff,)
                )
                connection.execute(
                    """
                    INSERT INTO import_claims (source_url, owner, claimed_at, state)
                    VALUES (?, ?, ?, 'active')
                    """,
                    (source_url, owner, _utc_now()),
                )
                connection.commit()
                return True
            except sqlite3.IntegrityError:
                connection.rollback()
                return False

    def mark_claim_uncertain(self, source_url: str, owner: str) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE import_claims SET state = 'uncertain'
                WHERE source_url = ? AND owner = ?
                """,
                (source_url, owner),
            )
            connection.commit()

    def release_claim(self, source_url: str, owner: str) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM import_claims WHERE source_url = ? AND owner = ?",
                (source_url, owner),
            )
            connection.commit()

    def log_import_event(
        self,
        *,
        user: str,
        url: str,
        status: str,
        recipe_id: int | None = None,
        recipe_name: str | None = None,
        error: str | None = None,
    ) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO import_log
                  (ts, user, url, recipe_id, recipe_name, status, error)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _utc_now(),
                    user[:64],
                    url[:2048],
                    recipe_id,
                    (recipe_name or "")[:256] or None,
                    status[:32],
                    (error or "")[:500] or None,
                ),
            )
            connection.execute(
                """
                DELETE FROM import_log
                WHERE id NOT IN (
                  SELECT id FROM import_log ORDER BY id DESC LIMIT ?
                )
                """,
                (self.settings.import_log_keep,),
            )
            connection.commit()

    def get_recent_imports(self, limit: int = 10) -> list[dict[str, Any]]:
        self.initialize()
        bounded = max(1, min(int(limit or 10), 50))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, ts, user, url, recipe_id, recipe_name, status, error
                FROM import_log ORDER BY id DESC LIMIT ?
                """,
                (bounded,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_stats(self) -> dict[str, Any]:
        self.initialize()
        now = dt.datetime.now(dt.timezone.utc)
        today = now.date().isoformat() + "T00:00:00Z"
        since_7d = (now - dt.timedelta(days=7)).replace(microsecond=0).isoformat().replace(
            "+00:00", "Z"
        )
        with self._connect() as connection:
            total = int(connection.execute("SELECT COUNT(*) FROM import_log").fetchone()[0])
            today_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM import_log WHERE ts >= ?", (today,)
                ).fetchone()[0]
            )
            users = int(
                connection.execute(
                    "SELECT COUNT(DISTINCT user) FROM import_log WHERE ts >= ?", (since_7d,)
                ).fetchone()[0]
            )
            total_7d = int(
                connection.execute(
                    "SELECT COUNT(*) FROM import_log WHERE ts >= ?", (since_7d,)
                ).fetchone()[0]
            )
            ok_7d = int(
                connection.execute(
                    "SELECT COUNT(*) FROM import_log WHERE ts >= ? AND status = 'ok'",
                    (since_7d,),
                ).fetchone()[0]
            )
        return {
            "total_imports": total,
            "imports_today": today_count,
            "unique_users_7d": users,
            "success_rate_7d": (ok_7d / total_7d) if total_7d else None,
            "rate_limit_per_min": self.settings.rate_limit_per_min,
            "max_concurrent_imports": self.settings.max_concurrent_imports,
        }

    def create_job(self, *, user: str, url: str) -> str:
        self.initialize()
        job_id = uuid.uuid4().hex
        now = _utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO import_jobs
                  (id, created_at, updated_at, user, url, status, phase, progress)
                VALUES (?, ?, ?, ?, ?, 'queued', 'Waiting to start', 0)
                """,
                (job_id, now, now, user[:64], url[:2048]),
            )
            connection.execute(
                """
                DELETE FROM import_jobs
                WHERE id NOT IN (
                  SELECT id FROM import_jobs ORDER BY created_at DESC LIMIT ?
                )
                """,
                (self.settings.job_log_keep,),
            )
            connection.commit()
        return job_id

    def update_job(self, job_id: str, **values: Any) -> None:
        self.initialize()
        allowed = {
            "status",
            "phase",
            "progress",
            "recipe_id",
            "recipe_name",
            "recipe_url",
            "error",
            "error_code",
            "retryable",
            "transcript_source",
            "source_language",
            "draft_json",
            "metadata_json",
            "warnings_json",
        }
        filtered = {key: value for key, value in values.items() if key in allowed}
        if not filtered:
            return
        filtered["updated_at"] = _utc_now()
        assignments = ", ".join(f"{key} = ?" for key in filtered)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE import_jobs SET {assignments} WHERE id = ?",
                (*filtered.values(), job_id),
            )
            connection.commit()

    def transition_job(self, job_id: str, from_status: str, to_status: str) -> bool:
        self.initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE import_jobs SET status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (to_status, _utc_now(), job_id, from_status),
            )
            connection.commit()
            return cursor.rowcount == 1

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM import_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def encode_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def decode_json(value: str | None, default: Any) -> Any:
        if not value:
            return default
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
