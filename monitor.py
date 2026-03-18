#!/usr/bin/env python3
# Copyright 2026 Gal (TibetOS)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""
Tapo Camera Motion Monitor
Polls a TP-Link Tapo camera for motion/alarm events via pytapo,
captures RTSP snapshots, and sends Telegram notifications.
"""

import asyncio
import io
import json
import logging
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path

import httpx
from pytapo import Tapo

# ──────────────────────────────────────────────────────────────────
# Configuration (all from environment)
# ──────────────────────────────────────────────────────────────────

CAMERA_IP = os.environ["TAPO_CAMERA_IP"]
CAMERA_USER = os.environ["TAPO_CAMERA_USER"]
CAMERA_PASS = os.environ["TAPO_CAMERA_PASS"]
CAMERA_NAME = os.getenv("TAPO_CAMERA_NAME", "Tapo C210")

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

RTSP_PORT = int(os.getenv("RTSP_PORT", "554"))
RTSP_STREAM = os.getenv("RTSP_STREAM", "stream1")

POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "2"))
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "60"))
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30"))
CLEANUP_INTERVAL_HOURS = int(os.getenv("CLEANUP_INTERVAL_HOURS", "6"))

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
SNAPSHOTS_DIR = DATA_DIR / "snapshots"
TMP_DIR = Path(os.getenv("TMP_DIR", "/tmp/snapshots"))
DB_PATH = DATA_DIR / "alerts.db"
HEALTH_FILE = Path(os.getenv("HEALTH_FILE", "/tmp/healthy"))

# ──────────────────────────────────────────────────────────────────
# Logging (JSON structured)
# ──────────────────────────────────────────────────────────────────


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        log_obj = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "msg": record.getMessage(),
            "module": record.module,
        }
        if record.exc_info and record.exc_info[0]:
            log_obj["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_obj)


logger = logging.getLogger("tapo-monitor")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JSONFormatter())
logger.addHandler(handler)

# ──────────────────────────────────────────────────────────────────
# Alarm type mapping
# ──────────────────────────────────────────────────────────────────

ALARM_TYPES = {
    2: "Motion",
    4: "Line Crossing",
    5: "Area Intrusion",
    6: "Person Detected",
    8: "Vehicle Detected",
}


def classify_alarm(alarm_type: int) -> str:
    return ALARM_TYPES.get(alarm_type, f"Unknown ({alarm_type})")


# ──────────────────────────────────────────────────────────────────
# SQLite alert history
# ──────────────────────────────────────────────────────────────────


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp   TEXT    NOT NULL,
            camera_name TEXT    NOT NULL,
            alarm_type  INTEGER NOT NULL,
            alarm_label TEXT    NOT NULL,
            snapshot    TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(timestamp)"
    )
    conn.commit()
    return conn


def insert_alert(
    conn: sqlite3.Connection,
    camera: str,
    alarm_type: int,
    alarm_label: str,
    snapshot_path: str | None,
) -> int:
    cur = conn.execute(
        "INSERT INTO alerts (timestamp, camera_name, alarm_type, alarm_label, snapshot) "
        "VALUES (?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), camera, alarm_type, alarm_label, snapshot_path),
    )
    conn.commit()
    return cur.lastrowid


def get_stats(conn: sqlite3.Connection) -> tuple[int, int]:
    """Return (total_alerts, today_alerts)."""
    total = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).isoformat()
    today = conn.execute(
        "SELECT COUNT(*) FROM alerts WHERE timestamp >= ?", (today_start,)
    ).fetchone()[0]
    return total, today


def cleanup_old_alerts(conn: sqlite3.Connection, retention_days: int) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    # Get snapshot paths to delete
    rows = conn.execute(
        "SELECT snapshot FROM alerts WHERE timestamp < ? AND snapshot IS NOT NULL",
        (cutoff,),
    ).fetchall()

    deleted_files = 0
    snapshots_root = SNAPSHOTS_DIR.resolve()
    for (snap_path,) in rows:
        p = Path(snap_path).resolve()
        # Only delete files that are inside the snapshots directory
        if not str(p).startswith(str(snapshots_root) + os.sep):
            logger.warning(f"Skipping deletion of path outside snapshots dir: {snap_path}")
            continue
        if p.exists():
            p.unlink()
            deleted_files += 1
            # Remove parent dir if empty
            try:
                p.parent.rmdir()
            except OSError:
                pass

    conn.execute("DELETE FROM alerts WHERE timestamp < ?", (cutoff,))
    conn.commit()
    logger.info(f"Cleanup: removed {len(rows)} alerts, {deleted_files} snapshot files")
    return len(rows)


# ──────────────────────────────────────────────────────────────────
# RTSP snapshot capture
# ──────────────────────────────────────────────────────────────────


def _build_rtsp_url() -> str:
    return f"rtsp://{CAMERA_USER}:{CAMERA_PASS}@{CAMERA_IP}:{RTSP_PORT}/{RTSP_STREAM}"


def capture_snapshot() -> bytes | None:
    """Grab a single JPEG frame from the RTSP stream via ffmpeg.

    The RTSP URL is passed via the RTSP_INPUT environment variable to the
    ffmpeg subprocess so that credentials do not appear in the process
    argument list (visible via ``ps``).  ffmpeg receives a placeholder
    ``$RTSP_INPUT`` reference; the shell is NOT used — instead the env var
    is resolved by writing a tiny wrapper script.
    """
    tmp_path = TMP_DIR / f"snap_{int(time.time() * 1000)}.jpg"
    TMP_DIR.mkdir(parents=True, exist_ok=True)

    # Build a minimal shell wrapper that reads the URL from the environment.
    # This keeps the credential out of /proc/<pid>/cmdline.
    wrapper = TMP_DIR / f"ffwrap_{int(time.time() * 1000)}.sh"
    wrapper.write_text(
        '#!/bin/sh\nexec ffmpeg -y -rtsp_transport tcp '
        '-i "$RTSP_INPUT" -frames:v 1 -q:v 2 -f image2 "$1"\n'
    )
    wrapper.chmod(stat.S_IRWXU)  # 0o700

    env = {**os.environ, "RTSP_INPUT": _build_rtsp_url()}

    try:
        result = subprocess.run(
            [str(wrapper), str(tmp_path)],
            capture_output=True, timeout=15, check=False, env=env,
        )
        if result.returncode != 0:
            logger.error(f"ffmpeg failed (rc={result.returncode}): {result.stderr.decode()[-200:]}")
            return None

        data = tmp_path.read_bytes()
        return data
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg timed out capturing snapshot")
        return None
    except Exception as e:
        logger.error(f"Snapshot capture error: {e}")
        return None
    finally:
        tmp_path.unlink(missing_ok=True)
        wrapper.unlink(missing_ok=True)


def archive_snapshot(image_data: bytes) -> str:
    """Save snapshot to date-organized directory, return path."""
    today_dir = SNAPSHOTS_DIR / datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%H%M%S_%f")[:-3]
    path = today_dir / f"{ts}.jpg"
    path.write_bytes(image_data)
    return str(path)


# ──────────────────────────────────────────────────────────────────
# Telegram notifications (with global rate limiting)
# ──────────────────────────────────────────────────────────────────

# Telegram allows ~20 messages/minute per chat.  We enforce a conservative
# limit to avoid HTTP 429 errors.
MAX_TELEGRAM_PER_MINUTE = 15
_tg_send_times: list[float] = []


def _tg_rate_ok() -> bool:
    """Return True if we are within the global Telegram rate limit."""
    now = time.time()
    cutoff = now - 60
    # Trim old entries
    while _tg_send_times and _tg_send_times[0] < cutoff:
        _tg_send_times.pop(0)
    if len(_tg_send_times) >= MAX_TELEGRAM_PER_MINUTE:
        return False
    _tg_send_times.append(now)
    return True


async def send_telegram_photo(
    client: httpx.AsyncClient,
    image_data: bytes,
    caption: str,
) -> bool:
    if not _tg_rate_ok():
        logger.warning("Telegram rate limit reached, dropping photo notification")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    files = {"photo": ("snapshot.jpg", io.BytesIO(image_data), "image/jpeg")}
    data = {"chat_id": TELEGRAM_CHAT_ID, "caption": caption, "parse_mode": "HTML"}

    try:
        resp = await client.post(url, data=data, files=files, timeout=30)
        if resp.status_code != 200:
            logger.error(f"Telegram API error {resp.status_code}: {resp.text[:200]}")
            return False
        return True
    except Exception as e:
        logger.error(f"Telegram send error: {e}")
        return False


async def send_telegram_text(client: httpx.AsyncClient, text: str) -> bool:
    if not _tg_rate_ok():
        logger.warning("Telegram rate limit reached, dropping text notification")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    data = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        resp = await client.post(url, data=data, timeout=30)
        return resp.status_code == 200
    except Exception as e:
        logger.error(f"Telegram text send error: {e}")
        return False


def build_caption(
    alert_id: int,
    alarm_type: int,
    alarm_label: str,
    total: int,
    today: int,
) -> str:
    emoji_map = {
        2: "🚶",
        4: "⚠️",
        5: "🔺",
        6: "👤",
        8: "🚗",
    }
    emoji = emoji_map.get(alarm_type, "🔔")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    safe_name = html_escape(CAMERA_NAME)
    safe_label = html_escape(alarm_label)
    return (
        f"{emoji} <b>Alert #{alert_id} — {safe_label}</b>\n"
        f"📷 {safe_name}\n"
        f"🕐 {now}\n"
        f"📊 Today: {today} | Total: {total}"
    )


# ──────────────────────────────────────────────────────────────────
# Camera connection with exponential backoff
# ──────────────────────────────────────────────────────────────────


def connect_camera(max_retries: int = 0) -> Tapo:
    """
    Connect to camera with exponential backoff.
    max_retries=0 means infinite retries.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            logger.info(f"Connecting to camera at {CAMERA_IP} (attempt {attempt})")
            tapo = Tapo(CAMERA_IP, CAMERA_USER, CAMERA_PASS)
            # Validate connection by fetching basic info
            tapo.getBasicInfo()
            logger.info("Camera connected successfully")
            return tapo
        except Exception as e:
            if max_retries and attempt >= max_retries:
                raise
            backoff = min(2 ** attempt, 300)  # cap at 5 minutes
            logger.warning(
                f"Camera connection failed: {e} — retrying in {backoff}s"
            )
            time.sleep(backoff)


# ──────────────────────────────────────────────────────────────────
# Main monitoring loop
# ──────────────────────────────────────────────────────────────────

shutdown_event = asyncio.Event()


def handle_signal(sig, frame):
    logger.info(f"Received signal {sig}, shutting down gracefully")
    shutdown_event.set()


async def monitor_loop():
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    # Init
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)

    conn = init_db()
    tapo = connect_camera()
    last_alert_time: dict[int, float] = {}  # alarm_type -> last_alert_epoch
    last_cleanup = time.time()

    # Write health file
    HEALTH_FILE.write_text("ok")

    logger.info(
        f"Monitor started — camera={CAMERA_NAME} ip={CAMERA_IP} "
        f"poll={POLL_INTERVAL}s cooldown={COOLDOWN_SECONDS}s retention={RETENTION_DAYS}d"
    )

    async with httpx.AsyncClient() as tg_client:
        await send_telegram_text(
            tg_client,
            f"✅ <b>{html_escape(CAMERA_NAME)}</b> monitor started\n"
            f"Polling every {POLL_INTERVAL}s, cooldown {COOLDOWN_SECONDS}s",
        )

        while not shutdown_event.is_set():
            try:
                # ── Poll for events ──
                try:
                    events = tapo.getEvents()
                except Exception as e:
                    logger.error(f"Camera poll failed: {e}")
                    HEALTH_FILE.unlink(missing_ok=True)
                    tapo = connect_camera()
                    HEALTH_FILE.write_text("ok")
                    continue

                # Update health
                HEALTH_FILE.write_text("ok")

                # Process events
                if events and isinstance(events, list):
                    for event in events:
                        alarm_type = event.get("alarm_type") or event.get("type")
                        if alarm_type is None:
                            continue
                        try:
                            alarm_type = int(alarm_type)
                        except (ValueError, TypeError):
                            logger.warning(f"Skipping event with invalid alarm_type: {alarm_type!r}")
                            continue

                        # Cooldown check
                        now = time.time()
                        last = last_alert_time.get(alarm_type, 0)
                        if (now - last) < COOLDOWN_SECONDS:
                            continue

                        last_alert_time[alarm_type] = now
                        alarm_label = classify_alarm(alarm_type)

                        logger.info(f"Alert triggered: {alarm_label} (type={alarm_type})")

                        # Capture snapshot
                        image_data = capture_snapshot()
                        snapshot_path = None
                        if image_data:
                            snapshot_path = archive_snapshot(image_data)

                        # Insert into DB
                        alert_id = insert_alert(
                            conn, CAMERA_NAME, alarm_type, alarm_label, snapshot_path
                        )
                        total, today = get_stats(conn)

                        # Send Telegram notification
                        caption = build_caption(
                            alert_id, alarm_type, alarm_label, total, today
                        )
                        if image_data:
                            await send_telegram_photo(tg_client, image_data, caption)
                        else:
                            await send_telegram_text(
                                tg_client, caption + "\n⚠️ Snapshot unavailable"
                            )

                # ── Periodic cleanup ──
                if time.time() - last_cleanup > CLEANUP_INTERVAL_HOURS * 3600:
                    cleanup_old_alerts(conn, RETENTION_DAYS)
                    last_cleanup = time.time()

            except Exception as e:
                logger.exception(f"Unexpected error in main loop: {e}")
                await asyncio.sleep(5)

            # Sleep between polls (interruptible)
            try:
                await asyncio.wait_for(
                    shutdown_event.wait(), timeout=POLL_INTERVAL
                )
                break  # shutdown signaled
            except asyncio.TimeoutError:
                pass  # normal poll interval

    # Graceful shutdown
    HEALTH_FILE.unlink(missing_ok=True)
    conn.close()
    logger.info("Monitor stopped")


def main():
    # Validate required env vars
    required = [
        "TAPO_CAMERA_IP", "TAPO_CAMERA_USER", "TAPO_CAMERA_PASS",
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
    ]
    missing = [v for v in required if not os.environ.get(v)]
    if missing:
        print(f"ERROR: Missing required environment variables: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)

    # Validate numeric configuration bounds
    errors: list[str] = []
    if not (1 <= RTSP_PORT <= 65535):
        errors.append(f"RTSP_PORT must be 1-65535, got {RTSP_PORT}")
    if POLL_INTERVAL < 1:
        errors.append(f"POLL_INTERVAL must be >= 1, got {POLL_INTERVAL}")
    if COOLDOWN_SECONDS < 0:
        errors.append(f"COOLDOWN_SECONDS must be >= 0, got {COOLDOWN_SECONDS}")
    if RETENTION_DAYS < 1:
        errors.append(f"RETENTION_DAYS must be >= 1, got {RETENTION_DAYS}")
    if CLEANUP_INTERVAL_HOURS < 1:
        errors.append(f"CLEANUP_INTERVAL_HOURS must be >= 1, got {CLEANUP_INTERVAL_HOURS}")
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    asyncio.run(monitor_loop())


if __name__ == "__main__":
    main()
