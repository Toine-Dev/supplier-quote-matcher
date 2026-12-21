# The HTTP API (supplier_quote_matcher.api). See decision 019 and compose.yaml.
#
# The project is installed editable at /app, uv's default. That matters:
# match, db and generate find eval/ and data/ through
# Path(__file__).resolve().parents[2], which is /app only while the code stays
# in /app/src. Secrets never enter the image; they arrive at runtime via
# compose's env_file.

# Python matches .python-version (3.13) and the host venv's patch (3.13.18).
ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# --- builder: resolve and install from uv.lock ------------------------------
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# Dependencies first: this layer is rebuilt only when the lock changes.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Then the project itself (uv_build needs README.md and LICENSE, named in
# pyproject.toml; tests/test_dockerfile.py checks this).
COPY README.md LICENSE ./
COPY src/ src/
COPY eval/ eval/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# --- runtime: same Python, no uv ---------------------------------------------
FROM ${PYTHON_IMAGE}

# The container user matches the host user (id -u / id -g = 1000), so files the
# API writes into the bind-mounted extraction cache stay owned by that user.
ARG UID=1000
ARG GID=1000
RUN groupadd --gid "${GID}" app \
    && useradd --uid "${UID}" --gid "${GID}" --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /app /app
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8000
# 0.0.0.0 inside the container so other services can reach it; compose
# publishes it on the host's 127.0.0.1 only.
CMD ["python", "-m", "supplier_quote_matcher.api", "--host", "0.0.0.0"]
