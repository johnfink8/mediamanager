"""The evidence queries, against the real pgvector postgres (see conftest).

Pins what counts as the user's decision: added rows and skipped offers count,
undecided and filter-ignored rows never do, nor does the candidate's own row
or a row without TMDB facts; only offers since SINCE make the base rate.
"""

from typing import Any, Dict, List, Optional

from indexer_utils.judge.evidence import (
    SINCE,
    base_rate,
    franchise_entries,
    gather_evidence,
    neighbours,
    people_records,
)
from indexer_utils.models import IgnoreItem
from indexer_utils.session import db_session

DIMS = 768
AXIS = [1.0] + [0.0] * (DIMS - 1)
NEAR = [1.0, 0.2] + [0.0] * (DIMS - 2)
FAR = [0.2, 1.0] + [0.0] * (DIMS - 2)
AFTER = SINCE + 86400


def _facts(
    title: str, people: Optional[List[str]] = None, collection: Optional[int] = None
) -> Dict[str, Any]:
    return {
        "title": title,
        "year": "2026",
        "genres": [],
        "overview": "",
        "people": people or [],
        "collection": {"id": collection, "name": "C"} if collection else None,
    }


def _row(
    uid: str,
    *,
    added: bool = False,
    ignore: bool = True,
    shown: bool = True,
    created_at: Optional[int] = AFTER,
    vec: Optional[List[float]] = NEAR,
    facts: Optional[Dict[str, Any]] = None,
    item_type: str = "mv",
) -> IgnoreItem:
    return IgnoreItem(
        item_type=item_type,
        uid=uid,
        title=uid,
        added=added,
        ignore=ignore,
        shown=shown,
        created_at=created_at,
        attributes={"facts": facts if facts is not None else _facts(uid)},
        synopsis_vector=vec,
    )


async def _seed(*rows: IgnoreItem) -> None:
    async with db_session() as s:
        s.add_all(rows)
        await s.commit()


async def test_neighbours_count_only_decisions() -> None:
    await _seed(
        _row("lib-add", added=True, shown=False, created_at=None, vec=NEAR),
        _row("far-add", added=True, shown=False, created_at=None, vec=FAR),
        _row("skip", vec=NEAR),
        _row("open", ignore=False, vec=AXIS),
        _row("filtered", shown=False, vec=AXIS),
        _row("cand", vec=AXIS),
        _row("no-facts", added=True, vec=AXIS, facts={"error": "no TMDB match"}),
        _row("tv-add", added=True, vec=AXIS, item_type="tv"),
    )
    async with db_session() as s:
        added = await neighbours(s, "mv", "CAND", AXIS, added=True)
        skipped = await neighbours(s, "mv", "cand", AXIS, added=False)
    assert [it.uid for it, _ in added] == ["lib-add", "far-add"]
    assert added[0][1] > added[1][1]
    assert added[0][0].offered_at is None
    assert [it.uid for it, _ in skipped] == ["skip"]
    assert skipped[0][0].offered_at == AFTER


async def test_base_rate_counts_offers_since_cutoff_only() -> None:
    await _seed(
        _row("offer-add", added=True),
        _row("offer-skip-1"),
        _row("offer-skip-2"),
        _row("old-queue-add", added=True, created_at=SINCE - 1),
        _row("library", added=True, shown=False, created_at=None),
        _row("open", ignore=False),
        _row("cand"),
    )
    async with db_session() as s:
        assert await base_rate(s, "mv", "cand") == (1, 3)


async def test_people_records_group_by_person_and_skip_the_candidate() -> None:
    await _seed(
        _row("a", added=True, facts=_facts("A", ["Hathaway", "Pacino"])),
        _row("b", facts=_facts("B", ["Hathaway"])),
        _row("c", ignore=False, facts=_facts("C", ["Hathaway"])),
        _row("cand", facts=_facts("Cand", ["Hathaway"])),
    )
    async with db_session() as s:
        people = await people_records(s, "mv", "cand", ["Hathaway", "Pacino", "Nobody"])
    assert {k: [it.uid for it in v] for k, v in people.items()} == {
        "Hathaway": ["a", "b"],
        "Pacino": ["a"],
        "Nobody": [],
    }


async def test_franchise_entries_match_collection_id() -> None:
    await _seed(
        _row("one", added=True, facts=_facts("One", collection=7)),
        _row("two", facts=_facts("Two", collection=7)),
        _row("other", added=True, facts=_facts("Other", collection=8)),
    )
    async with db_session() as s:
        entries = await franchise_entries(s, "cand", 7)
    assert [(it.uid, it.added) for it in entries] == [("one", True), ("two", False)]


async def test_gather_evidence_skips_franchise_for_tv() -> None:
    await _seed(_row("show", added=True, item_type="tv", facts=_facts("Show", ["X"])))
    async with db_session() as s:
        ev = await gather_evidence(
            s, "tv", "cand", _facts("Cand", ["X"], collection=7), AXIS
        )
    assert ev.franchise == []
    assert [it.uid for it in ev.people["X"]] == ["show"]
    assert [it.uid for it, _ in ev.added] == ["show"]
