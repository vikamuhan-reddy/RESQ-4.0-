# RESQ: one container, one process (live updates, Telegram polling and the cache live in it; run ONE instance)
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    RESQ_DB_PATH=/data/resq.db RESQ_RECORDINGS_DIR=/data/recordings BAND_STATE_PATH=/data/band_agent.json \
    TRUST_PROXY=1 PORT=8000
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY static ./static
COPY scripts ./scripts
RUN mkdir -p /data && useradd --create-home resq && chown resq /data
USER resq
VOLUME ["/data"]
EXPOSE 8000
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
