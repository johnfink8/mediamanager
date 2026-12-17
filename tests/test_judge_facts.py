"""TMDB records -> the compact facts every row carries for the judge."""

from typing import Any, Dict

import pytest
import requests

from indexer_utils.judge import facts as facts_mod
from indexer_utils.judge.facts import (
    FactsError,
    FactsNotFound,
    build_facts,
    embed_text,
)

MOVIE: Dict[str, Any] = {
    "id": 949,
    "title": "Heat",
    "original_title": "Heat",
    "release_date": "1995-12-15",
    "genres": [{"name": "Crime"}, {"name": "Thriller"}],
    "overview": "A cop\nhunts a thief.",
    "original_language": "en",
    "production_countries": [{"iso_3166_1": "US"}],
    "production_companies": [{"name": f"Co {i}"} for i in range(6)],
    "belongs_to_collection": None,
    "runtime": 170,
    "vote_average": 7.9,
    "vote_count": 7000,
    "external_ids": {"imdb_id": "tt0113277", "wikidata_id": "Q492081"},
    "credits": {
        "cast": [{"name": f"Actor {i}"} for i in range(12)],
        "crew": [
            {"name": "Michael Mann", "job": "Director"},
            {"name": "Someone", "job": "Editor"},
        ],
    },
}

SERIES: Dict[str, Any] = {
    "id": 1396,
    "name": "Ludwig",
    "original_name": "Ludwig",
    "first_air_date": "2024-09-25",
    "genres": [{"name": "Comedy"}],
    "overview": "A puzzle setter poses as his twin.",
    "original_language": "en",
    "origin_country": ["GB"],
    "networks": [{"name": "BBC One"}],
    "created_by": [{"name": "Mark Brotherton"}, {"name": "Matthew Barry"}],
    "type": "Scripted",
    "credits": {"cast": [{"name": "David Mitchell"}, {"name": "Anna Maxwell Martin"}]},
}


def test_movie_facts() -> None:
    f = build_facts("mv", MOVIE)
    assert f["tmdb_id"] == 949
    assert f["year"] == "1995"
    assert f["original_title"] == ""
    assert f["overview"] == "A cop hunts a thief."
    assert f["companies"] == ["Co 0", "Co 1", "Co 2", "Co 3"]
    assert f["cast"] == [f"Actor {i}" for i in range(8)]
    assert f["directors"] == ["Michael Mann"]
    assert f["collection"] is None
    assert f["wikidata_id"] == "Q492081"
    assert f["people"] == f["cast"] + ["Michael Mann"]


def test_movie_collection_is_kept_by_id() -> None:
    f = build_facts(
        "mv", dict(MOVIE, belongs_to_collection={"id": 10, "name": "Heat Collection"})
    )
    assert f["collection"] == {"id": 10, "name": "Heat Collection"}


def test_series_facts_credit_creators_not_directors() -> None:
    f = build_facts("tv", SERIES)
    assert f["countries"] == ["GB"]
    assert f["networks"] == ["BBC One"]
    assert f["series_type"] == "Scripted"
    assert "directors" not in f
    assert f["wikidata_id"] == ""
    assert f["people"] == [
        "David Mitchell",
        "Anna Maxwell Martin",
        "Mark Brotherton",
        "Matthew Barry",
    ]


def test_embed_text_matches_the_replay_format() -> None:
    assert embed_text(build_facts("mv", MOVIE)) == (
        "Heat (1995). Genres: Crime, Thriller. A cop hunts a thief."
    )


def test_stored_tmdb_id_skips_the_find(monkeypatch: Any) -> None:
    def find(*args: Any) -> int:
        raise AssertionError("a stored id must not be looked up again")

    monkeypatch.setattr(facts_mod, "find_tmdb_id", find)
    monkeypatch.setattr(facts_mod, "get_title_record", lambda t, i: dict(MOVIE, id=i))
    assert facts_mod.fetch_facts("mv", "tt0113277", "949")["tmdb_id"] == 949


def test_no_tmdb_match_raises(monkeypatch: Any) -> None:
    monkeypatch.setattr(facts_mod, "find_tmdb_id", lambda t, u: None)
    with pytest.raises(FactsNotFound, match="no TMDB match"):
        facts_mod.fetch_facts("tv", "123", None)


def test_tmdb_failure_is_not_a_missing_title(monkeypatch: Any) -> None:
    def boom(*args: Any) -> None:
        raise requests.HTTPError("401 Unauthorized")

    monkeypatch.setattr(facts_mod, "find_tmdb_id", boom)
    with pytest.raises(FactsError, match="TMDB lookup failed") as exc:
        facts_mod.fetch_facts("mv", "tt1", None)
    assert not isinstance(exc.value, FactsNotFound)
