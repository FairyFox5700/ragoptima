# syntax=docker/dockerfile:1.7
# One image, several roles: API (`ragoptima serve`), worker (`ragoptima worker`), beat
# (`ragoptima beat`) and the one-shot migration job (`ragoptima db upgrade`).
#
# NOTE: written and statically validated, NOT built in the development environment (no Docker
# daemon there). See docs/DEVELOPMENT.md "Docker verification status".
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
# Pinned lockfile compiled with `uv pip compile` (see README "Dependencies"): runtime only.
COPY requirements.txt ./
RUN python -m venv /opt/venv && /opt/venv/bin/pip install -r requirements.txt
COPY pyproject.toml README.md ./
COPY src ./src
RUN /opt/venv/bin/pip install --no-deps .

FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="ragoptima" \
      org.opencontainers.image.description="RAG optimization platform (API / worker / beat)"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    RAGOPTIMA_DATA_DIR=/data

COPY --from=builder /opt/venv /opt/venv
RUN useradd --create-home --uid 10001 ragoptima \
    && mkdir -p /data && chown ragoptima /data
USER ragoptima
WORKDIR /home/ragoptima
VOLUME ["/data"]
EXPOSE 8000

# Liveness only (cheap, dependency-free). Readiness (database, schema, broker) is
# /health/ready; docker-compose.yml and orchestrator probes use that one.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3).status == 200 else 1)"

CMD ["ragoptima", "serve", "--host", "0.0.0.0", "--port", "8000"]
