"""
Encryption for secrets stored in the database: users' LinkedIn access tokens and AI keys.

Keys come from ENCRYPTION_KEY (one or more comma-separated Fernet keys; the first one
encrypts, all of them decrypt). Older versions derived the key from SECRET_KEY; values
encrypted that way can still be read, and migrate_secrets() in db.py re-encrypts them.
Without ENCRYPTION_KEY (allowed only with APP_ENV=development) the SECRET_KEY-derived
key is used.
"""

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from .config import settings

# Every Fernet token starts with this (version byte 0x80, base64-encoded).
FERNET_PREFIX = "gAAAAA"


def _derived_from_secret_key() -> Optional[Fernet]:
    if not settings.secret_key:
        return None
    digest = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypting_keys() -> list[Fernet]:
    keys = [Fernet(k.encode("ascii")) for k in settings.encryption_keys()]
    if not keys:
        legacy = _derived_from_secret_key()
        if legacy is None:
            raise RuntimeError("Neither ENCRYPTION_KEY nor SECRET_KEY is set")
        keys = [legacy]
    return keys


def _decrypting_keys() -> list[Fernet]:
    keys = _encrypting_keys()
    legacy = _derived_from_secret_key()
    if settings.encryption_keys() and legacy is not None:
        keys.append(legacy)
    return keys


def encrypt(plaintext: str) -> str:
    return MultiFernet(_encrypting_keys()).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(ciphertext: str) -> Optional[str]:
    """Decrypt, or return None if no configured key can read it."""
    try:
        return MultiFernet(_decrypting_keys()).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, ValueError):
        return None


def is_current(ciphertext: str) -> bool:
    """True if the value is encrypted with the current (first) key."""
    try:
        _encrypting_keys()[0].decrypt(ciphertext.encode("ascii"))
        return True
    except (InvalidToken, UnicodeEncodeError, ValueError):
        return False


def looks_encrypted(value: str) -> bool:
    return value.startswith(FERNET_PREFIX)


def mask_secret(secret: Optional[str]) -> Optional[str]:
    """Only the last 4 characters, for showing a saved key back to its owner."""
    if not secret:
        return None
    return "••••" + secret[-4:] if len(secret) > 8 else "••••"
