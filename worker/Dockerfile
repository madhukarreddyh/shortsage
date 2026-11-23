# ShortSage worker image.
#
# WORKER ENTRYPOINT FINDING (verified 2026-11-22, Phase 7A deploy prep):
# There is NO standalone worker process in this codebase. The "worker"
# is a pair of threads that live INSIDE the FastAPI process:
#   - backend/app/queue.py: _worker() threads, started lazily by enqueue()
#   - backend/app/uploads.py:250: queue_mod.register_handler(process_job)
#     (registered at import time when main.py imports uploads_mod)
#   - backend/app/uploads.py: process_job() routes every job kind
#     (upload / analyze / render / combine) to the real pipeline step.
# The queue itself is in-memory (queue.py docstring), so a job enqueued
# by the API process is only visible to that same process. A separate
# container CANNOT drain jobs until the queue moves to Redis.
#
# This Dockerfile therefore builds the SAME image as backend/Dockerfile
# and runs the SAME entrypoint (uvicorn app.main:app). The worker
# service in docker-compose.yml / render.yaml is a warm standby that
# keeps the image buildable and the topology ready; it does NOT process
# jobs today. Real job processing happens in the backend container's
# queue threads. Do not "fix" this by inventing a worker script — the
# follow-up that makes this a real worker is the Redis queue migration
# (queue.py: "Phase 7 moves the queue to Redis, shared across
# instances"), after which this image gets a real worker command.
#
# Build context is the REPO ROOT (docker-compose.yml sets
# context: . / dockerfile: worker/Dockerfile) because the build needs
# backend/requirements.txt + backend/app/ from outside worker/.
FROM python:3.12-slim
WORKDIR /app

# Same system deps as backend/Dockerfile: the pipeline shells out to
# ffmpeg/ffprobe (audio.py, render.py, combine.py) and render.resolve_font()
# falls back to the system Noto fonts.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-core ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
# worker/fonts/ is the documented home for Noto caption fonts
# (render.resolve_font checks it first; repo root is / here).
RUN mkdir -p /worker/fonts
EXPOSE 8000
# Same entrypoint as the backend — see the header comment. This is
# intentional, not a copy-paste error.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
