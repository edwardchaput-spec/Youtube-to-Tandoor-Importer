# YouTube → Tandoor Importer

A private FastAPI service that turns YouTube cooking videos into reviewed Tandoor recipes.

## Licence

Copyright © 2026 Edward Chaput de Saintonge. This project is available under
the [Edward Chaput de Saintonge Non-Commercial Use Licence](LICENSE): it may be
used, downloaded, modified, and shared for non-commercial purposes. Commercial
use requires prior written permission.

## Import flow

1. A strict parser accepts standard YouTube videos, Shorts, Live recordings, mobile links, and `youtu.be` links.
2. `yt-dlp` fetches metadata and selects a deterministic caption track, preferring the source language.
3. Whisper transcribes the audio when captions are absent or too short.
4. Ollama extracts a multilingual recipe using a JSON Schema. Source instructions are treated as untrusted content.
5. The web UI shows an editable draft with separate titles, ingredients, method, servings, and tags.
6. After confirmation, Tandoor receives the recipe, thumbnail, creator tag, and recipe tags.
7. SQLite records deduplication, jobs, recent activity, and statistics.

Legacy `/import`, `/ui/import`, and `/import_playlist` routes remain available and use the same validated pipeline. The primary UI uses the background review workflow under `/api/imports`.

## Configuration

All existing environment variable names remain supported. Inject secrets through your deployment environment and never commit them to the repository.

Required for full operation:

- `OLLAMA_BASE_URL`, `OLLAMA_MODEL`
- `TANDOOR_BASE_URL`, `TANDOOR_API_TOKEN`, `TANDOOR_EXTERNAL_BASE`
- `WHISPER_BASE_URL`, `WHISPER_API_KEY` for transcription fallback
- `DEDUPE_DB` (defaults to `/data/dedupe.sqlite`)

Existing optional settings remain supported:

- `TANDOOR_COOKBOOK_ID`, `TANDOOR_HOST_HEADER`
- `ENABLE_PLAYLIST_IMPORT`
- `ASR_MIN_CHARS`, `WHISPER_TIMEOUT`
- `YTDLP_YT_CLIENTS`, `YTDLP_SUB_LANGS`
- `RATE_LIMIT_PER_MIN`, `MAX_CONCURRENT_IMPORTS`, `IMPORT_LOG_KEEP`
- `APP_VERSION`

Additional optional safety and quality controls:

- `MIN_TRANSCRIPT_CHARS=120`
- `YTDLP_TIMEOUT=180`, `YTDLP_PLAYLIST_TIMEOUT=120`
- `MAX_PLAYLIST_ITEMS=50`
- `PREVIEW_RATE_LIMIT_PER_MIN=20`
- `OLLAMA_TIMEOUT=600`
- `OLLAMA_MAX_TRANSCRIPT_CHARS=72000`
- `OLLAMA_CHUNK_CHARS=14000`, `OLLAMA_MAX_CHUNKS=6`
- `MAX_RECIPE_TAGS=12`
- `RECIPE_OUTPUT_LANGUAGE=English`
- `JOB_LOG_KEEP=250`, `CLAIM_STALE_SECONDS=7200`
- `REQUIRE_AUTH_USER=0` (set to `1` behind a trusted proxy that strips client-supplied identity headers and reliably injects its own)

## Operations

- `GET /health` is a liveness check and does not call external services.
- `GET /ready` verifies required configuration and SQLite access without displaying secret values.
- Import jobs are persisted in SQLite. A service restart marks unfinished jobs as interrupted and safely retryable.
- A source URL claim prevents concurrent requests from creating the same recipe twice.
- An ambiguous Tandoor create timeout is reconciled by source URL; if still uncertain, the claim is retained temporarily so an immediate retry cannot duplicate the recipe.

The service relies on a trusted reverse proxy for credential validation and network isolation. The proxy must prevent direct access to the application port and replace, rather than pass through, any client-supplied `X-Auth-User` header. The application rejects cross-origin browser writes, requires an authenticated identity for dedupe deletion, returns redacted public errors, disables redirects on credential-bearing service requests, and emits request IDs for server-side correlation.

## Testing

The test suite mocks all external services. Core tests run with the Python standard library plus the runtime `requests` dependency; route tests skip automatically when FastAPI is unavailable:

```bash
PYTHONPATH=. python -m unittest discover -s tests -v
```

For route tests, install `requirements-dev.txt` in a disposable virtual environment. No tests contact YouTube, Whisper, Ollama, or Tandoor.

## Deployment

Build and restart only the importer service in your deployment. Do not delete or replace the persistent deduplication database; the new tables are additive and initialized automatically on startup.
