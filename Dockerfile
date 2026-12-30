FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# libgl1 / libglib2.0-0 are needed by OpenCV
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Tectonic, a self-contained TeX engine, so circuit drawings can be previewed (backend/circuits/render.py).
# The download is pinned to a version and checked against its SHA-256; the build stops if they differ.
# To upgrade: set TECTONIC_VERSION, download that release's x86_64-unknown-linux-musl tarball yourself,
# run `shasum -a 256` on it, and put the result in TECTONIC_SHA256.
# TECTONIC_CACHE_DIR is filled at build time (see the last RUN below), so a running instance never
# downloads TeX packages.
ARG TECTONIC_VERSION=0.17.0
ARG TECTONIC_SHA256=8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7
ENV TECTONIC_CACHE_DIR=/opt/tectonic-cache
RUN test -n "${TECTONIC_SHA256}" || { echo "Set TECTONIC_SHA256 in the Dockerfile (see the comment above it)." >&2; exit 1; } \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL -o /tmp/tectonic.tar.gz "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40${TECTONIC_VERSION}/tectonic-${TECTONIC_VERSION}-x86_64-unknown-linux-musl.tar.gz" \
    && echo "${TECTONIC_SHA256}  /tmp/tectonic.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/tectonic.tar.gz -C /usr/local/bin \
    && rm /tmp/tectonic.tar.gz \
    && apt-get purge -y curl && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only torch keeps the image far smaller than the default CUDA wheels.
RUN pip install torch==2.7.0 torchvision==0.22.0 --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Compiles a sample with every kind of part. This fills the Tectonic package cache and fails the build
# if nothing can be rendered, so a broken install never reaches Cloud Run.
RUN python -m backend.circuits.render

# Scale-to-zero defaults (Cloud Run): run each job inside the request that created it
# instead of in a background thread. Override both for an always-on host.
ENV RUN_JOBS_INLINE=1 \
    RUN_WORKER_IN_PROCESS=0

# One gunicorn process, several request threads.
CMD ["sh", "-c", "exec gunicorn backend.wsgi:app --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 8 --timeout 600"]
