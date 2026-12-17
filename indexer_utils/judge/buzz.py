"""The web's take on a title today: search coverage, ratings, Wikipedia, and
the text of the top few reviews.

The web search is required: when it fails (no key, quota, outage) the whole
buzz fails with ``BuzzError`` and the judgement is retried later, since a
verdict without it would read as "no coverage". Wikipedia and article
failures are logged and still reach the judge as "failed: …".
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Tuple

from httpx import AsyncClient, HTTPError

from .web import WebError, brave_search, fetch_text

logger = logging.getLogger(__name__)

SEARCH_WINDOW_DAYS = 730
ARTICLES = 3
# Pages a static fetch can't read usefully, or that aren't coverage.
SKIP_HOSTS = (
    "imdb.com", "wikipedia.org", "youtube.com", "youtu.be", "tiktok.com",
    "instagram.com", "facebook.com", "x.com", "twitter.com",
)  # fmt: skip
WIKI_API = "https://en.wikipedia.org/w/api.php"
# Wikimedia's robot policy 403s API clients whose User-Agent carries no contact.
WIKI_UA = {"User-Agent": "mediamanager/1.0 (https://github.com/johnfink8/mediamanager)"}
_SECTION = re.compile(
    r"^==+ *(Reception|Critical response|Critical reception|Release) *==+$", re.M
)


def ratings(item_type: str, attrs: Dict[str, Any], facts: Dict[str, Any]) -> List[str]:
    """Ratings from the arr lookup at ingest plus TMDB's vote."""
    out = []
    if item_type == "mv":
        if attrs.get("imdbuser_value"):
            out.append(
                f"IMDb {attrs['imdbuser_value']} ({attrs.get('imdbuser_votes') or 0} votes)"
            )
        if attrs.get("rottenTomatoesuser_value"):
            out.append(f"Rotten Tomatoes {attrs['rottenTomatoesuser_value']}%")
        if attrs.get("metacriticuser_value"):
            out.append(f"Metacritic {attrs['metacriticuser_value']}")
    elif attrs.get("rating_value"):
        out.append(
            f"Sonarr {attrs['rating_value']} ({attrs.get('rating_votes') or 0} votes)"
        )
    if facts.get("tmdb_votes"):
        out.append(f"TMDB {facts['tmdb_rating']} ({facts['tmdb_votes']} votes)")
    return out


class BuzzError(RuntimeError):
    pass


def _wiki_titles(title: str, year: str, item_type: str) -> List[Tuple[str, bool]]:
    """Article titles to try, each flagged with whether its name pins the year."""
    if item_type == "mv":
        return [(f"{title} ({year} film)", True), (f"{title} (film)", False)]
    return [
        (f"{title} ({year} TV series)", True),
        (f"{title} (TV series)", False),
        (f"{title} (miniseries)", False),
    ]


def _mentions_year(lead: str, year: str) -> bool:
    """A year-less article is this title's only if its lead names the year
    (±1: festival premieres and wide releases straddle years); otherwise it's
    likely an earlier film or series of the same name."""
    if not year.isdigit():
        return False
    return any(str(int(year) + d) in lead for d in (-1, 0, 1))


async def wikipedia(title: str, year: str, item_type: str) -> Dict[str, Any]:
    try:
        async with AsyncClient(timeout=20.0, headers=WIKI_UA) as client:
            for candidate, pinned in _wiki_titles(title, year, item_type):
                resp = await client.get(WIKI_API, params={
                    "action": "query", "prop": "extracts", "explaintext": 1,
                    "titles": candidate, "redirects": 1, "format": "json",
                })  # fmt: skip
                resp.raise_for_status()
                pages = (resp.json().get("query") or {}).get("pages") or {}
                page: Dict[str, Any] = next(iter(pages.values()), {})
                text = page.get("extract") or ""
                if "missing" in page or not text:
                    continue
                lead = text.split("\n==", 1)[0].strip()
                if not pinned and not _mentions_year(lead[:700], year):
                    continue
                m = _SECTION.search(text)
                section = text[m.start() : m.start() + 1500].strip() if m else ""
                return {
                    "article": page.get("title"),
                    "lead": lead[:700],
                    "reception": section,
                }
    except (HTTPError, ValueError) as exc:
        logger.warning("buzz: Wikipedia lookup for %r failed: %s", title, exc)
        return {"error": f"{type(exc).__name__}: {exc}"}
    return {"note": "no Wikipedia article found for this title"}


async def article(url: str, title: str) -> Dict[str, Any]:
    try:
        text = await fetch_text(url)
    except WebError as exc:
        logger.warning("buzz: fetching %s failed: %s", url, exc)
        return {"url": url, "error": str(exc)}
    anchor = text.lower().find(title.lower().split(":")[0])
    start = max(0, anchor - 100) if anchor >= 0 else 0
    return {"url": url, "excerpt": text[start : start + 1200].strip()}


async def research_buzz(
    item_type: str, facts: Dict[str, Any], attrs: Dict[str, Any]
) -> Dict[str, Any]:
    today = date.today()
    start = today - timedelta(days=SEARCH_WINDOW_DAYS)
    title, year = facts["title"], facts["year"]
    query = (
        f"{title} {year} movie review"
        if item_type == "mv"
        else f"{title} TV series review"
    )
    try:
        results = await brave_search(query, f"{start}to{today}")
    except WebError as exc:
        raise BuzzError(f"web search failed: {exc}") from exc
    search = {"query": query, "results": results}
    urls = [r["url"] for r in results if not any(h in r["host"] for h in SKIP_HOSTS)][
        :ARTICLES
    ]
    wiki, *articles = await asyncio.gather(
        wikipedia(title, year, item_type), *(article(u, title) for u in urls)
    )
    return {
        "date": today.isoformat(),
        "search": search,
        "ratings": ratings(item_type, attrs, facts),
        "wikipedia": wiki,
        "articles": articles,
    }
