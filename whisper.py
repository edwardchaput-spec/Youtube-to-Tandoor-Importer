from __future__ import annotations

from dataclasses import dataclass

import requests

from config import Settings
from errors import ExternalServiceError


@dataclass(frozen=True)
class WhisperResult:
    text: str
    language: str = ""


class WhisperClient:
    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self.settings.whisper_base_url and self.settings.whisper_api_key)

    def transcribe(self, url: str) -> WhisperResult:
        if not self.configured:
            raise ExternalServiceError(
                "Whisper",
                "No captions were available and transcription is not configured.",
                detail="WHISPER_BASE_URL or WHISPER_API_KEY missing",
                retryable=False,
            )
        try:
            response = self.session.post(
                f"{self.settings.whisper_base_url}/transcribe",
                headers={"Content-Type": "application/json", "X-API-Key": self.settings.whisper_api_key},
                json={"url": url},
                timeout=(10, self.settings.whisper_timeout),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise ExternalServiceError(
                "Whisper",
                "Transcription timed out. Please try again later.",
                detail=f"timeout after {self.settings.whisper_timeout}s",
            ) from exc
        except requests.RequestException as exc:
            raise ExternalServiceError(
                "Whisper",
                "The transcription service is temporarily unavailable.",
                detail=str(exc),
            ) from exc

        if response.status_code != 200:
            raise ExternalServiceError(
                "Whisper",
                "The transcription service could not process this video.",
                detail=f"HTTP {response.status_code}",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExternalServiceError(
                "Whisper",
                "The transcription service returned an unreadable response.",
                detail=str(exc),
            ) from exc
        if not isinstance(payload, dict):
            raise ExternalServiceError(
                "Whisper", "The transcription service returned an invalid response."
            )
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ExternalServiceError(
                "Whisper", "No speech could be transcribed from this video."
            )
        language = payload.get("lang") or payload.get("language") or ""
        return WhisperResult(
            text=text.strip()[:300000],
            language=language.strip()[:80] if isinstance(language, str) else "",
        )
