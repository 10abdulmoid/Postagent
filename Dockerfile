FROM python:3.11-slim

WORKDIR /app

# The base image's pip and setuptools have known vulnerabilities (pip-audit); upgrade them.
RUN pip install --no-cache-dir --upgrade pip setuptools

# Install the app and its dependencies
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

# Run as an unprivileged user. SQLite (local use only) lives in /app/data;
# mount a persistent volume there if you use it.
RUN useradd --create-home --uid 10001 app && mkdir -p /app/data && chown app:app /app/data
USER app

EXPOSE 8000

# Most hosts set $PORT; default to 8000 locally. Keep one worker so the
# background scheduler (and the in-memory rate limits) run once.
CMD ["sh", "-c", "uvicorn linkedin_agent.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-server-header"]
