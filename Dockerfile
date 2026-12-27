FROM aiogram/telegram-bot-api:latest AS tgapi

FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg aria2 ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir yt-dlp gallery-dl gdown
COPY --from=tgapi /usr/local/bin/telegram-bot-api /usr/local/bin/telegram-bot-api
WORKDIR /app
COPY bot.py entrypoint.sh /app/
RUN chmod +x /app/entrypoint.sh && mkdir -p /data/downloads /data/tgapi
ENV DATA_DIR=/data
CMD ["/app/entrypoint.sh"]
