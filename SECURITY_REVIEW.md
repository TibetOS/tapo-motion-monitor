# Security Review — Tapo Motion Monitor

**Date:** 2026-03-18
**Reviewer:** Claude (automated)
**Scope:** Full repository (`monitor.py`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`)

---

## Executive Summary

The codebase is **well-structured from a security standpoint**. No critical vulnerabilities were found. The application follows good practices: credentials via environment variables, parameterized SQL queries, non-root container execution, subprocess list-form invocation, and resource limits. A handful of low/medium findings are noted below with recommended mitigations.

---

## Findings

### 1. RTSP Credentials Visible in Process List (Medium)

**Location:** `monitor.py:194`
```python
rtsp_url = f"rtsp://{CAMERA_USER}:{CAMERA_PASS}@{CAMERA_IP}:{RTSP_PORT}/{RTSP_STREAM}"
```
The RTSP URL containing username and password is passed as a command-line argument to `ffmpeg`. On multi-user systems or containers with shared PID namespaces, any process listing (`ps aux`) would reveal the credentials.

**Recommendation:** Use ffmpeg's `-i pipe:` or write the URL to a temporary file with restricted permissions and pass it via `-i <file>`, or use ffmpeg's environment-based input. Alternatively, since this runs in an isolated single-user container, the risk is low in the current deployment model — but document this assumption.

---

### 2. CAMERA_NAME Used Unsanitized in HTML (Low)

**Location:** `monitor.py:291-294`
```python
f"📷 {CAMERA_NAME}\n"
```
The `CAMERA_NAME` environment variable is interpolated directly into an HTML-formatted Telegram message (`parse_mode: "HTML"`). If the camera name contained HTML tags (e.g., `<script>` or `<b>`), it would be interpreted by Telegram's parser.

**Risk:** Low — this value comes from an environment variable set by the operator, not from external user input. Telegram's HTML subset is limited and does not execute JavaScript. However, an operator mistake could cause garbled messages.

**Recommendation:** Escape HTML entities in operator-supplied values using `html.escape()`:
```python
from html import escape
# In build_caption():
f"📷 {escape(CAMERA_NAME)}\n"
```

---

### 3. No Input Validation on Numeric Environment Variables (Low)

**Location:** `monitor.py:50-56`
```python
RTSP_PORT = int(os.getenv("RTSP_PORT", "554"))
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "2"))
```
Invalid values (negative numbers, zero poll interval, port out of range) would cause unexpected behavior rather than a clear error.

**Recommendation:** Add bounds checking at startup:
```python
assert 1 <= RTSP_PORT <= 65535, "RTSP_PORT must be 1-65535"
assert POLL_INTERVAL >= 1, "POLL_INTERVAL must be >= 1"
assert COOLDOWN_SECONDS >= 0, "COOLDOWN_SECONDS must be >= 0"
```

---

### 4. `int()` Conversion on Alarm Type Without Error Handling (Low)

**Location:** `monitor.py:390`
```python
alarm_type = int(alarm_type)
```
If the camera returns a non-numeric value for `alarm_type`, this will raise `ValueError` and be caught by the outer `except Exception` block (line 431), which logs and continues. This is acceptable but could be made more explicit.

**Recommendation:** Wrap in a try/except with a `continue`:
```python
try:
    alarm_type = int(alarm_type)
except (ValueError, TypeError):
    logger.warning(f"Skipping event with invalid alarm_type: {alarm_type!r}")
    continue
```

---

### 5. Path Traversal via `snapshot` Column (Low)

**Location:** `monitor.py:170-173`
```python
for (snap_path,) in rows:
    p = Path(snap_path)
    if p.exists():
        p.unlink()
```
The `cleanup_old_alerts` function reads file paths from the database and deletes them. If the database were tampered with (e.g., via SQLite file access), arbitrary files could be deleted.

**Risk:** Low — the database is stored in a volume owned by the `monitor` user, and paths are only written by `archive_snapshot()` which constructs them from trusted values. However, defense-in-depth is good practice.

**Recommendation:** Validate that the path is within `SNAPSHOTS_DIR` before unlinking:
```python
p = Path(snap_path).resolve()
if p.exists() and str(p).startswith(str(SNAPSHOTS_DIR.resolve())):
    p.unlink()
```

---

### 6. No Pinned Dependency Versions (Low)

**Location:** `requirements.txt`
```
pytapo>=3.3.18
httpx>=0.27
```
Using `>=` allows any future version to be installed. A compromised or buggy future release could introduce vulnerabilities.

**Recommendation:** Pin exact versions or use a lock file:
```
pytapo==3.3.18
httpx==0.27.2
```
Or use `pip-compile` / `pip freeze` to generate a pinned `requirements.txt`.

---

### 7. Dockerfile: `apt-get update` Cache Not Pinned (Info)

**Location:** `Dockerfile:7-9`
```dockerfile
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*
```
The ffmpeg version depends on build time. For reproducible builds, consider pinning the ffmpeg package version.

---

### 8. No Rate Limiting on Telegram API Calls (Info)

**Location:** `monitor.py:248-260`

If the camera generates a burst of events across different alarm types simultaneously, multiple Telegram API calls could be made in rapid succession. The per-type cooldown handles same-type spam, but different alarm types firing together have no aggregate limit.

**Recommendation:** Consider adding a global rate limit (e.g., max N notifications per minute) to avoid hitting Telegram's bot API rate limits (roughly 30 messages/second per bot, 20 messages/minute per chat).

---

## What's Done Well

| Area | Assessment |
|------|-----------|
| **Credential management** | All secrets from environment variables; `.env` in `.gitignore`; no hardcoded secrets |
| **SQL injection prevention** | All queries use parameterized `?` placeholders |
| **Command injection prevention** | `subprocess.run()` uses list form, no `shell=True` |
| **Container security** | Non-root user, resource limits (128MB/0.5 CPU), isolated network, tmpfs for temp files |
| **Graceful shutdown** | Signal handlers for SIGTERM/SIGINT, proper cleanup of health file and DB connection |
| **Log hygiene** | JSON structured logging, stderr/response truncated to 200 chars |
| **Data retention** | Automated cleanup of old alerts and snapshots |
| **Health monitoring** | File-based health check with Docker HEALTHCHECK |
| **DoS resilience** | Per-type cooldowns, timeouts on subprocess and HTTP calls, resource limits |
| **Minimal attack surface** | Only 2 dependencies, no inbound network ports, no HTTP API exposed |

---

## Risk Summary

| # | Finding | Severity | Exploitability |
|---|---------|----------|---------------|
| 1 | RTSP credentials in process list | Medium | Requires shared PID namespace or host access |
| 2 | Unsanitized HTML in Telegram caption | Low | Operator-controlled input only |
| 3 | No bounds checking on numeric env vars | Low | Misconfiguration, not external attack |
| 4 | Unhandled ValueError on alarm_type cast | Low | Camera API returning unexpected data |
| 5 | Path traversal via tampered database | Low | Requires filesystem access to SQLite DB |
| 6 | Unpinned dependency versions | Low | Supply chain risk on future builds |
| 7 | Unpinned apt package version | Info | Reproducibility concern |
| 8 | No aggregate Telegram rate limit | Info | Could hit API limits under heavy load |

---

## Conclusion

This is a well-secured, minimal-footprint application. The findings are all low-severity and most require either operator misconfiguration or pre-existing system compromise to exploit. The most actionable improvement is **pinning dependency versions** (#6) to reduce supply chain risk, and **adding path validation in cleanup** (#5) as defense-in-depth.
