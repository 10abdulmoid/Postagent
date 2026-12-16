"""Keep secrets out of log lines and error messages."""

import logging
import re

_PATTERNS = [
    # Groq / OpenAI-style API keys
    (re.compile(r"\b(gsk_|sk-)[A-Za-z0-9_\-]{8,}"), r"\1[REDACTED]"),
    # Authorization headers
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 [REDACTED]"),
    # LinkedIn access tokens (start with AQ and are long)
    (re.compile(r"\bAQ[A-Za-z0-9_\-]{40,}"), "[REDACTED_TOKEN]"),
    # Fernet ciphertext (not secret by itself, but no reason to log it)
    (re.compile(r"\bgAAAAA[A-Za-z0-9_\-=]{20,}"), "[REDACTED_CIPHERTEXT]"),
    # access_token=..., client_secret=..., api_key=... in query strings, JSON or dict reprs
    (
        re.compile(
            r"(?i)([\"']?(?:access_token|refresh_token|client_secret|api_key|password)[\"']?"
            r"\s*[:=]\s*[\"']?)[^\"'&\s,}]+"
        ),
        r"\1[REDACTED]",
    ),
    # Passwords in connection strings: scheme://user:password@host
    (re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^:/@\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
]


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


_installed = False


def install_log_redaction() -> None:
    """Redact every log record from every logger (ours, httpx, uvicorn...), once."""
    global _installed
    if _installed:
        return
    _installed = True
    base_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = base_factory(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            return record
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return record

    logging.setLogRecordFactory(factory)
