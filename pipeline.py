from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from config import Settings
from errors import AppError, BusyError, ExternalServiceError, InputError
from models import RecipeData
from ollama import OllamaClient
from storage import Storage
from tandoor import TandoorClient
from whisper import WhisperClient
from youtube import YouTubeClient, YouTubeURL, parse_youtube_url, pick_thumbnail


logger = logging.getLogger(__name__)
ProgressCallback = Callable[[str, int], None]


@dataclass(frozen=True)
class PreparedImport:
    source: YouTubeURL
    metadata: dict[str, Any]
    recipe: RecipeData
    transcript_source: str
    warnings: list[str]

    def safe_metadata(self) -> dict[str, Any]:
        return {
            "id": str(self.metadata.get("id") or "")[:64],
            "title": str(self.metadata.get("title") or "")[:500],
            "uploader": str(
                self.metadata.get("uploader") or self.metadata.get("channel") or ""
            )[:200],
            "description": str(self.metadata.get("description") or "")[:4000],
            "thumbnail": pick_thumbnail(self.metadata),
            "language": str(self.metadata.get("language") or "")[:80],
            "duration": self.metadata.get("duration"),
        }


@dataclass(frozen=True)
class ImportResult:
    recipe_id: int
    recipe_name: str
    recipe_url: str
    deduped: bool
    warnings: list[str]
    source_language: str = ""
    transcript_source: str = ""


class ImportPipeline:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        youtube: YouTubeClient,
        whisper: WhisperClient,
        ollama: OllamaClient,
        tandoor: TandoorClient,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.youtube = youtube
        self.whisper = whisper
        self.ollama = ollama
        self.tandoor = tandoor

    def _recipe_url(self, recipe_id: int) -> str:
        if not self.settings.tandoor_external_base:
            return ""
        return f"{self.settings.tandoor_external_base}/recipe/{recipe_id}"

    def _existing(self, source: YouTubeURL) -> ImportResult | None:
        recipe_id = self.storage.dedupe_lookup(
            source.canonical, video_id=source.video_id
        )
        if recipe_id is None:
            return None
        return ImportResult(
            recipe_id=recipe_id,
            recipe_name="Already imported",
            recipe_url=self._recipe_url(recipe_id),
            deduped=True,
            warnings=[],
        )

    def prepare_video(
        self,
        value: str | YouTubeURL,
        *,
        progress: ProgressCallback | None = None,
    ) -> PreparedImport | ImportResult:
        source = (
            value
            if isinstance(value, YouTubeURL)
            else parse_youtube_url(value, require_kind="video")
        )
        existing = self._existing(source)
        if existing:
            return existing

        if progress:
            progress("Fetching video details", 10)
        metadata = self.youtube.fetch_metadata(source)

        if progress:
            progress("Looking for captions", 25)
        captions = self.youtube.fetch_captions(source, metadata)
        caption_text = captions.text if captions else ""
        transcript = caption_text
        transcript_source = f"captions ({captions.language})" if captions and captions.language else "captions"
        warnings: list[str] = []

        if len(caption_text) < self.settings.asr_min_chars:
            if progress:
                progress("Transcribing spoken audio", 38)
            try:
                transcription = self.whisper.transcribe(source.canonical)
                if len(transcription.text) >= len(caption_text):
                    transcript = transcription.text
                    transcript_source = (
                        f"Whisper ({transcription.language})"
                        if transcription.language
                        else "Whisper"
                    )
            except ExternalServiceError as exc:
                logger.warning("Whisper fallback failed: %s", exc.detail or str(exc))
                if caption_text:
                    warnings.append("Audio transcription was unavailable; available captions were used.")
                else:
                    warnings.append("Audio transcription was unavailable; video metadata was used.")

        if len(transcript.strip()) < self.settings.minimum_transcript_chars:
            description = str(metadata.get("description") or "").strip()
            if len(description) >= self.settings.minimum_transcript_chars:
                transcript = description
                transcript_source = "video description"
                warnings.append("No usable transcript was available; extraction used the video description.")
            else:
                raise InputError(
                    "No usable captions or transcription could be obtained from this video.",
                    code="transcript_unavailable",
                )

        if progress:
            progress("Extracting multilingual recipe details", 48)
        recipe = self.ollama.extract_recipe(transcript, metadata, progress=progress)
        warnings.extend(recipe.warnings)
        return PreparedImport(
            source=source,
            metadata=metadata,
            recipe=recipe,
            transcript_source=transcript_source,
            warnings=list(dict.fromkeys(warnings)),
        )

    def create_prepared(
        self,
        prepared: PreparedImport,
        *,
        user: str,
        progress: ProgressCallback | None = None,
    ) -> ImportResult:
        existing = self._existing(prepared.source)
        if existing:
            return existing
        owner = uuid.uuid4().hex
        if not self.storage.claim_import(prepared.source.canonical, owner):
            existing = self._existing(prepared.source)
            if existing:
                return existing
            raise BusyError("This video is already being imported. Check again in a moment.")

        release_claim = True
        try:
            if progress:
                progress("Creating the recipe in Tandoor", 85)
            created = self.tandoor.create_recipe(
                prepared.recipe, prepared.source.canonical, prepared.metadata
            )
            self.storage.dedupe_store(prepared.source.canonical, created.recipe_id)
            warnings = list(dict.fromkeys([*prepared.warnings, *created.warnings]))
            result = ImportResult(
                recipe_id=created.recipe_id,
                recipe_name=created.recipe_name,
                recipe_url=self._recipe_url(created.recipe_id),
                deduped=False,
                warnings=warnings,
                source_language=prepared.recipe.source_language,
                transcript_source=prepared.transcript_source,
            )
            if progress:
                progress("Recipe created", 100)
            return result
        except AppError as exc:
            if exc.code == "tandoor_create_uncertain":
                release_claim = False
                self.storage.mark_claim_uncertain(prepared.source.canonical, owner)
            raise
        finally:
            if release_claim:
                self.storage.release_claim(prepared.source.canonical, owner)

    def import_video(
        self,
        value: str | YouTubeURL,
        *,
        user: str,
        progress: ProgressCallback | None = None,
    ) -> ImportResult:
        source = value if isinstance(value, YouTubeURL) else parse_youtube_url(value, require_kind="video")
        try:
            prepared = self.prepare_video(source, progress=progress)
            result = (
                prepared
                if isinstance(prepared, ImportResult)
                else self.create_prepared(prepared, user=user, progress=progress)
            )
            self.storage.log_import_event(
                user=user,
                url=source.canonical,
                status="ok",
                recipe_id=result.recipe_id,
                recipe_name="(deduped)" if result.deduped else result.recipe_name,
            )
            return result
        except AppError as exc:
            self.storage.log_import_event(
                user=user,
                url=source.canonical,
                status="error",
                error=exc.public_message,
            )
            raise
