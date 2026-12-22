"""Shared HTTP client with browser headers and retry/backoff."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from kmetijska.config import BROWSER_HEADERS

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def create_http_client(timeout: float = 30.0) -> httpx.Client:
    """Create a pooled httpx client configured for Slovenian gov.si endpoints."""
    return httpx.Client(
        headers=BROWSER_HEADERS,
        timeout=httpx.Timeout(timeout, connect=15.0),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=8),
    )


def get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    retries: int = 3,
    backoff_base: float = 2.0,
) -> httpx.Response:
    """Perform a GET request with exponential backoff on transient failures."""
    last_exc: Exception | None = None

    for attempt in range(retries):
        try:
            response = client.get(url, params=params)
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < retries - 1:
                delay = backoff_base ** (attempt + 1)
                retry_after = response.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                logger.warning(
                    "HTTP %s for %s (attempt %d/%d), retrying in %.1fs",
                    response.status_code,
                    url,
                    attempt + 1,
                    retries,
                    delay,
                )
                time.sleep(delay)
                continue
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            # Do not retry client errors such as 400, 403, 404, 407.
            if exc.response.status_code not in RETRYABLE_STATUS_CODES:
                raise
            last_exc = exc
            if attempt < retries - 1:
                delay = backoff_base ** (attempt + 1)
                time.sleep(delay)
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt < retries - 1:
                delay = backoff_base ** (attempt + 1)
                logger.warning(
                    "Transport error for %s (attempt %d/%d): %s; retrying in %.1fs",
                    url,
                    attempt + 1,
                    retries,
                    exc,
                    delay,
                )
                time.sleep(delay)

    assert last_exc is not None
    raise last_exc
