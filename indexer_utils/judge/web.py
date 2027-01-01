"""Brave Search (the judge's buzz, the MCP ``web_search`` tool) and a guarded
static page fetch for the buzz.

The URLs fetched come from search results, while this process sits on the
Docker network next to Radarr, Sonarr, Authelia, Redis and Postgres, so
every target and every redirect hop must resolve to a public address.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlsplit

from decouple import config
from httpx import AsyncClient, HTTPError

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TIMEOUT = 20.0
MAX_REDIRECTS = 5


class WebError(RuntimeError):
    pass


class _TextExtractor(HTMLParser):
    """HTML -> readable plain text: drop scripts/styles, newline on blocks."""

    _SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "head"}
    _BLOCK = {
        "p", "div", "li", "tr", "td", "th", "ul", "ol", "table", "section",
        "article", "br", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5",
        "h6", "dd", "dt", "figcaption", "header", "footer", "main", "nav",
    }  # fmt: skip

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self._BLOCK:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._chunks.append(data)

    def text(self) -> str:
        raw = "".join(self._chunks)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        return raw.strip()


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    return parser.text()


async def _resolve(host: str, port: int) -> List[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return [str(info[4][0]) for info in infos]


async def blocked(url: str) -> Optional[str]:
    """Why ``url`` must not be fetched, or None when it's a public http(s) URL."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "url must be an absolute http(s) URL"
    host = parts.hostname
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = await _resolve(host, port)
    except (OSError, ValueError):
        return f"could not resolve {host}"
    if not addresses:
        return f"could not resolve {host}"
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            return f"refusing to fetch {host}: it resolves to a non-public address"
    return None


async def fetch_text(url: str) -> str:
    """A public page's readable text. Raises ``WebError``."""
    if reason := await blocked(url):
        raise WebError(reason)
    try:
        async with AsyncClient(
            timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT}
        ) as client:
            target = url
            for _ in range(MAX_REDIRECTS + 1):
                resp = await client.get(target)
                location = resp.headers.get("location")
                if not (resp.is_redirect and location):
                    break
                target = urljoin(target, location)
                if reason := await blocked(target):
                    raise WebError(f"redirect blocked: {reason}")
            else:
                raise WebError(f"too many redirects for {url}")
    except HTTPError as exc:
        raise WebError(f"{type(exc).__name__}: {exc}") from exc
    if resp.status_code >= 400:
        raise WebError(f"HTTP {resp.status_code} for {url}")
    return html_to_text(resp.text)


async def brave_search(
    query: str, freshness: Optional[str] = None, count: int = 10
) -> List[Dict[str, str]]:
    """Brave web results as ``{title, url, host, date, snippet}``; ``date`` is
    the page's age (YYYY-MM-DD) or "" when Brave has none. ``freshness`` is a
    Brave code (pd/pw/pm/py) or ``YYYY-MM-DDtoYYYY-MM-DD``; None searches all
    time. Raises ``WebError``."""
    api_key = config("BRAVE_API_KEY", default="")
    if not api_key:
        raise WebError("BRAVE_API_KEY not configured")
    params: Dict[str, Any] = {"q": query, "count": count, "text_decorations": "false"}
    if freshness is not None:
        params["freshness"] = freshness
    try:
        async with AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.get(
                BRAVE_ENDPOINT,
                params=params,
                headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            )
    except HTTPError as exc:
        raise WebError(f"brave search {type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise WebError(f"brave search HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError as exc:
        raise WebError(f"brave search returned non-JSON: {exc}") from exc
    out = []
    for r in (body.get("web") or {}).get("results") or []:
        age = (r.get("page_age") or "")[:10]
        out.append(
            {
                "title": r.get("title") or "",
                "url": r.get("url") or "",
                "host": urlsplit(r.get("url") or "").netloc,
                "date": age if re.match(r"\d{4}-\d{2}-\d{2}$", age) else "",
                "snippet": r.get("description") or "",
            }
        )
    return out
