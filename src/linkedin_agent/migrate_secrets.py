"""
Encrypt plaintext LinkedIn tokens and re-encrypt older secrets with ENCRYPTION_KEY.

The app runs this automatically at startup. To run it by hand against the configured
database (DATABASE_URL, or the SQLite file at DB_PATH):

    python -m linkedin_agent.migrate_secrets
"""

import logging
import sys

from .config import settings
from .db import Database
from .utils.redact import install_log_redaction


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    install_log_redaction()
    problems = settings.config_problems()
    if problems:
        print("Refusing to run:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 1
    database = Database(settings.db_path, settings.database_url)
    try:
        counts = database.migrate_secrets()
    finally:
        database.close()
    print(
        f"Encrypted {counts['tokens_encrypted']} plaintext LinkedIn token(s), "
        f"re-encrypted {counts['secrets_reencrypted']} secret(s) with the current key, "
        f"{counts['unreadable']} unreadable (those users must sign in or save their key again)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
