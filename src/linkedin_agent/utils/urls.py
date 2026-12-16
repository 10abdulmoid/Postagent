"""URL checks for links that users ask the server to fetch."""

import ipaddress
import socket
from urllib.parse import urlparse


def is_public_http_url(url: str) -> bool:
    """
    True if the URL is http(s) and its host resolves only to public addresses.

    The server fetches article and feed URLs that any signed-in user submits, so
    this refuses loopback, private, link-local (cloud metadata) and similar
    addresses.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or None)
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not address.is_global:
            return False
    return bool(infos)
