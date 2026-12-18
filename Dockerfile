FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 STEUER_ROOT=/app PATH=/app/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
COPY src ./src
# Exactly the versions of uv.lock. uv itself is only needed here and does not stay in the image.
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.19,source=/uv,target=/bin/uv \
    uv sync --frozen --no-dev --no-editable --no-cache --compile-bytecode && useradd --uid 1000 steuer
USER steuer
CMD ["steuer", "worker"]
