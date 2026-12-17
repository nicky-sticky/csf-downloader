# Clean Steam File (CSF) Downloader

[![CI](https://github.com/nicky-sticky/csf-downloader/actions/workflows/ci.yml/badge.svg)](https://github.com/nicky-sticky/csf-downloader/actions/workflows/ci.yml)
[![Python 3.11-3.13](https://img.shields.io/badge/python-3.11--3.13-blue.svg)](https://www.python.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Platform: Windows | Linux](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-0078D6.svg)](#requirements)

Downloads and maintains Clean Steam File (CSF) game depots from the CLI or web UI. Tracks Steam build updates, pulls manifests from multiple providers, downloads game files through `DepotDownloaderMod`, verifies SHA1 checksums, and optionally runs scheduled jobs in Docker.

> [!WARNING]
> **Disclaimer & Legal Notice**
> This tool is designed strictly to facilitate the manual download of game files and depots for titles that the user legally owns and has registered through Steam. The developers do not endorse, support, or condone the use of this software for piracy or any other unauthorized purposes. Use this tool responsibly and in compliance with your local laws and Steam's Terms of Service.

## What It Does

- **Steam build tracking** — Queries Steam PICS data to spot new Build IDs and inspect depot layouts.
- **Manifest harvesting** — Searches GitHub, ManifestHub, HubcapDB, and Ryuu providers and organizes manifests by game and build.
- **Depot filtering** — Narrows downloads by OS, language, architecture, DLC, and exclude rules so only needed assets are fetched.
- **Downloads and SHA1 checks** — Runs `DepotDownloaderMod` to download depot files and verify SHA1 checksum integrity.
- **Web dashboard and scheduler** — Includes a Vite/Alpine.js SPA dashboard, FastAPI REST/SSE backend (`/api/v1`), and optional Celery/Redis/PostgreSQL Docker stack for queued jobs.

---

## Requirements

**Supported platforms: Windows & Linux** (by operating mode):
- **Windows**: Supports both **Direct CLI** and **Docker Stack**.
- **Linux**: Supports **Direct CLI** (requires .NET 9.0 Runtime) and **Docker Stack**.

- [Python](https://www.python.org/) 3.11–3.13 (in `PATH`, `PYTHON`, or `.python-path`; host runtime for Direct mode and `run.bat` / `run.sh`)

### Mode Requirements

- **Direct CLI**:
  - [.NET 9.0 Runtime](https://dotnet.microsoft.com/download/dotnet/9.0) (required on Linux; Windows uses native binaries)

- **Docker Stack**:
  - Docker Engine & Docker Compose v2

- **DepotDownloaderMod (External Binaries)**: Download or build `DepotDownloaderMod` and place the binaries under `bin/`:

  ```text
  bin/
  └── DepotDownloaderMod/
      └── Release/
          └── net9.0/ (Contains DepotDownloaderMod.exe and runtime DLLs)
  ```

## Installation

### Direct CLI

Run `setup.bat` (Windows) or `./setup.sh` (Linux) from the repository root to create the local virtual environment (`env/`), install runtime dependencies, and scaffold live config files from `.dist` templates.

```powershell
setup.bat
```
*(For development tooling including pytest and ruff, use `setup.bat --dev` or `./setup.sh --dev`.)*

### Docker Stack

Run `setup.bat --config` (Windows) or `./setup.sh --config` (Linux) to copy configuration templates without installing a local Python environment.

```powershell
setup.bat --config
```

### Configuration Templates

| Template | Live File | Purpose |
| :--- | :--- | :--- |
| `.env.dist` | `.env` | Local development environment settings and path mappings. |
| `.env.prod.dist` | `.env.prod` | Production container environment settings. |
| `config.toml.dist` | `config.toml` | Optional runtime defaults (job limits, queue sizes, paths); environment variables take precedence. |
| `creds.dist.json` | `creds.json` | Manifest provider API tokens and access keys. |
| `excludes.dist.json` | `excludes.json` | Global and build-specific depot exclusion rules. |
| `schedule.dist.json` | `schedule.json` | Dynamic Celery background task schedules. |

## Configuration

### 1. Environment Settings (`.env` and `.env.prod`)

Edit `.env` (direct CLI / local dev) or `.env.prod` (production Docker stack) at the project root:

- **Directory Paths**: Set `HARVESTED_MANIFEST_DIR` and `DEPOT_DOWNLOAD_DIR` to the target storage paths on your host.
- **Security & DB**: Set secure values for `POSTGRES_PASSWORD` and `BRIDGE_API_KEY`.
- **Steam Credentials**: Set `STEAM_USERNAME` and `STEAM_PASSWORD` if credentialed checks are preferred over anonymous queries.

### 2. Manifest Provider Keys (`creds.json`)

Edit `creds.json` at the project root with your provider tokens:

| Provider | Expiry | Notes |
| :--- | :--- | :--- |
| [GitHub](https://github.com/settings/tokens) | Never | Requires Personal Access Token (PAT) with `public_repo` read scope. |
| [ManifestHub](https://manifesthub1.filegear-sg.me/) | 24 hours | Session token. |
| [HubcapDB](https://hubcapmanifest.com) | 7 days | Access token. |
| [Ryuu's Manifests](https://generator.ryuu.lol) | Never | Free and open; auth key optional (leave blank for anonymous access). |

### 3. Depot Exclusions (`excludes.json`)

Edit `excludes.json` at the project root to configure tiered depot exclusions:

```json
{
  "global": {
    "228980": "Steamworks Common Redistributables"
  },
  "1888930": {
    "_appname": "The Last of Us™ Part I",
    "common": {
      "2255770": "Depot 2255770 [REQUIRED] [OS: windows] (No Key)"
    }
  }
}
```

*Precedence*: Global (`excludes.json`) → App-wide `common` (`excludes.json`) → Build-specific (`manifests/[slug]/[buildid]/excludes.json`).

### 4. Background Task Schedules (`schedule.json`)

Edit `schedule.json` at the project root to define cron intervals for automated Celery tasks:

```json
{
  "csf_scan_and_sync": {
    "task": "scan_and_sync",
    "schedule": "30 4,12,20 * * *"
  },
  "csf_harvest_manifests": {
    "task": "harvest_and_filter_manifest",
    "schedule": "0 1 * * *",
    "kwargs": {
      "missing": true
    }
  }
}
```

### 5. Runtime Defaults (`config.toml`)

Copy `config.toml.dist` to `config.toml` (or run `setup.bat --config`) to override runtime defaults without touching `.env`: job limits (`max_concurrent_jobs`, `pending_queue_max`, `max_downloads`), storage paths, and file-lock timeout. Environment variables always take precedence over `config.toml`.

---

## Usage

Commands can be run directly on the host or inside Docker containers using the launcher aliases:

### Direct Execution

```powershell
# Query Steam PICS for new Build IDs
.\run.bat update

# Harvest manifests from all providers
.\run.bat harvest

# Filter manifests by OS, language, and architecture
.\run.bat filter

# Download depot files via DepotDownloaderMod
.\run.bat download

# Verify SHA1 checksums across downloaded depots
.\run.bat verify

# Run full pipeline: update -> harvest -> download -> verify
.\run.bat pull -a 730
```

### Docker Execution

```powershell
# Start local development stack (API + Dashboard with hot-reloading)
.\run.bat docker-up

# Follow container logs
.\run.bat docker-logs

# Start Celery worker & scheduler stack
.\run.bat docker-celery-up

# Stop container stack
.\run.bat docker-down
```

#### Service URLs
- **Web Dashboard**: [http://localhost:8501](http://localhost:8501)
- **Backend API**: [http://localhost:58101](http://localhost:58101)
- **Interactive OpenAPI Documentation**: [http://localhost:58101/docs](http://localhost:58101/docs) (Swagger UI) / [http://localhost:58101/redoc](http://localhost:58101/redoc) (ReDoc)
- **API Authentication**: Send `X-API-Key: <BRIDGE_API_KEY>` (or `Authorization: Bearer <key>`) on `/api/v1` requests; the API rejects all requests when the key is unset.

## CLI Reference

All commands support `--json` (machine-readable output) and `-v, --verbose` (verbose logging).

### Collection & Discovery Management (`game`, `scan`, `status`, `add`, `update`, `remove`)

Track games, inspect metadata, and manage membership in `collection.json`:

| Command | Description |
| :--- | :--- |
| `game -a <app-id>` | Display Steam PICS metadata for an App ID. |
| `game -q <query>` | Search for a game's Steam App ID by name. |
| `scan` | Rebuild `collection.json` from local disk contents. |
| `status [-a <app-id>]` | View collection health, current Build ID, and history. |
| `add -a <app-id>` | Add a game to the tracked collection. |
| `update -a <app-id>` | Poll Steam PICS for new Build IDs for a game. |
| `update --all` | Poll Steam PICS for new Build IDs across all games. |
| `remove -a <app-id>` | Untrack a game from `collection.json`. |
| `remove -a <app-id> -b <build-id>` | Untrack a specific build from `collection.json`. |
| `remove --all` | Untrack all games from `collection.json`. |

#### Removal Flags (`remove`)

| Flag | Effect |
| :--- | :--- |
| `--purge` / `--complete` | Also delete untracked files from disk (manifests and depots, respecting `.archived`). |
| `--manifests` | Delete manifest files for the target without untracking. |
| `--depots` | Delete depot files for the target without untracking. |
| `--entry` | Untrack from `collection.json` only (default if no file flags specified). |
| `-fo, --force` | Bypass interactive confirmation prompt. |

### Pipeline Orchestration (`manifests`, `depots`, `pull`)

Manage manifest acquisition, filtering, depot downloading, and checksum verification:

| Command | Sub-action | Description |
| :--- | :--- | :--- |
| `manifests` | `harvest` | Search all providers for manifests. |
| `manifests` | `filter` | Apply OS/lang/arch filters to manifests. |
| `depots` | `download` | Download depot files via `DepotDownloaderMod`. |
| `depots` | `verify` | Unified SHA1 verification across all depots. |
| `pull` | — | Full pipeline: `update` → `harvest` → `download` → `verify`. |

#### Pipeline Lifecycle

The pipeline is state-aware and uses a "Repair or Skip" model for efficiency. Operations only run if a build is out-of-date or broken, unless forced:

| Command | Standard Logic (`-a` / `--all`) | `--force` Overcomes |
| :--- | :--- | :--- |
| `harvest` | Runs if **New**, **Missing**, or **Unhealthy** | Bypasses cache; re-downloads manifests. |
| `filter` | Runs if **Harvested** or **Unhealthy** | Bypasses status; forces a re-audit. |
| `download` | Runs if **Missing** or **Unhealthy** | Bypasses status; enables `-validate` mode. |
| `verify` | Runs if **Downloaded** or **Unhealthy** | Bypasses status; forces a re-verification. |

#### Pipeline Targeting

Pipeline commands share a common targeting system:

| Flag | Targets |
| :--- | :--- |
| `-a <app-id>` | A specific game App ID. |
| `-mi, --missing` | Games with missing data (manifests or depots). |
| `-un, --unhealthy` | Games with corrupted data or failed audits. |
| `-ha, --harvested` | Games waiting for audit (filter). |
| `-do, --downloaded` | Games waiting for SHA1 verification. |
| `--all` | Every game in the collection (Used by `update`, `manifests`, `depots`, `pull`, and `remove`). |

#### Filter Configuration

Filters follow a **Global → Local → CLI** precedence. Use `-fi` / `--filters` for CLI overrides:

| Short-code | Effect |
| :--- | :--- |
| `os:windows`, `os:linux` | Filter by operating system. |
| `arch:64`, `arch:32` | Filter by architecture. |
| `lang:english` | Filter by language. |
| `+license` | Force-include license depots. |
| `-dlc` | Exclude DLC depots. |

#### Manual Metadata Overrides

For manifests or decryption keys sourced externally (e.g. from **Ryuu**), place them in:

```text
manifests/[slug]/[buildid]/manual/
```

Supported file types: `.manifest`, `.lua`, `.vdf`, `.acf`, `.json` (matching the metadata merge handlers). These are aggregated into the metadata pool and attributed to the `manual` source label in reports.

### Retention & Archiving (`clean`, `archive`, `unarchive`, `delete`, `purge`)

Manage physical disk lifecycle, retention, and artifact cleanup:

| Command | Description |
| :--- | :--- |
| `clean -a <app-id> [-c, --clean-after N] [-p, --purge-after M]` | Archive old manifests and delete unarchived depots older than newest N healthy builds. |
| `clean -a <app-id> -b <build-id>` | Archive manifests and delete unarchived depots for a specific older build. |
| `clean --all [-c, --clean-after N] [-p, --purge-after M]` | Clean old builds across all games in the collection. |
| `archive -a <app-id> [-b <build-id>]` | Write `.archived` markers to protect build manifests and/or depots from deletion. |
| `unarchive -a <app-id> [-b <build-id>]` | Remove `.archived` markers to return build artifacts to active lifecycle. |
| `delete -a <app-id> -b <build-id>` | Delete payload files (manifests/depots) while preserving `.archived` and tracking. |
| `purge -a <app-id> [-b <build-id>]` | Permanently delete all files (including `.archived`) and remove from `collection.json`. |
| `purge --all` | Permanently wipe all files across all games and clear `collection.json`. |

#### Automated Cleanup Semantics (`clean`)

- **Clean Old Builds (Collection/Game)**: Keeps the newest $N$ healthy builds based on `CLEAN_BUILDS_AFTER` (default: 1). For builds older than the $N$-th healthy cutoff, manifests are archived (`.archived`), and depots are deleted with `.archived` touched. Optionally, builds older than $M$ healthy builds can be permanently purged via `PURGE_BUILDS_AFTER` / `--purge-after` (default: 0, disabled). The latest (current) build is never cleaned or purged.
- **Clean Old Build (Single Build)**: Archives manifests (`.archived`) and deletes depots for the targeted older build, skipping any artifact folder already protected with `.archived`. The latest build cannot be cleaned.

#### Artifact Deletion vs. Purging

- **`delete` (Payload Deletion)**: Deletes raw downloaded depots (`--depots`) or harvested manifests (`--manifests`) for a specific build while preserving `.archived` markers and keeping the build entry in `collection.json`. Use this to reclaim disk space while retaining tracking and archival markers.
- **`purge` (Delete & Remove)**: Completely removes all manifests, depots, and `.archived` markers from disk for a specific build or entire game, and untracks the entry from `collection.json`. Matches "Delete & Remove Build" and "Delete & Remove Game" in the Web UI.

#### Safeguarding Builds (`.archived`)

To prevent specific builds from ever being deleted during automated cleanup, place an empty `.archived` file at the root of the build folder (or use `archive`):

- **Manifests**: `manifests/[game-slug]/[build-id]/.archived`
- **Depots**: `depots/[game-slug]/[build-id]/.archived`

- **Build Isolation**: If a build directory contains `.archived`, cleanup and deletion commands (`clean` or `delete`) will skip deleting that folder.
- **Parent Protection**: Preserves parent game directories if any child build contains `.archived`.
- **Maintenance Allowed**: Allows running `verify --clean` or `verify --prune` inside protected builds to maintain integrity.
