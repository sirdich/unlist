# syntax=docker/dockerfile:1
# unlist — self-hosted data-broker removal desk
#
# Build:  docker build -t unlist:0.1.9 .
# Run:    docker run -d -p 8787:8787 -v unlist-data:/data unlist:0.1.9
# TrueNAS SCALE 24.10+: see deploy/truenas-compose.yaml and README → TrueNAS.
FROM python:3.12-slim-bookworm

ARG UNLIST_VERSION=0.1.9
LABEL org.opencontainers.image.title="unlist" \
      org.opencontainers.image.description="Self-hosted data-broker removal desk — a local, free alternative to Incogni/DeleteMe" \
      org.opencontainers.image.version="${UNLIST_VERSION}" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UNLIST_DATA_DIR=/data \
    UNLIST_HOST=0.0.0.0 \
    UNLIST_PORT=8787 \
    TZ=UTC

# tzdata: honour the TZ env var. util-linux: setpriv, used by the entrypoint to
# drop root after fixing ownership of the /data volume.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata util-linux \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY unlist ./unlist
COPY docker/entrypoint.sh /usr/local/bin/unlist-entrypoint
RUN pip install --no-cache-dir ".[net]" \
 && chmod +x /usr/local/bin/unlist-entrypoint \
 && mkdir -p /data

# /data holds unlist.db: your profile, SMTP/IMAP credentials, cases, outbox.
VOLUME ["/data"]
EXPOSE 8787
STOPSIGNAL SIGTERM

# Inside the container the app listens on all interfaces of the container
# network (needed for the Docker healthcheck); loopback-only exposure is the
# job of the host port publish (compose files above).
ENV UNLIST_HOST=0.0.0.0
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["unlist-entrypoint"]
CMD ["unlist", "serve", "--host", "0.0.0.0", "--port", "8787"]
