"""Client for the webfetch service, which renders web pages in a real browser.

A rendered page is kept in Redis for a while, so reading further into it, or
switching between its screenshots and its text, doesn't load it again.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from decouple import config
from httpx import AsyncClient, HTTPError
from pydantic import BaseModel, ValidationError

from indexer_utils.judge.web import WebError
from indexer_utils.redis_client import (
    get_redis_client,
    redis_get_json,
    redis_set_json,
)

logger = logging.getLogger(__name__)

# The service's name on the compose network.
WEBFETCH_URL: str = config("WEBFETCH_URL", default="http://webfetch:9100")
# Above the service's own limits (15s queueing, 60s fetching, then closing the
# browser), so its explanation arrives first.
TIMEOUT = 100.0
CACHE_SECONDS = 15 * 60


class WebPage(BaseModel):
    """``screens`` are base64 WebP screenshots, top to bottom; empty for a document
    that isn't HTML. ``main`` is the text without navigation and overlays, None when
    that is no different from ``full``. ``captured`` is when it was loaded (UTC)."""

    url: str
    content_type: str
    title: str
    metadata: Dict[str, str]
    screens: List[str]
    main: Optional[str]
    full: str
    notes: List[str]
    captured: str


async def _load(url: str) -> WebPage:
    try:
        async with AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(f"{WEBFETCH_URL}/fetch", json={"url": url})
    except HTTPError as exc:
        raise WebError(f"the webfetch service did not answer: {exc!r}") from exc
    # RuntimeError, not ValueError: a reply this can't read is a mismatch between
    # the two services, which the caller can do nothing about.
    try:
        body: Dict[str, Any] = response.json()
        if response.status_code == 200:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            return WebPage.model_validate({**body, "captured": now})
        detail = body["detail"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"unreadable reply from webfetch (HTTP {response.status_code})"
        ) from exc
    if response.status_code == 502:
        raise WebError(detail)
    raise WebError(
        f"the webfetch service failed (HTTP {response.status_code}): {detail}"
    )


async def fetch_page(url: str, refresh: bool = False) -> WebPage:
    """``url`` as a browser shows it, from the cache unless ``refresh``. Raises
    ``WebError``."""
    key = f"webfetch:{hashlib.sha256(url.encode()).hexdigest()}"
    redis = get_redis_client()
    if not refresh:
        cached = await asyncio.to_thread(redis_get_json, redis, key)
        if cached is not None:
            try:
                return WebPage.model_validate(cached)
            except ValidationError as exc:
                logger.warning("reloading %s, cached in another format: %s", url, exc)
    page = await _load(url)
    await asyncio.to_thread(
        redis_set_json, redis, key, page.model_dump(), CACHE_SECONDS
    )
    return page
