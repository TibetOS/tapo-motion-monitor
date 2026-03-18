# Tapo Camera Motion Monitor

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://python.org)
[![Raspberry Pi](https://img.shields.io/badge/Raspberry_Pi-compatible-A22846?logo=raspberrypi&logoColor=white)](https://www.raspberrypi.org/)

Self-hosted, containerized Python service that monitors a TP-Link Tapo camera for motion events and sends Telegram notifications with snapshots.

> Works with **Tapo C210**, **C200**, **C310**, **C320WS**, and other models that support RTSP + the local `pytapo` API.

## Features

- Polls camera via `pytapo` for motion, line-crossing, area intrusion, person, and vehicle events
- Captures RTSP snapshots via `ffmpeg` on each alert
- Sends Telegram notifications with classified alert type, snapshot, alert ID, and stats
- Per-alarm-type cooldown to prevent notification spam
- Auto-reconnects to camera with exponential backoff (up to 5 minutes)
- SQLite alert history with configurable retention and auto-cleanup
- Snapshots archived in date-organized directories (`YYYY-MM-DD/`)
- Runs in Docker with health checks, resource limits, and non-root user

## Architecture

```
┌─────────────┐   pytapo    ┌────────────┐   RTSP/ffmpeg   ┌──────────┐
│   monitor   │────────────▶│  Tapo C210 │◀───────────────▶│ snapshot │
│   (Python)  │             └────────────┘                  └────┬─────┘
│             │                                                  │
│  ┌───────┐  │   HTTP/Bot API   ┌──────────┐                   │
│  │SQLite │◀─│─────────────────▶│ Telegram │      /data/snapshots/
│  └───────┘  │                  └──────────┘      └── YYYY-MM-DD/
└─────────────┘
```

## Prerequisites

- Docker and Docker Compose V2 (`docker compose`)
- A TP-Link Tapo C210 camera on the same network
- A Telegram bot token and chat ID

## Authentication Setup

### 1. Tapo Camera Account

The camera must have a **Camera Account** enabled for local API and RTSP access. This is separate from your TP-Link cloud account.

1. Open the **Tapo** app on your phone
2. Go to your camera → **Settings** (gear icon) → **Advanced Settings**
3. Tap **Camera Account** — if not already set, create a username and password
4. These are the credentials for `TAPO_CAMERA_USER` and `TAPO_CAMERA_PASS`

### 2. Enable Third-Party Access

Still in the Tapo app:

1. Go to **Settings** → **Advanced Settings** → **Third-Party Compatibility**
2. Toggle it **ON**

This enables local RTSP streaming and API access.

### 3. Verify RTSP Access

Test that RTSP works from your Pi:

```bash
ffmpeg -rtsp_transport tcp \
  -i "rtsp://USERNAME:PASSWORD@192.168.68.67:554/stream1" \
  -frames:v 1 -q:v 2 test.jpg
```

If this produces a JPEG, your credentials and network are correct.

### 4. Create a Telegram Bot

1. Message [@BotFather](https://t.me/BotFather) on Telegram
2. Send `/newbot`, follow the prompts, and copy the **bot token**
3. Start a chat with your new bot (send `/start`)
4. Get your chat ID — message [@userinfobot](https://t.me/userinfobot) or use:

```bash
curl "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates" | python3 -m json.tool
```

Look for `"chat":{"id": 123456789}` in the response.

## Quick Start

```bash
# Clone or copy the project files
cd tapo-monitor

# Create your .env from the template
cp .env.example .env
# Edit .env with your actual credentials
nano .env

# Build and start
docker compose up -d

# Check logs
docker compose logs -f

# Check health
docker inspect --format='{{.State.Health.Status}}' tapo-monitor
```

## Configuration

All settings are environment variables (see `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `TAPO_CAMERA_IP` | — | Camera IP address (required) |
| `TAPO_CAMERA_USER` | — | Camera Account username (required) |
| `TAPO_CAMERA_PASS` | — | Camera Account password (required) |
| `TAPO_CAMERA_NAME` | `Tapo C210` | Display name in notifications |
| `RTSP_PORT` | `554` | RTSP port |
| `RTSP_STREAM` | `stream1` | RTSP stream path (`stream1`=HD, `stream2`=SD) |
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token (required) |
| `TELEGRAM_CHAT_ID` | — | Telegram chat ID (required) |
| `POLL_INTERVAL` | `2` | Seconds between event polls |
| `COOLDOWN_SECONDS` | `60` | Per-alarm-type cooldown |
| `RETENTION_DAYS` | `30` | Days to keep alerts and snapshots |
| `CLEANUP_INTERVAL_HOURS` | `6` | Hours between cleanup runs |

## Alarm Types

| Code | Classification | Emoji |
|---|---|---|
| 2 | Motion | 🚶 |
| 4 | Line Crossing | ⚠️ |
| 5 | Area Intrusion | 🔺 |
| 6 | Person Detected | 👤 |
| 8 | Vehicle Detected | 🚗 |

## Data Persistence

The Docker named volume `tapo-monitor-data` stores:

```
/data/
├── alerts.db              # SQLite database
└── snapshots/
    ├── 2026-03-19/
    │   ├── 143022_123.jpg
    │   └── 145511_456.jpg
    └── 2026-03-20/
        └── ...
```

In-flight snapshots use a `tmpfs` mount at `/tmp/snapshots` — kept in RAM, never hits the SD card.

## Resource Limits

The container is capped at **128 MB RAM** and **0.5 CPU** — tuned for a Raspberry Pi running alongside other services. Adjust in `docker-compose.yml` if needed.

## Maintenance

```bash
# View alert count
docker compose exec tapo-monitor python -c \
  "import sqlite3; c=sqlite3.connect('/data/alerts.db'); print(c.execute('SELECT COUNT(*) FROM alerts').fetchone()[0])"

# Force cleanup
docker compose restart

# Update
docker compose build --no-cache && docker compose up -d

# Stop
docker compose down

# Stop and remove data
docker compose down -v
```

## Troubleshooting

**Camera connection fails**: Verify the camera is reachable (`ping 192.168.68.67`), Camera Account is enabled, and Third-Party Compatibility is ON. The service will auto-retry with exponential backoff.

**No RTSP snapshots**: Test RTSP manually (see step 3 above). Ensure `stream1` is correct — some firmware versions use different paths.

**Telegram not sending**: Verify bot token and chat ID. Make sure you sent `/start` to the bot first. Check logs for HTTP error codes.

**High memory on Pi**: Switch to `stream2` (SD quality) for smaller snapshots. Increase `COOLDOWN_SECONDS` to reduce processing frequency.

## Contributing

Contributions are welcome! Whether it's bug reports, feature requests, or pull requests — all appreciated.

1. Fork the repo
2. Create a feature branch (`git checkout -b feat/my-feature`)
3. Commit your changes (`git commit -m "feat: add my feature"`)
4. Push to the branch (`git push origin feat/my-feature`)
5. Open a Pull Request

Please keep PRs focused on a single change and include a clear description.

## Roadmap

- [ ] Multi-camera support (monitor several Tapo cameras from one container)
- [ ] ONVIF event subscription (push-based instead of polling)
- [ ] Web dashboard for alert history and live snapshots
- [ ] Webhook support (Home Assistant, ntfy, Pushover)
- [ ] Snapshot GIF (stitch multiple frames around the event)

Have an idea? [Open an issue](https://github.com/TibetOS/tapo-motion-monitor/issues/new).

## License

This project is licensed under the Apache License 2.0 — see the [LICENSE](LICENSE) file for details.
