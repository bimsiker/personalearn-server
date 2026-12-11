# PersonaLearn API and worker image.
#   API:    docker run -p 8000:8000 --env-file .env personalearn-server
#   Worker: docker run --env-file .env personalearn-server arq app.worker.WorkerSettings
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
RUN useradd --create-home --uid 10001 app

# Dependencies first (from pyproject.toml), so code changes don't reinstall them.
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY app ./app
RUN mkdir -p uploads logs && chown -R app:app uploads logs
USER app

# Production defaults; anything in --env-file / the platform's settings wins.
ENV APP_ENV=production \
    LOG_TO_FILE=false \
    LOG_FORMAT=json \
    PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health', timeout=4)"

# --proxy-headers: hosting platforms terminate HTTPS in front of the app.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
