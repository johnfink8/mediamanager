"""TMDB facts and vectors for decided rows that don't have them yet.

Candidates get theirs when they're judged; library titles arrive through the
Plex scan with neither, so the scan job runs this afterwards. A title TMDB
has no match for is stored as ``facts = {"error": …}`` and skipped by later
runs unless ``retry_errors`` is set. A TMDB failure (outage, bad key, rate
limit) leaves the row untouched for the next run and fails this one.

    python -m indexer_utils.judge.backfill [--retry-errors] [--limit N]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any, Dict, List, Optional, Union

from sqlalchemy import and_, or_, select
from sqlalchemy.orm.attributes import flag_modified

from ..models import IgnoreItem
from ..session import db_session
from ..vector_search import decided_by_user, embed_many
from .facts import FactsError, FactsNotFound, afetch_facts, embed_text

logger = logging.getLogger(__name__)

BATCH = 32
TMDB_CONCURRENCY = 8


class BackfillError(RuntimeError):
    pass


async def _rows_to_hydrate(retry_errors: bool, limit: Optional[int]) -> List[Any]:
    facts = IgnoreItem.attributes["facts"]
    todo = or_(
        IgnoreItem.attributes.is_(None),
        ~IgnoreItem.attributes.has_key("facts"),
        and_(facts.has_key("title"), IgnoreItem.synopsis_vector.is_(None)),
    )
    if retry_errors:
        todo = or_(todo, facts.has_key("error"))
    stmt = (
        select(
            IgnoreItem.id,
            IgnoreItem.item_type,
            IgnoreItem.uid,
            IgnoreItem.attributes["tmdb_id"].astext.label("tmdb_id"),
        )
        .where(decided_by_user(), todo)
        .order_by(IgnoreItem.id)
        .limit(limit)
    )
    async with db_session() as session:
        return list((await session.execute(stmt)).all())


async def hydrate_pool(
    retry_errors: bool = False, limit: Optional[int] = None
) -> Dict[str, int]:
    """Hydrate what's missing; raises ``BackfillError`` after the run when
    any row hit a TMDB failure (those rows stay as they were)."""
    rows = await _rows_to_hydrate(retry_errors, limit)
    stats = {"rows": len(rows), "hydrated": 0, "no_facts": 0, "tmdb_failed": 0}
    if not rows:
        return stats
    logger.info("Judge backfill: %d decided rows need facts", len(rows))
    sem = asyncio.Semaphore(TMDB_CONCURRENCY)
    failures: List[str] = []

    async def fetch(row: Any) -> Union[Dict[str, Any], FactsError]:
        async with sem:
            try:
                return await afetch_facts(row.item_type, row.uid, row.tmdb_id)
            except FactsError as exc:
                return exc

    for start in range(0, len(rows), BATCH):
        chunk = rows[start : start + BATCH]
        results = await asyncio.gather(*(fetch(r) for r in chunk))
        found = [(r, f) for r, f in zip(chunk, results) if isinstance(f, dict)]
        vectors = await embed_many([embed_text(f) for _, f in found]) if found else []
        vec_by_id = {r.id: v for (r, _), v in zip(found, vectors)}
        async with db_session() as session:
            for row, result in zip(chunk, results):
                if isinstance(result, FactsError) and not isinstance(
                    result, FactsNotFound
                ):
                    stats["tmdb_failed"] += 1
                    failures.append(str(result))
                    continue
                item = await session.get(IgnoreItem, row.id)
                if item is None:
                    continue
                attrs = dict(item.attributes or {})
                if isinstance(result, FactsNotFound):
                    attrs["facts"] = {"error": str(result)}
                    stats["no_facts"] += 1
                else:
                    attrs["facts"] = result
                    attrs.setdefault("tmdb_id", str(result["tmdb_id"]))
                    item.synopsis_vector = vec_by_id[row.id]
                    stats["hydrated"] += 1
                item.attributes = attrs
                flag_modified(item, "attributes")
            await session.commit()
        logger.info(
            "Judge backfill: %d/%d rows (%d no TMDB match, %d TMDB failures)",
            min(start + BATCH, len(rows)),
            len(rows),
            stats["no_facts"],
            stats["tmdb_failed"],
        )
    if failures:
        raise BackfillError(
            f"{len(failures)} of {len(rows)} rows hit TMDB failures and were left "
            f"for the next run; first: {failures[0]} (stats {stats})"
        )
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--retry-errors", action="store_true")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    print(asyncio.run(hydrate_pool(args.retry_errors, args.limit)))


if __name__ == "__main__":
    main()
