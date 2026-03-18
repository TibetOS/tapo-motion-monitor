FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install ffmpeg (needed for RTSP snapshot capture)
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg=7:6.1.1-3ubuntu5 && \
    rm -rf /var/lib/apt/lists/*

FROM base AS deps
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM base AS production
COPY --from=deps /install /usr/local

# Non-root user
RUN useradd --create-home --shell /bin/false monitor
RUN mkdir -p /data/snapshots /tmp/snapshots && \
    chown -R monitor:monitor /data /tmp/snapshots

COPY monitor.py .

USER monitor

# Health check: verify the health file is recent (< 60s old)
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os,time; assert time.time() - os.path.getmtime('/tmp/healthy') < 60"

CMD ["python", "monitor.py"]
