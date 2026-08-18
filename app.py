from __future__ import annotations

import base64
import html
import json
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from config import Settings
from errors import AppError, BusyError, InputError
from models import RecipeData
from ollama import OllamaClient
from pipeline import ImportPipeline, ImportResult, PreparedImport
from storage import Storage
from tandoor import TandoorClient
from whisper import WhisperClient
from youtube import YouTubeClient, parse_youtube_url, pick_thumbnail


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("yt_tandoor_importer")

settings = Settings.from_env()
storage = Storage(settings)
youtube_client = YouTubeClient(settings)
whisper_client = WhisperClient(settings)
ollama_client = OllamaClient(settings)
tandoor_client = TandoorClient(settings)
pipeline = ImportPipeline(
    settings,
    storage,
    youtube_client,
    whisper_client,
    ollama_client,
    tandoor_client,
)

templates = Jinja2Templates(directory="templates")
_import_semaphore = threading.BoundedSemaphore(settings.max_concurrent_imports)
_preview_semaphore = threading.BoundedSemaphore(max(2, settings.max_concurrent_imports * 2))


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, category: str, user: str, limit: int) -> None:
        if limit <= 0:
            return
        now = time.monotonic()
        cutoff = now - 60
        key = (category, user)
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= limit:
                raise AppError(
                    f"Rate limit reached: maximum {limit} {category} requests per minute.",
                    code="rate_limited",
                    status_code=429,
                    retryable=True,
                )
            hits.append(now)
            if len(self._hits) > 2000:
                stale = [
                    item
                    for item, values in self._hits.items()
                    if not values or values[-1] < cutoff
                ]
                for item in stale[:1000]:
                    self._hits.pop(item, None)
                while len(self._hits) > 2000:
                    self._hits.pop(next(iter(self._hits)))


rate_limiter = RateLimiter()


@asynccontextmanager
async def lifespan(_: FastAPI):
    storage.initialize()
    yield


app = FastAPI(
    title="YouTube to Tandoor Importer",
    version=settings.app_version,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory="static"), name="static")


def auth_user(request: Request) -> str:
    forwarded = (request.headers.get("x-auth-user") or "").strip()
    if forwarded:
        clean = "".join(char for char in forwarded if char.isprintable())
        return clean[:64] or "unknown"
    authorization = request.headers.get("authorization") or ""
    if authorization.lower().startswith("basic "):
        try:
            token = authorization.split(" ", 1)[1]
            decoded = base64.b64decode(token, validate=True).decode("utf-8", "ignore")
            username = decoded.split(":", 1)[0].strip()
            return username[:64] or "unknown"
        except (ValueError, UnicodeError):
            pass
    return "unknown"


def require_user(request: Request, *, always: bool = False) -> str:
    user = auth_user(request)
    if user == "unknown" and (always or settings.require_auth_user):
        raise AppError(
            "Authentication is required for this action.",
            code="authentication_required",
            status_code=401,
        )
    return user


def enforce_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    parsed = urlsplit(origin)
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
    expected_host = forwarded_host or request.headers.get("host", "")
    if parsed.scheme not in {"http", "https"} or parsed.netloc.casefold() != expected_host.casefold():
        raise AppError(
            "This request was rejected by the same-origin policy.",
            code="origin_rejected",
            status_code=403,
        )


def acquire_import_slot() -> None:
    if not _import_semaphore.acquire(timeout=1):
        raise BusyError(
            f"The importer is busy ({settings.max_concurrent_imports} imports are active). "
            "Try again in a moment."
        )


def result_payload(result: ImportResult) -> dict[str, Any]:
    return {
        "ok": True,
        "deduped": result.deduped,
        "recipe_id": result.recipe_id,
        "recipe_name": result.recipe_name,
        "recipe_url": result.recipe_url,
        "warnings": result.warnings,
        "source_language": result.source_language,
        "transcript_source": result.transcript_source,
    }


def safe_log_event(**values: Any) -> None:
    try:
        storage.log_import_event(**values)
    except Exception:
        logger.exception("Could not write an import event")


def _job_error(job_id: str, user: str, url: str, error: Exception) -> None:
    if isinstance(error, AppError):
        public_message = error.public_message
        code = error.code
        retryable = error.retryable
        detail = error.detail
    else:
        public_message = "The import failed unexpectedly. Please try again."
        code = "internal_error"
        retryable = True
        detail = str(error)
    logger.error("Job %s failed [%s]: %s", job_id, code, detail or public_message)
    storage.update_job(
        job_id,
        status="error",
        phase="Import failed",
        error=public_message,
        error_code=code,
        retryable=int(retryable),
    )
    safe_log_event(user=user, url=url, status="error", error=public_message)


def _prepare_job(job_id: str, user: str, source_url: str) -> None:
    def progress(phase: str, value: int) -> None:
        storage.update_job(job_id, status="running", phase=phase, progress=value)

    try:
        progress("Starting import", 3)
        prepared = pipeline.prepare_video(source_url, progress=progress)
        if isinstance(prepared, ImportResult):
            safe_log_event(
                user=user,
                url=source_url,
                status="ok",
                recipe_id=prepared.recipe_id,
                recipe_name="(deduped)",
            )
            storage.update_job(
                job_id,
                status="success",
                phase="Already imported",
                progress=100,
                recipe_id=prepared.recipe_id,
                recipe_name=prepared.recipe_name,
                recipe_url=prepared.recipe_url,
                warnings_json=storage.encode_json(prepared.warnings),
            )
            return
        storage.update_job(
            job_id,
            status="awaiting_review",
            phase="Ready for your review",
            progress=78,
            transcript_source=prepared.transcript_source,
            source_language=prepared.recipe.source_language,
            draft_json=storage.encode_json(prepared.recipe.as_dict()),
            metadata_json=storage.encode_json(prepared.safe_metadata()),
            warnings_json=storage.encode_json(prepared.warnings),
        )
    except Exception as exc:
        _job_error(job_id, user, source_url, exc)
    finally:
        _import_semaphore.release()


def _save_job(job_id: str, user: str, prepared: PreparedImport) -> None:
    def progress(phase: str, value: int) -> None:
        storage.update_job(job_id, status="saving", phase=phase, progress=value)

    try:
        result = pipeline.create_prepared(prepared, user=user, progress=progress)
        safe_log_event(
            user=user,
            url=prepared.source.canonical,
            status="ok",
            recipe_id=result.recipe_id,
            recipe_name="(deduped)" if result.deduped else result.recipe_name,
        )
        storage.update_job(
            job_id,
            status="success",
            phase="Recipe created",
            progress=100,
            recipe_id=result.recipe_id,
            recipe_name=result.recipe_name,
            recipe_url=result.recipe_url,
            warnings_json=storage.encode_json(result.warnings),
        )
    except Exception as exc:
        _job_error(job_id, user, prepared.source.canonical, exc)
    finally:
        _import_semaphore.release()


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": job["id"],
        "status": job["status"],
        "phase": job["phase"],
        "progress": job["progress"],
        "url": job["url"],
        "recipe_id": job.get("recipe_id"),
        "recipe_name": job.get("recipe_name"),
        "recipe_url": job.get("recipe_url"),
        "error": job.get("error"),
        "error_code": job.get("error_code"),
        "retryable": bool(job.get("retryable")),
        "transcript_source": job.get("transcript_source"),
        "source_language": job.get("source_language"),
        "warnings": storage.decode_json(job.get("warnings_json"), []),
    }
    if job["status"] == "awaiting_review":
        result["draft"] = storage.decode_json(job.get("draft_json"), {})
    return result


@app.middleware("http")
async def security_headers(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex[:12]
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' https://*.ytimg.com https://*.ggpht.com data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path.startswith(("/api/", "/ui", "/import", "/dedupe")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(
        {
            "ok": False,
            "error": exc.public_message,
            "code": exc.code,
            "retryable": exc.retryable,
            "request_id": getattr(request.state, "request_id", ""),
        },
        status_code=exc.status_code,
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", "")
    logger.exception("Unhandled request error request_id=%s", request_id)
    return JSONResponse(
        {
            "ok": False,
            "error": "The request failed unexpectedly. Please try again.",
            "code": "internal_error",
            "retryable": True,
            "request_id": request_id,
        },
        status_code=500,
    )


@app.get("/health")
def health():
    return {"ok": True, "version": settings.app_version}


@app.get("/ready")
def ready():
    checks = settings.readiness()
    try:
        checks["database_ready"] = storage.check()
    except Exception:
        logger.exception("Database readiness check failed")
        checks["database_ready"] = False
    required = (
        checks["ollama_configured"]
        and checks["tandoor_configured"]
        and checks["tandoor_external_configured"]
        and checks["database_ready"]
    )
    return JSONResponse({"ok": required, "checks": checks}, status_code=200 if required else 503)


@app.get("/", response_class=HTMLResponse)
@app.get("/ui", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "tandoor_base": settings.tandoor_external_base,
            "version": settings.app_version,
            "playlist_enabled": settings.enable_playlist_import,
        },
    )


@app.get("/version")
def version():
    return {"version": settings.app_version}


@app.get("/api/me")
def api_me(request: Request):
    return {"user": auth_user(request)}


@app.get("/api/stats")
def api_stats():
    return storage.get_stats()


@app.get("/api/recent")
def api_recent(limit: int = 10):
    return storage.get_recent_imports(limit)


@app.post("/api/preview")
def api_preview(request: Request, url: str = Form(...)):
    enforce_same_origin(request)
    user = require_user(request)
    rate_limiter.check("preview", user, settings.preview_rate_limit_per_min)
    source = parse_youtube_url(url, require_kind="video")
    if not _preview_semaphore.acquire(timeout=1):
        raise BusyError("Video preview is busy. Try again in a moment.")
    try:
        metadata = youtube_client.fetch_metadata(source)
    finally:
        _preview_semaphore.release()
    duration = None
    raw_duration = metadata.get("duration")
    if isinstance(raw_duration, (int, float)) and raw_duration >= 0:
        minutes, seconds = divmod(int(raw_duration), 60)
        hours, minutes = divmod(minutes, 60)
        duration = f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    return {
        "ok": True,
        "url": source.canonical,
        "title": str(metadata.get("title") or "")[:500],
        "uploader": str(metadata.get("uploader") or metadata.get("channel") or "")[:200],
        "thumbnail": pick_thumbnail(metadata),
        "duration": duration,
        "language": str(metadata.get("language") or "")[:80],
    }


@app.post("/api/imports", status_code=202)
def start_review_import(
    request: Request,
    background_tasks: BackgroundTasks,
    url: str = Form(...),
):
    enforce_same_origin(request)
    user = require_user(request)
    rate_limiter.check("import", user, settings.rate_limit_per_min)
    source = parse_youtube_url(url, require_kind="video")
    acquire_import_slot()
    try:
        job_id = storage.create_job(user=user, url=source.canonical)
        background_tasks.add_task(_prepare_job, job_id, user, source.canonical)
    except Exception:
        _import_semaphore.release()
        raise
    return {"ok": True, "job_id": job_id, "status_url": f"/api/jobs/{job_id}"}


@app.get("/api/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    user = require_user(request)
    job = storage.get_job(job_id)
    if not job or job["user"] != user:
        raise AppError("Import job not found.", code="not_found", status_code=404)
    return {"ok": True, "job": _public_job(job)}


@app.post("/api/jobs/{job_id}/confirm", status_code=202)
async def confirm_job(request: Request, background_tasks: BackgroundTasks, job_id: str):
    enforce_same_origin(request)
    user = require_user(request)
    job = storage.get_job(job_id)
    if not job or job["user"] != user:
        raise AppError("Import job not found.", code="not_found", status_code=404)
    if job["status"] != "awaiting_review":
        raise InputError("This import is not waiting for review.", code="invalid_job_state")
    try:
        content_length = int(request.headers.get("content-length") or 0)
    except ValueError:
        content_length = 0
    if content_length > 100_000:
        raise InputError("The reviewed recipe is too large.")
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise InputError("The reviewed recipe data is not valid JSON.") from exc
    recipe_payload = payload.get("recipe") if isinstance(payload, dict) else None
    recipe = RecipeData.from_model_payload(
        recipe_payload,
        fallback_title="Imported recipe",
        max_tags=settings.max_tags,
    )
    metadata = storage.decode_json(job.get("metadata_json"), {})
    source = parse_youtube_url(job["url"], require_kind="video")
    prepared = PreparedImport(
        source=source,
        metadata=metadata,
        recipe=recipe,
        transcript_source=job.get("transcript_source") or "",
        warnings=storage.decode_json(job.get("warnings_json"), []),
    )
    acquire_import_slot()
    if not storage.transition_job(job_id, "awaiting_review", "saving"):
        _import_semaphore.release()
        raise InputError("This import has already been confirmed.", code="invalid_job_state")
    storage.update_job(job_id, phase="Saving reviewed recipe", progress=82)
    background_tasks.add_task(_save_job, job_id, user, prepared)
    return {"ok": True, "job_id": job_id, "status_url": f"/api/jobs/{job_id}"}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    enforce_same_origin(request)
    user = require_user(request)
    job = storage.get_job(job_id)
    if not job or job["user"] != user:
        raise AppError("Import job not found.", code="not_found", status_code=404)
    if not storage.transition_job(job_id, "awaiting_review", "cancelled"):
        raise InputError("Only a draft waiting for review can be cancelled.")
    storage.update_job(job_id, phase="Cancelled", progress=0, draft_json=None, metadata_json=None)
    safe_log_event(user=user, url=job["url"], status="cancelled")
    return {"ok": True}


@app.post("/ui/import")
def ui_import(request: Request, url: str = Form(...)):
    enforce_same_origin(request)
    user = require_user(request)
    rate_limiter.check("import", user, settings.rate_limit_per_min)
    source = parse_youtube_url(url, require_kind="video")
    acquire_import_slot()
    try:
        return result_payload(pipeline.import_video(source, user=user))
    finally:
        _import_semaphore.release()


@app.post("/import", response_class=HTMLResponse)
def import_video(request: Request, url: str = Form(...)):
    try:
        enforce_same_origin(request)
        user = require_user(request)
        rate_limiter.check("import", user, settings.rate_limit_per_min)
        source = parse_youtube_url(url, require_kind="video")
        acquire_import_slot()
        try:
            result = pipeline.import_video(source, user=user)
        finally:
            _import_semaphore.release()
        title = "Already imported" if result.deduped else "Imported"
        link = (
            f'<p><a href="{html.escape(result.recipe_url, quote=True)}">Open in Tandoor</a></p>'
            if result.recipe_url
            else ""
        )
        return HTMLResponse(
            f"<h2>{html.escape(title)}</h2><p>{html.escape(result.recipe_name)}</p>{link}"
        )
    except AppError as exc:
        return HTMLResponse(
            f"<h2>Import failed</h2><p>{html.escape(exc.public_message)}</p>",
            status_code=exc.status_code,
        )


@app.post("/import_playlist")
def import_playlist(request: Request, url: str = Form(...)):
    enforce_same_origin(request)
    if not settings.enable_playlist_import:
        raise AppError("Playlist import is disabled.", code="playlist_disabled", status_code=403)
    user = require_user(request)
    rate_limiter.check("import", user, settings.rate_limit_per_min)
    source = parse_youtube_url(url, require_kind="playlist")
    acquire_import_slot()
    try:
        videos = youtube_client.fetch_playlist_urls(source)
        imported: list[dict[str, Any]] = []
        skipped: list[str] = []
        failed: list[dict[str, str]] = []
        for video in videos:
            try:
                result = pipeline.import_video(video, user=user)
                if result.deduped:
                    skipped.append(video.canonical)
                else:
                    imported.append({"url": video.canonical, "recipe_id": result.recipe_id})
            except AppError as exc:
                failed.append({"url": video.canonical, "error": exc.public_message})
        return {
            "ok": not failed,
            "imported": imported,
            "skipped": skipped,
            "failed": failed,
            "count_total": len(videos),
        }
    finally:
        _import_semaphore.release()


@app.post("/dedupe/delete")
def api_dedupe_delete(request: Request, url: str = Form(...)):
    enforce_same_origin(request)
    require_user(request, always=True)
    source = parse_youtube_url(url, require_kind="video")
    deleted = storage.dedupe_delete(source.canonical, video_id=source.video_id)
    return {"ok": True, "deleted": deleted, "url": source.canonical}
