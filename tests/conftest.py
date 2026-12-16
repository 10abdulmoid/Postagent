"""Test setup: settings are read at import time, so set the env first."""

import os
import tempfile

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only")
os.environ.setdefault("LINKEDIN_CLIENT_ID", "test-client-id")
os.environ.setdefault("LINKEDIN_CLIENT_SECRET", "test-client-secret")
os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "unused.db"))
