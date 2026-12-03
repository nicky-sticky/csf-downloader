# Clean Steam File (CSF) Downloader - HTTP & SSE API v1 Reference

CSF Downloader exposes a versioned REST and Server-Sent Events (SSE) API under `/api/v1` alongside the unauthenticated liveness probe `GET /health` and interactive OpenAPI documentation at `GET /docs` and `GET /redoc`.

---

## 1. Security & Authentication

When `BRIDGE_API_KEY` is configured in `.env` / environment variables, all `/api/v1/*` endpoints require authentication using constant-time comparison via any of:

- `X-API-Key: <BRIDGE_API_KEY>`
- `Authorization: Bearer <BRIDGE_API_KEY>`
- `?api_key=<BRIDGE_API_KEY>` (for browser `EventSource` SSE streams)

`GET /health` remains unauthenticated. CORS defaults to local and private-network origins (configurable via `CORS_ORIGINS`).

---

## 2. Standard Error Envelope

All `/api/v1/*` error responses (authentication, validation, conflicts, missing records, collection errors) use a uniform envelope:

```json
{
  "error": {
    "code": "job_conflict",
    "message": "A conflicting job is already running.",
    "details": {
      "conflict_job_id": "bf783917-e5ac-467f-88cc-cb521833178c",
      "category": "clean_collection",
      "lock_group": "global"
    }
  }
}
```

---

## 3. Category Scheduler, Queueing & Idempotency

Background operations share deterministic category scheduling across `local` (`MAX_CONCURRENT_JOBS=1`) and `celery` workers:

| Category | Exclusive Group | Default Behavior | Notes |
| :--- | :--- | :--- | :--- |
| `scan_and_sync`, `harvest_and_filter_manifest`, `download_and_verify_depot` | — / `download_verify` | `coalesce` | Pending requests with identical payloads reuse the queued job (`200 OK`, `"deduplicated": true`). |
| `harvest_manifest`, `filter_manifest`, `download_depot`, `verify_depot` | — / `download_verify` | `queue` | Queued FIFO behind active jobs (`202 Accepted`, `"status": "pending"`). |
| `clean_collection`, `scan` | Global-exclusive | `reject` | Returns `409 job_conflict` when busy unless `"conflict_policy": "queue"` is passed. |

- **Per-Request Override:** Supply `"conflict_policy": "queue"` or `"conflict_policy": "reject"` in operation request bodies.
- **Explicit Deduplication:** Supply header `Idempotency-Key: <token>` (max 128 chars) to coalesce against active or pending jobs (`200 OK`, `"deduplicated": true`).

---

## 4. Endpoints

### System & Events
- `GET /health` — Unauthenticated liveness probe (`status`, `app`, `version`, `api_version`).
- `GET /api/v1/system/config` — Runtime retention settings, directory paths, and queue limits (`SystemConfigResponse`).
- `GET /api/v1/events` — Global SSE stream (`job.queued`, `job.started`, `job.finished`, `collection.updated`, `credentials.updated`, `excludes.updated`) supporting `?after=` and `Last-Event-ID`.

### Collection & Retention
- `GET /api/v1/collection` — Tracked game collection map (`?app_id=`), with `ETag` (`If-None-Match` -> `304 Not Modified`).
- `POST /api/v1/collection/scan` — Synchronous local manifest/depot disk audit to rebuild `collection.json`.
- `POST /api/v1/collection/games` — Add a Steam App ID (`AddGameRequest` -> `201 Created`).
- `DELETE /api/v1/collection/games/{app_id}` — Untrack/remove or wipe (`?purge=true`, `?manifests=`, `?depots=`, `?entry=`).
- `DELETE /api/v1/collection/games/{app_id}/builds/{build_id}` — Remove or purge a specific build (`?purge=true`, `?manifests=`, `?depots=`).
- `DELETE /api/v1/collection/games/{app_id}/builds/{build_id}/artifacts` — Delete unarchived payload files (`?manifests=`, `?depots=`) while retaining collection tracking.
- `POST /api/v1/collection/games/{app_id}/archive` — Write `.archived` safeguard markers (`ArchiveRequest`: `build_id`, `manifests`, `depots`).
- `DELETE /api/v1/collection/games/{app_id}/archive` — Remove `.archived` safeguard markers (`?build_id=`, `?manifests=`, `?depots=`).

### Background Operations
All endpoints accept `TaskRequest` (or `CleanRequest` for `/clean`) plus `Idempotency-Key`, returning `202 Accepted` (new/queued) or `200 OK` (`deduplicated: true`):

- `POST /api/v1/operations/sync` — Scan disk and sync Steam PICS builds (`scan_and_sync`).
- `POST /api/v1/operations/harvest` — Harvest manifests from configured providers (`harvest_manifest`).
- `POST /api/v1/operations/filter` — Generate filtered Lua scripts (`filter_manifest`).
- `POST /api/v1/operations/harvest-filter` — Sequentially harvest and filter (`harvest_and_filter_manifest`).
- `POST /api/v1/operations/download` — Download depots via `DepotDownloaderMod` (`download_depot`).
- `POST /api/v1/operations/verify` — Verify depot integrity (`verify_depot`).
- `POST /api/v1/operations/download-verify` — Sequentially download and verify (`download_and_verify_depot`).
- `POST /api/v1/operations/clean` — Archive manifests and delete/purge builds beyond `clean_after` / `purge_after` (`clean_collection`).

### Credentials & Exclusions
- `GET` / `PUT /api/v1/credentials` — Inspect or replace `creds.json` and reload active harvesters.
- `GET` / `PUT /api/v1/excludes` — Inspect or replace depot exclusion rules in `excludes.json`.

### Jobs
- `GET /api/v1/jobs` — Paginated job list (`status`, `category`, `limit`, `offset`) returning `{ items, total, limit, offset }`.
- `DELETE /api/v1/jobs` — Clear job history (`?only_completed=true|false`).
- `GET /api/v1/jobs/{job_id}` — Fetch single `JobResource` (`lock_group`, `started_at`, `finished_at`, `error`).
- `DELETE /api/v1/jobs/{job_id}` — Delete a finished job record and disk log.
- `POST /api/v1/jobs/{job_id}/cancel` — Cancel a queued or active job.
- `GET /api/v1/jobs/{job_id}/events` — Cursor-resumable SSE stream emitting `snapshot`, `log`, `status`, and `: keepalive` heartbeats (`Last-Event-ID` / `?after=`).
- `GET /api/v1/jobs/{job_id}/log` — Return tail log lines from disk (`?limit=`).
