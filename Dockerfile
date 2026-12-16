FROM python:3.11-slim

WORKDIR /app

# Install the app and its dependencies
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

# SQLite lives here; mount a persistent volume at /app/data in production
RUN mkdir -p /app/data

EXPOSE 8000

# Most hosts set $PORT; default to 8000 locally. Keep one worker so the
# background scheduler runs once.
CMD ["sh", "-c", "uvicorn linkedin_agent.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
