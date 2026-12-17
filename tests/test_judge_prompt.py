"""The evidence blocks the judge reads, rendered from pool items."""

from datetime import date
from typing import Any, Dict, Optional

from indexer_utils.judge.evidence import SINCE, Evidence, PoolItem
from indexer_utils.judge.prompt import (
    base_rate_line,
    build_prompt,
    buzz_block,
    franchise_block,
    label_line,
    people_block,
)

DAY = 86400


def _item(title: str, added: bool, offered_at: Optional[int]) -> PoolItem:
    facts: Dict[str, Any] = {
        "title": title,
        "year": "2026",
        "genres": ["Drama"],
        "overview": "x" * 300,
        "people": [],
    }
    return PoolItem(uid=title.lower(), added=added, offered_at=offered_at, facts=facts)


def test_people_record_counts_offers_and_treats_the_rest_as_owned() -> None:
    people = {
        "Anne Hathaway": [
            _item("Mothers' Instinct", False, SINCE + DAY),
            _item("The Idea of You", True, SINCE + 2 * DAY),
            _item("Interstellar", True, None),  # library
            _item("Old Queue Add", True, SINCE - DAY),  # before SINCE: owned
            _item("Old Queue Skip", False, SINCE - DAY),  # before SINCE: dropped
        ],
        "Nobody": [],
        "Old Skips Only": [_item("Older Skip", False, SINCE - DAY)],
        "Newcomer": [_item("Library Only", True, None)],
    }
    assert people_block(people).splitlines() == [
        "- Anne Hathaway: offered 2, added 1 (The Idea of You), skipped 1 "
        "(Mothers' Instinct); owns 2 older titles (Interstellar; Old Queue Add)",
        "- Newcomer: never offered; owns 1 older titles (Library Only)",
    ]


def test_people_block_without_history() -> None:
    assert "none of these people" in people_block({"A": []})


def test_label_line_marks_library_and_offer_date() -> None:
    lib = label_line(_item("Heat", True, None), 0.812)
    offered = label_line(_item("Kindred", False, SINCE))
    assert lib.startswith("- Heat (2026) · Drama · library [sim 0.81]: ")
    assert lib.endswith("x" * 170)
    assert "offered 2026-02-22:" in offered


def test_franchise_block() -> None:
    facts = {"collection": {"id": 1, "name": "Mission Collection"}}
    assert (
        franchise_block("mv", facts, [])
        == "- Mission Collection: they have no other entries"
    )
    assert (
        franchise_block("mv", {"collection": None}, [])
        == "- not part of a franchise collection"
    )
    assert (
        franchise_block("mv", facts, [_item("Fallout", True, None)])
        == "- Fallout (2026): added"
    )


def test_base_rate_line() -> None:
    assert base_rate_line("mv", (40, 408)) == (
        "Of the 408 movies offered to them before today, they added 40 (10%)."
    )
    assert base_rate_line("tv", (0, 0)) == "No TV series have been offered to them yet."


def test_buzz_block_shows_failures_instead_of_dropping_them() -> None:
    text = buzz_block(
        {
            "search": {"query": "q", "results": []},
            "ratings": [],
            "wikipedia": {"error": "ConnectError: boom"},
            "articles": [{"url": "https://a.com", "error": "HTTP 403"}],
        }
    )
    assert text.splitlines() == [
        "Web search: no coverage in the last two years",
        "Ratings: none yet",
        "Wikipedia: failed (ConnectError: boom)",
        "Article https://a.com: failed (HTTP 403)",
    ]


def test_buzz_block_with_coverage() -> None:
    text = buzz_block(
        {
            "search": {
                "query": "q",
                "results": [{"date": "", "host": "variety.com", "title": "Review"}],
            },
            "ratings": ["IMDb 7.1 (900 votes)"],
            "wikipedia": {
                "article": "Heat (1995 film)",
                "lead": "Heat is a film.",
                "reception": "== Reception ==\nGood.",
            },
            "articles": [
                {"url": "https://variety.com/r", "excerpt": "A taut thriller."}
            ],
        }
    )
    assert "- undated variety.com: Review" in text
    assert "Ratings: IMDb 7.1 (900 votes)" in text
    assert "Wikipedia (Heat (1995 film)): Heat is a film." in text
    assert "Wikipedia reception/release section: == Reception ==\nGood." in text
    assert "Article https://variety.com/r: A taut thriller." in text


def test_build_prompt_sections_in_order() -> None:
    facts = {
        "title": "Heat",
        "original_title": "",
        "date": "1995-12-15",
        "year": "1995",
        "genres": ["Crime"],
        "original_language": "en",
        "countries": ["US"],
        "companies": [],
        "collection": None,
        "runtime": 170,
        "directors": ["Michael Mann"],
        "cast": ["Al Pacino"],
        "overview": "A cop hunts a thief.",
        "people": ["Al Pacino", "Michael Mann"],
    }
    ev = Evidence(base_rate=(1, 10), added=[], skipped=[], people={})
    buzz = {
        "search": {"query": "q", "results": []},
        "ratings": [],
        "wikipedia": {"note": "none"},
        "articles": [],
    }
    system, user = build_prompt(
        "mv", "Heat.1995.1080p", facts, ev, buzz, today=date(2026, 12, 16)
    )
    assert "Today is 2026-12-16." in system
    assert '{"verdict": "add|lean_add|lean_skip|skip"' in system
    headers = [line for line in user.splitlines() if line.isupper()]
    assert headers == [
        "BASE RATE",
        "ITEM",
        "MOST SIMILAR TITLES THEY ADDED",
        "MOST SIMILAR TITLES THEY SKIPPED WHEN OFFERED",
        "THEIR HISTORY WITH THESE PEOPLE",
        "FRANCHISE",
        "BUZZ AS OF TODAY",
    ]
    assert "Release name it arrived as: Heat.1995.1080p" in user
    assert "Director: Michael Mann" in user
