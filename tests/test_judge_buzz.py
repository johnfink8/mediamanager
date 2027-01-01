"""Buzz: a failed web search fails the buzz; Wikipedia must be this title's article."""

from typing import Any, Dict, List, Mapping

import httpx
import pytest

from indexer_utils.judge import buzz
from indexer_utils.judge.web import WebError

FACTS: Dict[str, Any] = {"title": "Obsession", "year": "2026", "tmdb_votes": 0}


def _wiki(
    monkeypatch: Any,
    pages: Dict[str, str],
    sitelinks: Mapping[str, str] = {},
    redirects: Mapping[str, str] = {},
) -> List[str]:
    """Serve ``pages`` (article title -> extract), Wikidata's ``sitelinks``
    (id -> enwiki title, or ``"ERROR"`` for an error body) and ``redirects``
    (title -> target); anything else is missing."""
    asked: List[str] = []
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.wikidata.org":
            qid = request.url.params["ids"]
            asked.append(qid)
            if sitelinks.get(qid) == "ERROR":
                return httpx.Response(200, json={"error": {"code": "maxlag"}})
            links = {"enwiki": {"title": sitelinks[qid]}} if qid in sitelinks else {}
            return httpx.Response(
                200, json={"entities": {qid: {"id": qid, "sitelinks": links}}}
            )
        title = request.url.params["titles"]
        asked.append(title)
        title = redirects.get(title, title)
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


async def test_wikidata_link_finds_an_undisambiguated_article(
    monkeypatch: Any,
) -> None:
    asked = _wiki(
        monkeypatch,
        {"The Boroughs": "The Boroughs is a 2026 American science fiction series."},
        sitelinks={"Q131538168": "The Boroughs"},
    )
    out = await buzz.wikipedia("The Boroughs", "2026", "tv", "Q131538168")
    assert out["article"] == "The Boroughs"
    assert asked == ["Q131538168", "The Boroughs"]


async def test_wikidata_link_to_another_year_is_not_used(monkeypatch: Any) -> None:
    _wiki(
        monkeypatch,
        {"Obsession (film)": "Obsession is a 1976 thriller by Brian De Palma."},
        sitelinks={"Q1": "Obsession (film)"},
    )
    out = await buzz.wikipedia("Obsession", "2026", "mv", "Q1")
    assert out == {"note": "no Wikipedia article found for this title"}


async def test_wikidata_link_that_redirects_is_not_used(monkeypatch: Any) -> None:
    asked = _wiki(
        monkeypatch,
        {"Shogun (novel)": "Shogun is a 1975 novel; a 2026 series adapts it."},
        sitelinks={"Q2": "Shogun (2026 TV series)"},
        redirects={"Shogun (2026 TV series)": "Shogun (novel)"},
    )
    out = await buzz.wikipedia("Shogun", "2026", "tv", "Q2")
    assert out == {"note": "no Wikipedia article found for this title"}
    assert asked[:2] == ["Q2", "Shogun (2026 TV series)"]


async def test_wikidata_error_body_is_a_failed_lookup(monkeypatch: Any) -> None:
    _wiki(monkeypatch, {}, sitelinks={"Q3": "ERROR"})
    out = await buzz.wikipedia("Gordon", "2026", "tv", "Q3")
    assert out == {"error": "ValueError: Wikidata Q3: maxlag"}


async def test_no_enwiki_link_falls_back_to_guessed_titles(monkeypatch: Any) -> None:
    asked = _wiki(
        monkeypatch,
        {"Gordon (2026 TV series)": "Gordon is a Spanish crime drama."},
        sitelinks={},
    )
    out = await buzz.wikipedia("Gordon", "2026", "tv", "Q141805540")
    assert out["article"] == "Gordon (2026 TV series)"
    assert asked[0] == "Q141805540"


async def test_failed_web_search_fails_the_buzz(monkeypatch: Any) -> None:
    async def no_search(query: str, freshness: str) -> Any:
        raise WebError("BRAVE_API_KEY not configured")

    monkeypatch.setattr(buzz, "brave_search", no_search)
    with pytest.raises(buzz.BuzzError, match="BRAVE_API_KEY"):
        await buzz.research_buzz("mv", FACTS, {})


async def test_failed_article_is_kept_with_its_error(monkeypatch: Any) -> None:
    async def search(query: str, freshness: str) -> Any:
        return [
            {
                "title": "t",
                "url": "https://imdb.com/x",
                "host": "imdb.com",
                "date": "",
                "snippet": "s",
            },
            {
                "title": "t",
                "url": "https://a.com/r",
                "host": "a.com",
                "date": "",
                "snippet": "s",
            },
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
    assert all("snippet" not in r for r in out["search"]["results"])
