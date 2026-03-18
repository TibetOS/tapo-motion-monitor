# CLAUDE.md

## Project Overview

Tapo Camera Motion Monitor — a self-hosted Python microservice that polls TP-Link Tapo cameras for motion/alarm events, captures RTSP snapshots via ffmpeg, and sends Telegram notifications. Designed for Raspberry Pi deployment with minimal resource usage (128MB RAM limit).

## Architecture

Single-file monolithic Python application (`monitor.py`) with no subdirectories. The async main loop:
1. Polls camera via `pytapo` for events (motion, line crossing, area intrusion, person/vehicle detection)
2. Captures JPEG snapshot from RTSP stream using `ffmpeg` subprocess
3. Persists alert metadata + snapshot path to SQLite (`/data/alerts.db`)
4. Sends Telegram notification with photo and alert stats via `httpx`
5. Enforces per-alarm-type cooldown to prevent spam
6. Runs periodic cleanup of old alerts/snapshots based on retention policy

## Key Files

```
monitor.py          # Entire application (single entry point)
requirements.txt    # Python deps: pytapo>=3.3.18, httpx>=0.27
Dockerfile          # Multi-stage build, python:3.12-slim, non-root user
docker-compose.yml  # Service definition with resource limits, tmpfs, logging
.env.example        # Template for required environment variables
```

## Development

### Running Locally (Docker)

```bash
cp .env.example .env   # Fill in camera/telegram credentials
docker compose build --no-cache
docker compose up -d
docker compose logs -f
```

### Running Without Docker

Requires Python 3.12+ and ffmpeg installed on the system.

```bash
pip install -r requirements.txt
source .env  # or export vars manually
python monitor.py
```

### Required Environment Variables

- `TAPO_CAMERA_IP` — Camera IP address
- `TAPO_CAMERA_USER` — Camera account username
- `TAPO_CAMERA_PASS` — Camera account password
- `TELEGRAM_BOT_TOKEN` — Telegram bot token
- `TELEGRAM_CHAT_ID` — Telegram chat ID for notifications

See `.env.example` for all optional variables with defaults.

## Code Conventions

- **Python 3.12+** — uses modern type hints (`str | None`, `tuple[int, int]`)
- **PEP 8** style
- **Async/await** for I/O (Telegram API, poll sleep) — main loop runs via `asyncio.run()`
- **Structured JSON logging** — custom `JSONFormatter` for container log aggregation
- **Environment-driven config** — all settings from env vars, validated at startup
- **Section dividers** — `# ──────...` comments separate logical sections in `monitor.py`
- **Graceful shutdown** — SIGTERM/SIGINT handling with `asyncio.Event`
- **Exponential backoff** — camera reconnection retries capped at 5 minutes

## Alarm Types

| Code | Label            |
|------|------------------|
| 2    | Motion           |
| 4    | Line Crossing    |
| 5    | Area Intrusion   |
| 6    | Person Detected  |
| 8    | Vehicle Detected |

## Database Schema

SQLite with WAL journal mode. Single table:

```sql
CREATE TABLE alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT NOT NULL,        -- ISO 8601 UTC
    camera_name TEXT NOT NULL,
    alarm_type  INTEGER NOT NULL,     -- alarm type code
    alarm_label TEXT NOT NULL,        -- human-readable label
    snapshot    TEXT                   -- file path or NULL
);
```

## Testing

No formal test framework is configured. Testing is manual via Docker deployment. When adding tests, `pytest` would be the natural choice.

## Docker Details

- Base image: `python:3.12-slim` (multi-stage build)
- Runs as non-root `monitor` user
- Health check: verifies `/tmp/healthy` file freshness (< 60s old)
- tmpfs at `/tmp/snapshots` (50MB, RAM-backed)
- Named volume `monitor-data` for `/data` persistence
- Resource limits: 128MB RAM, 0.5 CPU

## Important Notes for AI Assistants

- The entire codebase is in `monitor.py` — there are no packages or modules to import
- Never commit `.env` files (contains credentials) — only `.env.example`
- Snapshot files (`.jpg`) and database files (`.db`) are gitignored
- The project uses Apache 2.0 license
- Dependencies are intentionally minimal (2 Python packages + ffmpeg)
- All timestamps are UTC
- Camera connection uses synchronous `pytapo` library; async wrapper is the main loop
