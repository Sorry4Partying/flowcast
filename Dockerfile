# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[highs,viz]" && useradd --create-home flowcast
USER flowcast

# Runs offline by default; pass -e XAI_API_KEY=... to use Grok.
ENTRYPOINT ["flowcast"]
CMD ["demo"]
