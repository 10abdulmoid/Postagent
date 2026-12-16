"""
Fetching URLs that users supply (articles, feeds, links inside feeds) without SSRF.

Every TCP connection goes through _PublicOnlyBackend, which resolves the host itself,
refuses the connection if any address is not public, and connects to the address it
checked. Because the check happens at connect time it also covers every redirect hop
and DNS rebinding (a name that resolves to a public address when checked and a private
one when fetched). Responses are read with a timeout, an overall deadline and a size cap.
"""

import functools
import ipaddress
import logging
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import certifi
import httpcore
import httpx

logger = logging.getLogger(__name__)

MAX_URL_LENGTH = 2048
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
DEFAULT_DEADLINE_SECONDS = 20.0
MAX_REDIRECTS = 5

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class FetchBlocked(Exception):
    """The URL or an address it resolves to is not allowed."""


class FetchFailed(Exception):
    """The fetch could not be completed (network error, timeout, too large...)."""


def is_public_ip(value: str) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped or address.sixtofour
        if mapped is not None:
            return is_public_ip(str(mapped))
        if address.teredo is not None:
            return False
    return address.is_global and not (
        address.is_multicast
        or address.is_loopback
        or address.is_link_local
        or address.is_private
        or address.is_reserved
        or address.is_unspecified
    )


def check_url_shape(url: str) -> str:
    """Scheme, host and length checks that need no network. Returns the hostname."""
    if not url or len(url) > MAX_URL_LENGTH:
        raise FetchBlocked("URL is empty or too long")
    try:
        parsed = urlparse(url)
    except ValueError as e:
        raise FetchBlocked("URL could not be parsed") from e
    if parsed.scheme not in ("http", "https"):
        raise FetchBlocked("Only http and https URLs are allowed")
    if not parsed.hostname:
        raise FetchBlocked("URL has no host")
    if parsed.username or parsed.password:
        raise FetchBlocked("URLs with credentials are not allowed")
    return parsed.hostname


def resolve_public(host: str, port: int) -> list[str]:
    """Resolve host and return its addresses, or raise if any of them is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, ValueError) as e:
        raise FetchBlocked(f"Could not resolve {host}") from e
    addresses = [info[4][0] for info in infos]
    if not addresses:
        raise FetchBlocked(f"Could not resolve {host}")
    for address in addresses:
        if not is_public_ip(address):
            raise FetchBlocked(f"{host} resolves to a non-public address")
    return addresses


class _PublicOnlyBackend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = resolve_public(host, port)
        except FetchBlocked as e:
            # httpcore turns ConnectError into httpx.ConnectError; keep the reason.
            raise httpcore.ConnectError(f"blocked: {e}") from e
        # TLS still verifies the certificate against the original host name.
        return super().connect_tcp(addresses[0], port, timeout, local_address, socket_options)


@functools.lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext:
    # Loading the CA bundle takes about a second, so build the context once.
    return ssl.create_default_context(cafile=certifi.where())


def _client(timeout: httpx.Timeout) -> httpx.Client:
    context = _ssl_context()
    transport = httpx.HTTPTransport(verify=context, trust_env=False, retries=0)
    transport._pool = httpcore.ConnectionPool(  # swap in the address-checking backend
        ssl_context=context,
        network_backend=_PublicOnlyBackend(),
        max_connections=4,
    )
    return httpx.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=True,
        max_redirects=MAX_REDIRECTS,
        trust_env=False,
        headers=BROWSER_HEADERS,
    )


@dataclass
class FetchResult:
    status_code: int
    url: str  # final URL after redirects
    content: bytes
    encoding: Optional[str]
    truncated: bool

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")


def safe_get(
    url: str,
    *,
    max_bytes: int,
    truncate: bool = True,
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    headers: Optional[dict] = None,
) -> FetchResult:
    """
    GET a user-supplied URL safely.

    With truncate=True a body over max_bytes is cut off; with truncate=False it is an error.
    Raises FetchBlocked for disallowed URLs/addresses and FetchFailed for everything else.
    """
    check_url_shape(url)
    started = time.monotonic()
    try:
        with _client(timeout) as client:
            with client.stream("GET", url, headers=headers) as response:
                declared = response.headers.get("content-length")
                if not truncate and declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchFailed("Response is too large")
                chunks, size, truncated = [], 0, False
                for chunk in response.iter_bytes():
                    if time.monotonic() - started > deadline_seconds:
                        raise FetchFailed("Took too long to download")
                    size += len(chunk)
                    if size > max_bytes:
                        if not truncate:
                            raise FetchFailed("Response is too large")
                        chunks.append(chunk[: max_bytes - (size - len(chunk))])
                        truncated = True
                        break
                    chunks.append(chunk)
                return FetchResult(
                    status_code=response.status_code,
                    url=str(response.url),
                    content=b"".join(chunks),
                    encoding=response.encoding,
                    truncated=truncated,
                )
    except httpx.ConnectError as e:
        if "blocked:" in str(e):
            raise FetchBlocked(str(e).split("blocked:", 1)[1].strip()) from e
        raise FetchFailed("Could not connect") from e
    except httpx.TooManyRedirects as e:
        raise FetchFailed("Too many redirects") from e
    except httpx.UnsupportedProtocol as e:
        raise FetchBlocked("Redirected to a URL that is not http(s)") from e
    except httpx.TimeoutException as e:
        raise FetchFailed("Timed out") from e
    except httpx.HTTPError as e:
        raise FetchFailed(f"HTTP error: {type(e).__name__}") from e
