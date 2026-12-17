"""The facts + vector backfill for decided rows."""

from typing import Any, Dict, List, Sequence

import pytest
from sqlalchemy import select

from indexer_utils.judge import backfill
from indexer_utils.judge.facts import FactsError, FactsNotFound
from indexer_utils.models import IgnoreItem
from indexer_utils.session import db_session

DIMS = 768
VEC = [1.0] + [0.0] * (DIMS - 1)


def _facts(uid: str) -> Dict[str, Any]:
    return {
        "tmdb_id": 1,
        "title": uid.upper(),
        "year": "2020",
        "genres": ["Drama"],
        "overview": "o",
        "people": [],
    }


def _row(uid: str, **kwargs: Any) -> IgnoreItem:
    defaults: Dict[str, Any] = dict(added=True, ignore=True, shown=False, attributes={})
    defaults.update(kwargs)
    return IgnoreItem(item_type="mv", uid=uid, title=uid, **defaults)


async def _seed(*rows: IgnoreItem) -> None:
    async with db_session() as s:
        s.add_all(rows)
        await s.commit()


async def _rows() -> Dict[str, IgnoreItem]:
    async with db_session() as s:
        items = (await s.execute(select(IgnoreItem))).scalars().all()
        for it in items:
            await s.refresh(it, ["synopsis_vector"])
            s.expunge(it)
    return {it.uid: it for it in items}


def _stub(
    monkeypatch: Any, missing: Sequence[str] = (), tmdb_down: Sequence[str] = ()
) -> List[str]:
    fetched: List[str] = []

    async def fetch(item_type: str, uid: str, tmdb_id: Any) -> Dict[str, Any]:
        fetched.append(uid)
        if uid in missing:
            raise FactsNotFound(f"no TMDB match for {uid}")
        if uid in tmdb_down:
            raise FactsError(f"TMDB lookup failed for {uid}: 401 Unauthorized")
        return _facts(uid)

    async def embed_many(texts: List[str]) -> List[List[float]]:
        return [VEC for _ in texts]

    monkeypatch.setattr(backfill, "afetch_facts", fetch)
    monkeypatch.setattr(backfill, "embed_many", embed_many)
    return fetched


async def test_hydrates_decided_rows_and_records_misses(monkeypatch: Any) -> None:
    await _seed(
        _row("library", attributes={"viewCount": 3}),
        _row("null-attrs", attributes=None),
        _row("skipped", added=False, shown=True),
        _row("unknown"),
        _row("filtered", added=False, shown=False),
        _row("open", added=False, ignore=False, shown=True),
        _row("done", attributes={"facts": _facts("done")}, synopsis_vector=VEC),
        _row("no-vector", attributes={"facts": _facts("no-vector")}),
    )
    fetched = _stub(monkeypatch, missing=["unknown"])

    stats = await backfill.hydrate_pool()

    assert sorted(fetched) == [
        "library",
        "no-vector",
        "null-attrs",
        "skipped",
        "unknown",
    ]
    assert stats == {"rows": 5, "hydrated": 4, "no_facts": 1, "tmdb_failed": 0}
    rows = await _rows()
    assert rows["library"].attributes["facts"]["title"] == "LIBRARY"
    assert rows["library"].attributes["viewCount"] == 3
    assert rows["library"].attributes["tmdb_id"] == "1"
    assert rows["library"].synopsis_vector is not None
    assert rows["no-vector"].synopsis_vector is not None
    assert rows["unknown"].attributes["facts"] == {"error": "no TMDB match for unknown"}
    assert rows["unknown"].synopsis_vector is None
    assert "facts" not in (rows["open"].attributes or {})


async def test_tmdb_failure_leaves_rows_for_the_next_run(monkeypatch: Any) -> None:
    await _seed(_row("fine"), _row("flaky"))
    _stub(monkeypatch, tmdb_down=["flaky"])

    with pytest.raises(backfill.BackfillError, match="1 of 2 rows hit TMDB failures"):
        await backfill.hydrate_pool()

    rows = await _rows()
    assert rows["fine"].attributes["facts"]["title"] == "FINE"
    assert rows["flaky"].attributes == {}
    fetched = _stub(monkeypatch)
    await backfill.hydrate_pool()
    assert fetched == ["flaky"]


async def test_misses_are_retried_only_on_request(monkeypatch: Any) -> None:
    await _seed(_row("unknown", attributes={"facts": {"error": "no TMDB match"}}))
    fetched = _stub(monkeypatch)

    assert (await backfill.hydrate_pool())["rows"] == 0
    stats = await backfill.hydrate_pool(retry_errors=True)

    assert fetched == ["unknown"]
    assert stats["hydrated"] == 1
