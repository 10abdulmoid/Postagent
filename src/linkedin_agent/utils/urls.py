"""URL checks for links that users ask the server to fetch."""

from urllib.parse import urlparse

from .safe_fetch import FetchBlocked, check_url_shape, resolve_public


def is_public_http_url(url: str) -> bool:
    """
    True if the URL is http(s) and its host resolves only to public addresses.

    This is an early check for friendly error messages. The real protection is in
    safe_fetch, which re-checks every address at connect time, including after redirects.
    """
    try:
        host = check_url_shape(url)
        parsed = urlparse(url)
        resolve_public(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        return True
    except (FetchBlocked, ValueError):
        return False


def is_http_url(url: str) -> bool:
    """True for a well-formed http(s) URL, without any network lookup (safe for links we display)."""
    try:
        check_url_shape(url)
        return True
    except FetchBlocked:
        return False
