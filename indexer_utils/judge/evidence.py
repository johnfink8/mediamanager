"""What the user's own decisions say about a candidate.

The pool is every decided row (see ``vector_search.decided_by_user``) that
carries TMDB facts: library titles and queue picks they added, and queue
offers they skipped. Only offers from ``SINCE`` on count toward the base rate
and the per-person offered/added/skipped record: before then the ``shown``
flag wasn't recorded reliably, so older queue adds read as owned titles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import Text, func, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import IgnoreItem
from ..vector_search import decided_by_user

SINCE = int(datetime(2026, 2, 22, tzinfo=timezone.utc).timestamp())
K_NEIGHBOURS = 10

_FACTS = IgnoreItem.attributes["facts"]


@dataclass(frozen=True)
class PoolItem:
    uid: str
    added: bool
    offered_at: Optional[int]
    facts: Dict[str, Any]

    @property
    def is_offer(self) -> bool:
        return self.offered_at is not None and self.offered_at >= SINCE


@dataclass
class Evidence:
    base_rate: Tuple[int, int]
    added: List[Tuple[PoolItem, float]]
    skipped: List[Tuple[PoolItem, float]]
    people: Dict[str, List[PoolItem]]
    franchise: List[PoolItem] = field(default_factory=list)


_COLUMNS = (
    IgnoreItem.uid,
    IgnoreItem.added,
    IgnoreItem.shown,
    IgnoreItem.created_at,
    _FACTS.label("facts"),
)


def _pool_filter(item_type: str, uid: str) -> List[Any]:
    return [
        IgnoreItem.item_type == item_type,
        decided_by_user(),
        func.lower(IgnoreItem.uid) != uid.lower(),
        _FACTS.has_key("title"),
    ]


def _item(row: Any) -> PoolItem:
    return PoolItem(
        uid=row.uid.lower(),
        added=bool(row.added),
        offered_at=row.created_at if row.shown else None,
        facts=row.facts,
    )


def _unique(items: Sequence[PoolItem]) -> List[PoolItem]:
    """One entry per title; a title both added and skipped counts as added."""
    seen: Dict[str, PoolItem] = {}
    for it in items:
        prev = seen.get(it.uid)
        if prev is None or (it.added and not prev.added):
            seen[it.uid] = it
    return list(seen.values())


async def base_rate(session: AsyncSession, item_type: str, uid: str) -> Tuple[int, int]:
    """(added, offered) over the type's queue offers since ``SINCE``."""
    row = (
        await session.execute(
            select(
                func.count().filter(IgnoreItem.added.is_(True)),
                func.count(),
            ).where(
                IgnoreItem.item_type == item_type,
                decided_by_user(),
                IgnoreItem.shown.is_(True),
                IgnoreItem.created_at >= SINCE,
                func.lower(IgnoreItem.uid) != uid.lower(),
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def neighbours(
    session: AsyncSession, item_type: str, uid: str, vec: List[float], added: bool
) -> List[Tuple[PoolItem, float]]:
    """The ``K_NEIGHBOURS`` most similar added (or skipped) titles, with cosine
    similarity."""
    dist = IgnoreItem.synopsis_vector.cosine_distance(vec)
    rows = (
        await session.execute(
            select(*_COLUMNS, dist.label("dist"))
            .where(
                *_pool_filter(item_type, uid),
                IgnoreItem.synopsis_vector.is_not(None),
                IgnoreItem.added.is_(added),
            )
            .order_by(dist)
            .limit(K_NEIGHBOURS * 2)
        )
    ).all()
    out: List[Tuple[PoolItem, float]] = []
    seen = set()
    for row in rows:
        item = _item(row)
        if item.uid in seen:
            continue
        seen.add(item.uid)
        out.append((item, 1.0 - float(row.dist)))
    return out[:K_NEIGHBOURS]


async def people_records(
    session: AsyncSession, item_type: str, uid: str, people: List[str]
) -> Dict[str, List[PoolItem]]:
    """Each person's decided titles of this type, oldest row first."""
    if not people:
        return {}
    rows = (
        await session.execute(
            select(*_COLUMNS)
            .where(
                *_pool_filter(item_type, uid),
                _FACTS["people"].has_any(array(people, type_=Text)),
            )
            .order_by(IgnoreItem.id)
        )
    ).all()
    items = _unique([_item(r) for r in rows])
    return {
        name: [it for it in items if name in it.facts.get("people", [])]
        for name in people
    }


async def franchise_entries(
    session: AsyncSession, uid: str, collection_id: int
) -> List[PoolItem]:
    rows = (
        await session.execute(
            select(*_COLUMNS)
            .where(
                *_pool_filter("mv", uid),
                _FACTS["collection"]["id"].as_integer() == collection_id,
            )
            .order_by(IgnoreItem.id)
        )
    ).all()
    return _unique([_item(r) for r in rows])


async def gather_evidence(
    session: AsyncSession,
    item_type: str,
    uid: str,
    facts: Dict[str, Any],
    vec: List[float],
) -> Evidence:
    collection = facts.get("collection") or {}
    return Evidence(
        base_rate=await base_rate(session, item_type, uid),
        added=await neighbours(session, item_type, uid, vec, added=True),
        skipped=await neighbours(session, item_type, uid, vec, added=False),
        people=await people_records(session, item_type, uid, facts["people"]),
        franchise=(
            await franchise_entries(session, uid, int(collection["id"]))
            if item_type == "mv" and collection.get("id")
            else []
        ),
    )
