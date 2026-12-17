"""Buzz: a failed web search fails the buzz; Wikipedia must be this title's article."""

from typing import Any, Dict, List

import httpx
import pytest

from indexer_utils.judge import buzz
from indexer_utils.judge.web import WebError

FACTS: Dict[str, Any] = {"title": "Obsession", "year": "2026", "tmdb_votes": 0}


def _wiki(monkeypatch: Any, pages: Dict[str, str]) -> List[str]:
    """Serve ``pages`` (article title -> extract); anything else is missing."""
    asked: List[str] = []
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        title = request.url.params["titles"]
        asked.append(title)
        page = (
            {"title": title, "extract": pages[title]}
            if title in pages
            else {"missing": ""}
        )
        return httpx.Response(200, json={"query": {"pages": {"1": page}}})

    def make(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(buzz, "AsyncClient", make)
    return asked


async def test_year_pinned_article_is_used(monkeypatch: Any) -> None:
    _wiki(
        monkeypatch,
        {"Obsession (2026 film)": "Obsession is a horror film.\n== Plot ==\nx"},
    )
    out = await buzz.wikipedia("Obsession", "2026", "mv")
    assert out["lead"] == "Obsession is a horror film."


async def test_unpinned_article_must_name_the_year(monkeypatch: Any) -> None:
    _wiki(
        monkeypatch,
        {"Obsession (film)": "Obsession is a 1976 thriller by Brian De Palma."},
    )
    out = await buzz.wikipedia("Obsession", "2026", "mv")
    assert "lead" not in out
    assert out["note"] == "no Wikipedia article found for this title"


async def test_unpinned_article_within_a_year_is_accepted(monkeypatch: Any) -> None:
    _wiki(
        monkeypatch, {"Obsession (film)": "Obsession is a 2025 American horror film."}
    )
    out = await buzz.wikipedia("Obsession", "2026", "mv")
    assert out["article"] == "Obsession (film)"


async def test_failed_web_search_fails_the_buzz(monkeypatch: Any) -> None:
    async def no_search(query: str, freshness: str) -> Any:
        raise WebError("BRAVE_API_KEY not configured")

    monkeypatch.setattr(buzz, "brave_search", no_search)
    with pytest.raises(buzz.BuzzError, match="BRAVE_API_KEY"):
        await buzz.research_buzz("mv", FACTS, {})


async def test_failed_article_is_kept_with_its_error(monkeypatch: Any) -> None:
    async def search(query: str, freshness: str) -> Any:
        return [
            {"title": "t", "url": "https://imdb.com/x", "host": "imdb.com", "date": ""},
            {"title": "t", "url": "https://a.com/r", "host": "a.com", "date": ""},
        ]

    async def fetch(url: str) -> str:
        raise WebError("HTTP 403 for https://a.com/r")

    monkeypatch.setattr(buzz, "brave_search", search)
    monkeypatch.setattr(buzz, "fetch_text", fetch)
    _wiki(monkeypatch, {})
    out = await buzz.research_buzz("mv", FACTS, {})
    assert out["articles"] == [
        {"url": "https://a.com/r", "error": "HTTP 403 for https://a.com/r"}
    ]
