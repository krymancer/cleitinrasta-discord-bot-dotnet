# yt-dlp behind a small HTTP server: the fallback for Lavalink's YouTube plugin. See docs/youtube-playback.md.
FROM python:3.13-alpine

# node runs YouTube's player JavaScript for yt-dlp; ffmpeg converts HLS downloads.
RUN apk add --no-cache nodejs ffmpeg \
    && pip install --no-cache-dir --only-binary :all: --target /opt/yt-dlp "yt-dlp[default]>=2026.12.1.dev0" \
    && mkdir /data && chown nobody:nobody /data

COPY server.py /app/server.py

ENV HOME=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
USER nobody
CMD ["python", "/app/server.py"]
