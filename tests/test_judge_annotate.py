"""``annotate_with_ai_async`` end to end: TMDB, embeddings, buzz and the model
are stubbed; the evidence comes from the real DB."""

from typing import Any, Dict, List

import httpx
import pytest
from openai import APIConnectionError

from indexer_utils import ai_recs
from indexer_utils.judge.facts import FactsError
from indexer_utils.judge.verdict import Strategy
from indexer_utils.models import IgnoreItem
from indexer_utils.session import db_session

DIMS = 768
VEC = [1.0] + [0.0] * (DIMS - 1)

FACTS: Dict[str, Any] = {
    "tmdb_id": 77,
    "title": "Obsession",
    "original_title": "",
    "date": "2026-05-01",
    "year": "2026",
    "genres": ["Thriller"],
    "overview": "A woman fixates.",
    "original_language": "en",
    "countries": ["US"],
    "companies": [],
    "cast": ["Anne Hathaway"],
    "tmdb_rating": 7.0,
    "tmdb_votes": 100,
    "collection": None,
    "runtime": 100,
    "directors": ["Jane Doe"],
    "people": ["Anne Hathaway", "Jane Doe"],
}
BUZZ: Dict[str, Any] = {
    "date": "2026-12-16",
    "search": {"query": "q", "results": []},
    "ratings": [],
    "wikipedia": {"note": "none"},
    "articles": [],
}


@pytest.fixture
def stubs(monkeypatch: Any) -> Dict[str, List[Any]]:
    seen: Dict[str, List[Any]] = {"prompts": []}

    async def fetch(item_type: str, uid: str, tmdb_id: Any) -> Dict[str, Any]:
        return dict(FACTS)

    async def embed(text: str) -> List[float]:
        return VEC

    async def buzz(item_type: str, facts: Any, attrs: Any) -> Dict[str, Any]:
        return BUZZ

    async def judge(system: str, user: str) -> Dict[str, Any]:
        seen["prompts"].append(user)
        return {
            "verdict": "lean_add",
            "reason": "Hathaway thrillers stick.",
            "evidence": ["people"],
            "elapsed_s": 1.0,
            "usage": None,
        }

    monkeypatch.setattr(ai_recs, "config", lambda key, default=None: "key")
    monkeypatch.setattr(ai_recs, "afetch_facts", fetch)
    monkeypatch.setattr(ai_recs, "embed", embed)
    monkeypatch.setattr(ai_recs, "research_buzz", buzz)
    monkeypatch.setattr(ai_recs, "call_judge", judge)
    return seen


async def test_new_candidate_gets_a_verdict_and_a_stashed_vector(stubs: Any) -> None:
    async with db_session() as s:
        s.add(
            IgnoreItem(
                item_type="mv",
                uid="tt1",
                title="The Idea of You",
                added=True,
                ignore=True,
                shown=False,
                attributes={
                    "facts": dict(
                        FACTS, title="The Idea of You", people=["Anne Hathaway"]
                    )
                },
                synopsis_vector=VEC,
            )
        )
        await s.commit()

    attrs = await ai_recs.annotate_with_ai_async(
        "mv", "tt37287335", "Obsession.2026.1080p.CAM", {"ai": {"stale": True}}
    )

    ai = attrs["ai"]
    assert ai["verdict"] == "lean_add"
    assert ai["value"] is True
    assert ai["score"] == 0.7
    assert ai["failed"] is False
    assert "stale" not in ai
    assert ai["neighbours"]["added"] == [["The Idea of You", 1.0]]
    assert ai["people"] == {
        "Anne Hathaway": {"added": ["The Idea of You"], "skipped": []}
    }
    assert attrs["facts"]["title"] == "Obsession"
    assert attrs["tmdb_id"] == "77"
    assert attrs["director"] == "Jane Doe"
    assert attrs["_synopsis_vector_tmp"] == VEC
    assert "Release name it arrived as: Obsession.2026.1080p.CAM" in stubs["prompts"][0]


async def test_existing_row_gets_its_vector_written(stubs: Any) -> None:
    async with db_session() as s:
        s.add(
            IgnoreItem(item_type="mv", uid="tt2", title="t", ignore=False, shown=True)
        )
        await s.commit()

    attrs = await ai_recs.annotate_with_ai_async("mv", "tt2", "t", {})

    assert "_synopsis_vector_tmp" not in attrs
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        await s.refresh(row, ["synopsis_vector"])
        assert row.synopsis_vector is not None


async def test_missing_facts_fail_visibly(stubs: Any, monkeypatch: Any) -> None:
    async def no_facts(*args: Any) -> Any:
        raise FactsError("no TMDB match for tt3")

    monkeypatch.setattr(ai_recs, "afetch_facts", no_facts)
    ai = (await ai_recs.annotate_with_ai_async("mv", "tt3", "x", {}))["ai"]
    assert ai["failed"] is True
    assert ai["failure"]["stage"] == "facts"
    assert ai["value"] is None
    assert stubs["prompts"] == []


async def test_embedding_failure_skips_the_judge(stubs: Any, monkeypatch: Any) -> None:
    async def broken(text: str) -> Any:
        raise APIConnectionError(request=httpx.Request("POST", "http://embed/"))

    monkeypatch.setattr(ai_recs, "embed", broken)
    attrs = await ai_recs.annotate_with_ai_async("mv", "tt4", "x", {})
    assert attrs["ai"]["failure"]["code"] == "embedding_failed"
    assert "facts" not in attrs  # never facts without their vector
    assert stubs["prompts"] == []


async def test_search_failure_fails_the_judgement(stubs: Any, monkeypatch: Any) -> None:
    async def no_search(*args: Any) -> Any:
        raise ai_recs.BuzzError("web search failed: brave search HTTP 429")

    monkeypatch.setattr(ai_recs, "research_buzz", no_search)
    ai = (await ai_recs.annotate_with_ai_async("mv", "tt6", "x", {}))["ai"]
    assert ai["failed"] is True
    assert ai["failure"]["stage"] == "buzz"
    assert "429" in ai["failure"]["message"]
    assert stubs["prompts"] == []


async def test_judge_failure_is_recorded(stubs: Any, monkeypatch: Any) -> None:
    async def failing(system: str, user: str) -> Any:
        raise ai_recs.JudgeError("no JSON object | no JSON object")

    monkeypatch.setattr(ai_recs, "call_judge", failing)
    ai = (await ai_recs.annotate_with_ai_async("mv", "tt5", "x", {}))["ai"]
    assert ai["failure"] == {
        "code": "judge_failed",
        "message": "no JSON object | no JSON object",
        "stage": "judge",
    }


async def test_movie_second_look_keeps_first_verdict_private(
    stubs: Any, monkeypatch: Any
) -> None:
    calls = []

    async def judge(system: str, user: str, **kwargs: Any) -> Dict[str, Any]:
        calls.append((system, user, kwargs))
        return dict(
            verdict="lean_skip" if len(calls) == 1 else "lean_add",
            reason="Story",
            evidence=[],
            elapsed_s=1.0,
            usage=None,
        )

    monkeypatch.setattr(ai_recs, "call_judge", judge)
    ai = (await ai_recs.annotate_with_ai_async("mv", "tt1", "title", {}))["ai"]
    assert len(calls) == 2
    assert calls[0][:2] == calls[1][:2]
    assert calls[1][2]["strategy"] == Strategy.SELF_REVIEW
    assert "within_screen" not in calls[1][2]
    assert ai["initial"]["verdict"] == "lean_skip"
    assert ai["value"] and ai["verdict"] == "lean_add" and ai["elapsed_s"] == 2
