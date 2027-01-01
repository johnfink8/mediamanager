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
from typing import Any, Dict, List, Optional, Tuple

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
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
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


def _wiki_titles(title: str, year: str, item_type: str) -> List[str]:
    if item_type == "mv":
        return [f"{title} ({year} film)", f"{title} (film)"]
    return [
        f"{title} ({year} TV series)",
        f"{title} (TV series)",
        f"{title} (miniseries)",
    ]


def _mentions_year(lead: str, year: str) -> bool:
    """A year-less article is this title's only if its lead names the year
    (±1: festival premieres and wide releases straddle years); otherwise it's
    likely an earlier film or series of the same name."""
    if not year.isdigit():
        return False
    return any(str(int(year) + d) in lead for d in (-1, 0, 1))


async def _enwiki_title(client: AsyncClient, wikidata_id: str) -> Optional[str]:
    """The English Wikipedia article Wikidata links to this title, if any."""
    resp = await client.get(WIKIDATA_API, params={
        "action": "wbgetentities", "ids": wikidata_id, "props": "sitelinks",
        "sitefilter": "enwiki", "format": "json",
    })  # fmt: skip
    resp.raise_for_status()
    body = resp.json()
    if "error" in body:
        # Wikidata reports bad ids and throttling as HTTP 200 with an error body.
        raise ValueError(f"Wikidata {wikidata_id}: {body['error'].get('code')}")
    entity = (body.get("entities") or {}).get(wikidata_id) or {}
    title = ((entity.get("sitelinks") or {}).get("enwiki") or {}).get("title")
    return str(title) if title else None


async def _article_text(client: AsyncClient, article: str) -> Optional[Tuple[str, str]]:
    """(resolved title, plain text) of an article, or None when it's missing."""
    resp = await client.get(WIKI_API, params={
        "action": "query", "prop": "extracts", "explaintext": 1,
        "titles": article, "redirects": 1, "format": "json",
    })  # fmt: skip
    resp.raise_for_status()
    pages = (resp.json().get("query") or {}).get("pages") or {}
    page: Dict[str, Any] = next(iter(pages.values()), {})
    text = page.get("extract") or ""
    if "missing" in page or not text:
        return None
    return str(page.get("title") or article), text


def _lead(text: str) -> str:
    return text.split("\n==", 1)[0].strip()[:700]


def _misfit(asked: str, found: Tuple[str, str], year: str) -> Optional[str]:
    """Why the article ``asked`` for, resolved to ``found``, isn't this
    title's, or None when it is. A redirect counts only when it lands on an
    article named for the year: adaptations' titles often redirect into the
    source novel's or franchise's article, whose lead names many years."""
    resolved, text = found
    named = f"({year}" in resolved
    if resolved != asked:
        return None if named else f"redirects to {resolved!r}"
    if named or _mentions_year(_lead(text), year):
        return None
    return f"doesn't name {year}"


def _summary(article: str, text: str) -> Dict[str, Any]:
    m = _SECTION.search(text)
    return {
        "article": article,
        "lead": _lead(text),
        "reception": text[m.start() : m.start() + 1500].strip() if m else "",
    }


async def wikipedia(
    title: str, year: str, item_type: str, wikidata_id: str = ""
) -> Dict[str, Any]:
    """The title's article: the one Wikidata links when TMDB gives its id,
    else the first disambiguated title that exists. Either must fit the year
    (``_misfit``): TMDB's Wikidata ids are crowd-edited, and a remake's guessed
    title is often the original's article."""
    try:
        async with AsyncClient(timeout=20.0, headers=WIKI_UA) as client:
            linked = await _enwiki_title(client, wikidata_id) if wikidata_id else None
            if linked:
                found = await _article_text(client, linked)
                why = _misfit(linked, found, year) if found else "is missing"
                if found and not why:
                    return _summary(*found)
                logger.warning(
                    "buzz: %r's Wikidata link %r %s; not using it", title, linked, why
                )
            for candidate in _wiki_titles(title, year, item_type):
                found = await _article_text(client, candidate)
                if found and not _misfit(candidate, found, year):
                    return _summary(*found)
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
    # Stored in the ``ai`` block, which the MCP list tools return whole, so the
    # snippets are left out.
    kept = [{k: r[k] for k in ("title", "url", "host", "date")} for r in results]
    search = {"query": query, "results": kept}
    urls = [r["url"] for r in results if not any(h in r["host"] for h in SKIP_HOSTS)][
        :ARTICLES
    ]
    wiki, *articles = await asyncio.gather(
        wikipedia(title, year, item_type, facts.get("wikidata_id") or ""),
        *(article(u, title) for u in urls),
    )
    return {
        "date": today.isoformat(),
        "search": search,
        "ratings": ratings(item_type, attrs, facts),
        "wikipedia": wiki,
        "articles": articles,
    }
