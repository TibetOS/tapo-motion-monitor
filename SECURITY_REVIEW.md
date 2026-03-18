# Security Review — Tapo Motion Monitor

**Date:** 2026-03-18
**Reviewer:** Claude (automated)
**Scope:** Full repository (`monitor.py`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`)

---

## Executive Summary

The codebase is **well-structured from a security standpoint**. No critical vulnerabilities were found. The application follows good practices: credentials via environment variables, parameterized SQL queries, non-root container execution, subprocess list-form invocation, and resource limits.

All 8 findings from the initial review have been **resolved**. See the remediation details below.

---

## Findings & Remediations

### 1. ~~RTSP Credentials Visible in Process List~~ — RESOLVED

**Original issue:** The RTSP URL with embedded credentials was passed as a CLI argument to `ffmpeg`, making it visible via `ps`.

**Fix applied:**
- `monitor.py`: `capture_snapshot()` now writes the RTSP URL to an environment variable (`RTSP_INPUT`) passed to a temporary 0700 shell wrapper script. The wrapper invokes ffmpeg with `$RTSP_INPUT`, so credentials never appear in `/proc/<pid>/cmdline`.
- `docker-compose.yml`: Added `pid: "private"` to ensure an isolated PID namespace as defense-in-depth.

---

### 2. ~~CAMERA_NAME Used Unsanitized in HTML~~ — RESOLVED

**Original issue:** `CAMERA_NAME` was interpolated directly into HTML-formatted Telegram messages.

**Fix applied:**
- `monitor.py`: All HTML captions now use `html.escape()` on `CAMERA_NAME` and `alarm_label` via `html_escape()` imported at module level. Applied in `build_caption()` and the startup message.

---

### 3. ~~No Input Validation on Numeric Environment Variables~~ — RESOLVED

**Original issue:** Numeric env vars like `RTSP_PORT`, `POLL_INTERVAL` etc. had no bounds checking.

**Fix applied:**
- `monitor.py`: `main()` now validates all numeric config values at startup with clear error messages:
  - `RTSP_PORT`: 1–65535
  - `POLL_INTERVAL`: >= 1
  - `COOLDOWN_SECONDS`: >= 0
  - `RETENTION_DAYS`: >= 1
  - `CLEANUP_INTERVAL_HOURS`: >= 1

---

### 4. ~~`int()` Conversion on Alarm Type Without Error Handling~~ — RESOLVED

**Original issue:** `int(alarm_type)` could raise `ValueError` on non-numeric camera data.

**Fix applied:**
- `monitor.py`: The `int()` conversion is now wrapped in `try/except (ValueError, TypeError)` with a warning log and `continue`.

---

### 5. ~~Path Traversal via `snapshot` Column~~ — RESOLVED

**Original issue:** `cleanup_old_alerts()` deleted file paths read from the database without validating they were within the snapshots directory.

**Fix applied:**
- `monitor.py`: `cleanup_old_alerts()` now resolves paths and checks that they start with `SNAPSHOTS_DIR.resolve()` + `os.sep` before deletion. Paths outside the directory are logged as warnings and skipped.

---

### 6. ~~No Pinned Dependency Versions~~ — RESOLVED

**Original issue:** `requirements.txt` used `>=` allowing arbitrary future versions.

**Fix applied:**
- `requirements.txt`: Pinned to exact versions: `pytapo==3.4.11`, `httpx==0.28.1`.

---

### 7. ~~Dockerfile: `apt-get update` Cache Not Pinned~~ — RESOLVED

**Original issue:** ffmpeg package version depended on build time.

**Fix applied:**
- `Dockerfile`: ffmpeg pinned to `7:6.1.1-3ubuntu5`.

---

### 8. ~~No Rate Limiting on Telegram API Calls~~ — RESOLVED

**Original issue:** Multiple different alarm types firing simultaneously could cause rapid-fire Telegram API calls exceeding rate limits.

**Fix applied:**
- `monitor.py`: Added a global rate limiter (`MAX_TELEGRAM_PER_MINUTE = 15`) using a sliding window. Both `send_telegram_photo()` and `send_telegram_text()` check `_tg_rate_ok()` before sending; excess notifications are dropped with a warning log.

---

## What's Done Well

| Area | Assessment |
|------|-----------|
| **Credential management** | All secrets from environment variables; `.env` in `.gitignore`; no hardcoded secrets |
| **SQL injection prevention** | All queries use parameterized `?` placeholders |
| **Command injection prevention** | `subprocess.run()` uses list form, no `shell=True` |
| **Container security** | Non-root user, resource limits (128MB/0.5 CPU), isolated PID/network, tmpfs for temp files |
| **Graceful shutdown** | Signal handlers for SIGTERM/SIGINT, proper cleanup of health file and DB connection |
| **Log hygiene** | JSON structured logging, stderr/response truncated to 200 chars |
| **Data retention** | Automated cleanup of old alerts and snapshots |
| **Health monitoring** | File-based health check with Docker HEALTHCHECK |
| **DoS resilience** | Per-type cooldowns, global Telegram rate limit, timeouts on subprocess and HTTP calls, resource limits |
| **Minimal attack surface** | Only 2 dependencies, no inbound network ports, no HTTP API exposed |

---

## Risk Summary (Post-Remediation)

| # | Finding | Original Severity | Status |
|---|---------|-------------------|--------|
| 1 | RTSP credentials in process list | Medium | **RESOLVED** |
| 2 | Unsanitized HTML in Telegram caption | Low | **RESOLVED** |
| 3 | No bounds checking on numeric env vars | Low | **RESOLVED** |
| 4 | Unhandled ValueError on alarm_type cast | Low | **RESOLVED** |
| 5 | Path traversal via tampered database | Low | **RESOLVED** |
| 6 | Unpinned dependency versions | Low | **RESOLVED** |
| 7 | Unpinned apt package version | Info | **RESOLVED** |
| 8 | No aggregate Telegram rate limit | Info | **RESOLVED** |

---

## Conclusion

All 8 findings have been remediated. The application now has defense-in-depth credential protection, input validation at all boundaries, path traversal guards, pinned dependencies for supply chain safety, and global rate limiting for Telegram API calls.
