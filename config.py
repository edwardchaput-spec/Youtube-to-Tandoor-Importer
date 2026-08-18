from __future__ import annotations

import logging
import os
from dataclasses import dataclass


logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Ignoring invalid integer setting %s", name)
        return default
    return max(minimum, min(value, maximum))


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    ollama_base_url: str
    ollama_model: str
    ollama_timeout: int
    ollama_max_transcript_chars: int
    ollama_chunk_chars: int
    ollama_max_chunks: int

    tandoor_base_url: str
    tandoor_api_token: str
    tandoor_cookbook_id: str | None
    tandoor_host_header: str
    tandoor_external_base: str

    whisper_base_url: str
    whisper_api_key: str
    whisper_timeout: int
    asr_min_chars: int
    minimum_transcript_chars: int

    dedupe_db: str
    import_log_keep: int
    job_log_keep: int
    claim_stale_seconds: int

    enable_playlist_import: bool
    max_playlist_items: int
    ytdlp_yt_clients: str
    ytdlp_sub_langs: str
    ytdlp_timeout: int
    ytdlp_playlist_timeout: int

    rate_limit_per_min: int
    preview_rate_limit_per_min: int
    max_concurrent_imports: int
    max_tags: int
    output_language: str
    require_auth_user: bool
    app_version: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "").rstrip("/"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "qwen2.5:7b-instruct").strip(),
            ollama_timeout=_env_int("OLLAMA_TIMEOUT", 600, 15, 3600),
            ollama_max_transcript_chars=_env_int(
                "OLLAMA_MAX_TRANSCRIPT_CHARS", 72000, 4000, 300000
            ),
            ollama_chunk_chars=_env_int("OLLAMA_CHUNK_CHARS", 14000, 4000, 40000),
            ollama_max_chunks=_env_int("OLLAMA_MAX_CHUNKS", 6, 1, 20),
            tandoor_base_url=os.environ.get("TANDOOR_BASE_URL", "").rstrip("/"),
            tandoor_api_token=os.environ.get("TANDOOR_API_TOKEN", ""),
            tandoor_cookbook_id=(
                os.environ.get("TANDOOR_COOKBOOK_ID", "").strip() or None
            ),
            tandoor_host_header=os.environ.get("TANDOOR_HOST_HEADER", "").strip(),
            tandoor_external_base=os.environ.get(
                "TANDOOR_EXTERNAL_BASE", ""
            ).rstrip("/"),
            whisper_base_url=os.environ.get("WHISPER_BASE_URL", "").rstrip("/"),
            whisper_api_key=os.environ.get("WHISPER_API_KEY", ""),
            whisper_timeout=_env_int("WHISPER_TIMEOUT", 3600, 30, 7200),
            asr_min_chars=_env_int("ASR_MIN_CHARS", 800, 0, 10000),
            minimum_transcript_chars=_env_int(
                "MIN_TRANSCRIPT_CHARS", 120, 20, 5000
            ),
            dedupe_db=os.environ.get("DEDUPE_DB", "/data/dedupe.sqlite").strip(),
            import_log_keep=_env_int("IMPORT_LOG_KEEP", 1000, 100, 100000),
            job_log_keep=_env_int("JOB_LOG_KEEP", 250, 50, 10000),
            claim_stale_seconds=_env_int("CLAIM_STALE_SECONDS", 7200, 300, 86400),
            enable_playlist_import=_env_bool("ENABLE_PLAYLIST_IMPORT"),
            max_playlist_items=_env_int("MAX_PLAYLIST_ITEMS", 50, 1, 500),
            ytdlp_yt_clients=os.environ.get("YTDLP_YT_CLIENTS", "android").strip(),
            ytdlp_sub_langs=os.environ.get(
                "YTDLP_SUB_LANGS", "all,-live_chat"
            ).strip(),
            ytdlp_timeout=_env_int("YTDLP_TIMEOUT", 180, 15, 1800),
            ytdlp_playlist_timeout=_env_int(
                "YTDLP_PLAYLIST_TIMEOUT", 120, 15, 1800
            ),
            rate_limit_per_min=_env_int("RATE_LIMIT_PER_MIN", 5, 0, 1000),
            preview_rate_limit_per_min=_env_int(
                "PREVIEW_RATE_LIMIT_PER_MIN", 20, 0, 2000
            ),
            max_concurrent_imports=_env_int(
                "MAX_CONCURRENT_IMPORTS", 2, 1, 32
            ),
            max_tags=_env_int("MAX_RECIPE_TAGS", 12, 1, 50),
            output_language=os.environ.get("RECIPE_OUTPUT_LANGUAGE", "English").strip()
            or "English",
            require_auth_user=_env_bool("REQUIRE_AUTH_USER", False),
            app_version=os.environ.get("APP_VERSION", "dev").strip() or "dev",
        )

    def readiness(self) -> dict[str, bool]:
        return {
            "ollama_configured": bool(self.ollama_base_url and self.ollama_model),
            "whisper_configured": bool(
                self.whisper_base_url and self.whisper_api_key
            ),
            "tandoor_configured": bool(
                self.tandoor_base_url and self.tandoor_api_token
            ),
            "tandoor_external_configured": bool(self.tandoor_external_base),
            "database_configured": bool(self.dedupe_db),
        }
