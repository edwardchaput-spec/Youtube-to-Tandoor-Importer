from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from config import Settings
from errors import ExternalServiceError, InputError


logger = logging.getLogger(__name__)

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_TAG_RE = re.compile(r"<[^>]+>")
_TIMESTAMP_TAG_RE = re.compile(r"<\d{2}:\d{2}:\d{2}\.\d{3}>")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "youtu.be",
    "www.youtu.be",
}


@dataclass(frozen=True)
class YouTubeURL:
    canonical: str
    kind: str
    video_id: str = ""
    playlist_id: str = ""


@dataclass(frozen=True)
class CaptionResult:
    text: str
    language: str = ""


def parse_youtube_url(raw_url: str, *, require_kind: str | None = None) -> YouTubeURL:
    value = (raw_url or "").strip()
    if not value:
        raise InputError("Paste a YouTube video or playlist URL first.")
    if len(value) > 2048:
        raise InputError("The YouTube URL is too long.")
    if "://" not in value:
        value = "https://" + value.lstrip("/")

    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() not in {"http", "https"} or host not in _YOUTUBE_HOSTS:
        raise InputError("Only standard YouTube video and playlist URLs are supported.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise InputError("The YouTube URL contains an invalid port.") from exc
    if parsed.username or parsed.password or port not in (None, 80, 443):
        raise InputError("The YouTube URL contains unsupported connection details.")

    query = parse_qs(parsed.query)
    video_id = ""
    playlist_id = (query.get("list") or [""])[0].strip()
    path_parts = [part for part in parsed.path.split("/") if part]

    if host.endswith("youtu.be") and path_parts:
        video_id = path_parts[0]
    elif parsed.path.rstrip("/") == "/watch":
        video_id = (query.get("v") or [""])[0].strip()
    elif path_parts and path_parts[0] in {"shorts", "live", "embed"}:
        if len(path_parts) > 1:
            video_id = path_parts[1]

    if require_kind == "playlist" and playlist_id:
        if not _PLAYLIST_ID_RE.fullmatch(playlist_id):
            raise InputError("The YouTube playlist ID is not valid.")
        result = YouTubeURL(
            canonical=f"https://www.youtube.com/playlist?list={playlist_id}",
            kind="playlist",
            playlist_id=playlist_id,
        )
    elif video_id:
        if not _VIDEO_ID_RE.fullmatch(video_id):
            raise InputError("The YouTube video ID is not valid.")
        result = YouTubeURL(
            canonical=f"https://www.youtube.com/watch?v={video_id}",
            kind="video",
            video_id=video_id,
        )
    elif playlist_id:
        if not _PLAYLIST_ID_RE.fullmatch(playlist_id):
            raise InputError("The YouTube playlist ID is not valid.")
        result = YouTubeURL(
            canonical=f"https://www.youtube.com/playlist?list={playlist_id}",
            kind="playlist",
            playlist_id=playlist_id,
        )
    else:
        raise InputError("That URL does not identify a YouTube video or playlist.")

    if require_kind and result.kind != require_kind:
        label = "video" if require_kind == "video" else "playlist"
        raise InputError(f"Paste a YouTube {label} URL for this action.")
    return result


def clean_vtt(vtt: str) -> str:
    lines: list[str] = []
    in_note = False
    for raw in (vtt or "").splitlines():
        line = raw.strip()
        if line.startswith(("NOTE", "STYLE", "REGION")):
            in_note = True
            continue
        if in_note:
            if not line:
                in_note = False
            continue
        if not line or line == "WEBVTT" or "-->" in line or line.isdigit():
            continue
        if line.startswith(("Kind:", "Language:")):
            continue
        line = _TIMESTAMP_TAG_RE.sub("", line)
        line = _TAG_RE.sub("", line)
        line = " ".join(html.unescape(line).split())
        if not line:
            continue
        if lines and line == lines[-1]:
            continue
        if lines and line.startswith(lines[-1]) and len(line) > len(lines[-1]):
            lines[-1] = line
            continue
        if lines and lines[-1].startswith(line):
            continue
        lines.append(line)
    return "\n".join(lines)


def pick_thumbnail(meta: dict[str, Any]) -> str:
    thumbnail = meta.get("thumbnail")
    if isinstance(thumbnail, str) and thumbnail.startswith(("https://", "http://")):
        return thumbnail
    best_url = ""
    best_width = -1
    for item in meta.get("thumbnails") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        width = item.get("width") or 0
        if isinstance(url, str) and url.startswith(("https://", "http://")) and width > best_width:
            best_url = url
            best_width = width
    return best_url


def choose_caption_language(meta: dict[str, Any]) -> str:
    manual = meta.get("subtitles") if isinstance(meta.get("subtitles"), dict) else {}
    automatic = (
        meta.get("automatic_captions")
        if isinstance(meta.get("automatic_captions"), dict)
        else {}
    )
    preferred = [
        str(meta.get("language") or "").strip(),
        str(meta.get("language_code") or "").strip(),
    ]

    for source in (manual, automatic):
        for language in preferred:
            if language and language in source:
                return language
            prefix = language.split("-", 1)[0]
            match = next((key for key in source if key.split("-", 1)[0] == prefix), "")
            if match:
                return match

    for language, formats in automatic.items():
        if language == "live_chat":
            continue
        names = [
            str(item.get("name") or "")
            for item in formats
            if isinstance(item, dict)
        ] if isinstance(formats, list) else []
        if language.endswith("-orig") or any("original" in name.casefold() for name in names):
            return language

    manual_candidates = sorted(key for key in manual if key != "live_chat")
    if manual_candidates:
        return manual_candidates[0]
    for language in ("en", "en-US", "en-GB"):
        if language in automatic:
            return language
    return ""


class YouTubeClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _base_args(self) -> list[str]:
        return [
            "--ignore-config",
            "--ignore-no-formats-error",
            "--extractor-args",
            f"youtube:player_client={self.settings.ytdlp_yt_clients}",
        ]

    def _run(self, args: list[str], *, timeout: int, operation: str) -> str:
        try:
            completed = subprocess.run(
                ["yt-dlp", *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ExternalServiceError(
                "YouTube",
                "The YouTube extractor is not installed.",
                detail=str(exc),
                retryable=False,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ExternalServiceError(
                "YouTube",
                f"YouTube {operation} timed out. Please try again.",
                detail=f"timeout after {timeout}s",
            ) from exc

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:1000]
            raise ExternalServiceError(
                "YouTube",
                f"YouTube {operation} failed. The video may be private, restricted, or unavailable.",
                detail=detail,
            )
        return (completed.stdout or "").strip()

    def fetch_metadata(self, url: YouTubeURL) -> dict[str, Any]:
        output = self._run(
            ["-J", "--skip-download", "--no-playlist", *self._base_args(), url.canonical],
            timeout=self.settings.ytdlp_timeout,
            operation="metadata lookup",
        )
        try:
            payload = json.loads(output)
        except json.JSONDecodeError as exc:
            raise ExternalServiceError(
                "YouTube",
                "YouTube returned unreadable metadata. Please try again.",
                detail=str(exc),
            ) from exc
        if not isinstance(payload, dict) or not payload.get("id"):
            raise ExternalServiceError(
                "YouTube", "YouTube did not return metadata for this video."
            )
        return payload

    def fetch_captions(self, url: YouTubeURL, meta: dict[str, Any]) -> CaptionResult | None:
        selected = choose_caption_language(meta)
        configured = self.settings.ytdlp_sub_langs
        if configured == "all,-live_chat" and not selected:
            return None
        sub_languages = selected if configured == "all,-live_chat" else configured
        if not sub_languages:
            return None

        with tempfile.TemporaryDirectory(prefix="yt-captions-") as directory:
            args = [
                "--skip-download",
                "--no-playlist",
                "--write-auto-subs",
                "--write-subs",
                "--sub-langs",
                sub_languages,
                "--sub-format",
                "vtt",
                "-o",
                str(Path(directory) / "video.%(ext)s"),
                *self._base_args(),
                url.canonical,
            ]
            try:
                self._run(
                    args,
                    timeout=self.settings.ytdlp_timeout,
                    operation="caption extraction",
                )
            except ExternalServiceError as exc:
                logger.info("Caption extraction unavailable: %s", exc.detail or exc)
                return None

            candidates = sorted(Path(directory).glob("*.vtt"))
            if not candidates:
                return None
            preferred = next(
                (item for item in candidates if selected and f".{selected}." in item.name),
                candidates[0],
            )
            text = clean_vtt(preferred.read_text(encoding="utf-8", errors="ignore"))
            return CaptionResult(text=text, language=selected) if text else None

    def fetch_playlist_urls(self, url: YouTubeURL) -> list[YouTubeURL]:
        output = self._run(
            ["-J", "--flat-playlist", "--skip-download", *self._base_args(), url.canonical],
            timeout=self.settings.ytdlp_playlist_timeout,
            operation="playlist lookup",
        )
        try:
            payload = json.loads(output)
        except json.JSONDecodeError as exc:
            raise ExternalServiceError(
                "YouTube", "YouTube returned an unreadable playlist.", detail=str(exc)
            ) from exc
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise InputError("No videos were found in that YouTube playlist.")
        if len(entries) > self.settings.max_playlist_items:
            raise InputError(
                f"This playlist has {len(entries)} videos; the configured limit is "
                f"{self.settings.max_playlist_items}."
            )
        result: list[YouTubeURL] = []
        seen: set[str] = set()
        for entry in entries:
            video_id = entry.get("id") if isinstance(entry, dict) else ""
            if isinstance(video_id, str) and _VIDEO_ID_RE.fullmatch(video_id):
                item = parse_youtube_url(f"https://www.youtube.com/watch?v={video_id}")
                if item.canonical not in seen:
                    seen.add(item.canonical)
                    result.append(item)
        if not result:
            raise InputError("No importable videos were found in that playlist.")
        return result
