FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tzdata && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "aiohttp>=3.10,<4"
WORKDIR /app
COPY app/ /app/
ENV PYTHONUNBUFFERED=1
USER 1000:1000
