"""Encryption for secrets stored in the database (users' AI API keys)."""

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from .config import settings


def _fernet(secret_key: Optional[str] = None) -> Fernet:
    secret = secret_key if secret_key is not None else settings.secret_key
    if not secret:
        raise RuntimeError("SECRET_KEY is not set")
    # Fernet needs a 32-byte url-safe base64 key; derive one from SECRET_KEY.
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plaintext: str, secret_key: Optional[str] = None) -> str:
    return _fernet(secret_key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(ciphertext: str, secret_key: Optional[str] = None) -> Optional[str]:
    """Decrypt, or return None if it was encrypted under a different SECRET_KEY."""
    try:
        return _fernet(secret_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return None
