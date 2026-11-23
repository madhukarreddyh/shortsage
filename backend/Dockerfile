FROM python:3.12-slim
WORKDIR /app

# System deps the pipeline shells out to (see backend/app/audio.py,
# render.py, combine.py — all call the ffmpeg/ffprobe binaries):
#   ffmpeg          transcoding, probing, audio extraction, rendering
#   fonts-noto-core caption/watermark fonts fallback: render.resolve_font()
#                   checks worker/fonts/ first, then /usr/share/fonts/truetype/noto
#   ca-certificates TLS for Gemini / OpenRouter / gateway calls
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-core ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# worker/fonts/ is the documented home for Noto caption fonts
# (render.resolve_font checks it first; in this image the repo root
# is /, so the path is /worker/fonts). Empty here; fonts are
# downloaded at runtime or fall back to the system Noto install above.
RUN mkdir -p /worker/fonts /app/data /app/data/connections
EXPOSE 8000
# Render (and most PaaS hosts) inject $PORT; default to 8000 locally.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
