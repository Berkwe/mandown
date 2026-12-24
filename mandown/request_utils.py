import atexit
import threading
from typing import Any

import httpx

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"  # noqa: E501
API_USER_AGENT = "Mandown/1.12.2"

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: httpx.Client | None = None

_DEFAULT_LIMITS = httpx.Limits(
    max_connections=64,
    max_keepalive_connections=32,
    keepalive_expiry=60.0,
)


def _normalize_timeout(timeout: float | tuple[float, float] | httpx.Timeout) -> httpx.Timeout:
    if isinstance(timeout, httpx.Timeout):
        return timeout
    if isinstance(timeout, tuple):
        connect, read = timeout
        return httpx.Timeout(read, connect=connect)
    return httpx.Timeout(timeout)


def get_http_client() -> httpx.Client:
    """Return a process-wide thread-safe HTTP/2 client with connection pooling."""
    global _SHARED_CLIENT
    client = _SHARED_CLIENT
    if client is not None and not client.is_closed:
        return client
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                http2=True,
                follow_redirects=True,
                limits=_DEFAULT_LIMITS,
                timeout=httpx.Timeout(20.0, connect=10.0),
            )
        return _SHARED_CLIENT


def create_async_http_client(
    *,
    timeout: float | tuple[float, float] = 20.0,
    max_connections: int = 32,
    headers: dict[str, str] | None = None,
) -> httpx.AsyncClient:
    """Create a pooled HTTP/2 async client for high-concurrency fetches/downloads."""
    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_connections,
        keepalive_expiry=60.0,
    )
    return httpx.AsyncClient(
        http2=True,
        follow_redirects=True,
        limits=limits,
        timeout=_normalize_timeout(timeout),
        headers=headers,
    )


def close_shared_http_client() -> None:
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT.close()
        _SHARED_CLIENT = None


atexit.register(close_shared_http_client)


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float | tuple[float, float] = 20.0,
) -> httpx.Response:
    """Perform a pooled HTTP/2 GET request via the shared client."""
    return get_http_client().get(
        url,
        headers=headers,
        params=params,
        timeout=_normalize_timeout(timeout),
    )


class requests:
    @staticmethod
    def get(
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] = 10.0,
    ) -> httpx.Response:
        merged_headers = {"User-Agent": USER_AGENT}
        if headers:
            merged_headers.update(headers)
        return http_get(url, headers=merged_headers, params=params, timeout=timeout)
