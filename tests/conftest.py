"""Test setup: settings are read at import time, so set the env first."""

import os
import tempfile

import pytest

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only")
# A fixed, valid Fernet key used only by the tests.
os.environ.setdefault("ENCRYPTION_KEY", "q2Xb2cXl8m1J5jYQ8W8n1cO3U0rjQ8m2yQe9p0kq3Vc=")
os.environ.setdefault("LINKEDIN_CLIENT_ID", "test-client-id")
os.environ.setdefault("LINKEDIN_CLIENT_SECRET", "test-client-secret")
os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "unused.db"))


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Rate-limit counters are process-wide; start every test from zero."""
    from linkedin_agent.ratelimit import limiter

    limiter.reset()
    yield
    limiter.reset()


POSTGRES_URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES_URL, reason="set TEST_DATABASE_URL to run"),
        ),
    ]
)
def db(request, tmp_path, monkeypatch):
    """Every test using it runs on SQLite, and on Postgres when TEST_DATABASE_URL is set."""
    from linkedin_agent import main
    from linkedin_agent.db import Database

    if request.param == "postgres":
        database = Database(database_url=POSTGRES_URL)
        with database._connect() as conn:
            conn.execute("TRUNCATE users, feeds, drafts, posted RESTART IDENTITY CASCADE")
    else:
        database = Database(str(tmp_path / "test.db"))
    monkeypatch.setattr(main, "db", database)
    # Tests use made-up hosts; the guard itself is tested separately.
    monkeypatch.setattr(main, "is_public_http_url", lambda url: True)
    yield database
    database.close()
