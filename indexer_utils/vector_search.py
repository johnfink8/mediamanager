"""Embeddings and the ``synopsis_vector`` column.

Each decided row and each candidate carries one vector, embedding
``judge.facts.embed_text`` (TMDB title, year, genres and overview); the judge
finds a candidate's nearest added and skipped titles by cosine distance.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from decouple import config
from openai import AsyncOpenAI
from sqlalchemy import and_, or_, update

from .models import IgnoreItem
from .session import db_session

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = config("OPENAI_EMBEDDING_MODEL", default="embeddinggemma-cpu:latest")
# Embeddings may be served elsewhere than the chat model (a chat-only server
# such as Strata has none); unset, they share ``OPENAI_BASE_URL``.
EMBEDDING_BASE_URL = config(
    "OPENAI_EMBEDDING_BASE_URL", default=config("OPENAI_BASE_URL", default=None)
)


async def embed_many(texts: List[str]) -> List[List[float]]:
    """Embed ``texts`` in one request, in order. Raises on any failure: a
    missing vector silently drops a title out of every neighbour search."""
    if any(not t.strip() for t in texts):
        raise ValueError("nothing to embed")
    # A client per call: callers run under separate ``asyncio.run`` loops, and
    # a cached client's pooled connections die with the loop that opened them
    # ("Event loop is closed" on the next call).
    async with AsyncOpenAI(
        api_key=config("OPENAI_API_KEY"), base_url=EMBEDDING_BASE_URL
    ) as client:
        resp = await client.embeddings.create(model=EMBEDDING_MODEL, input=texts)
    data = sorted(resp.data, key=lambda d: d.index)
    if len(data) != len(texts):
        raise RuntimeError(f"asked for {len(texts)} embeddings, got {len(data)}")
    return [list(d.embedding) for d in data]


async def embed(text: str) -> List[float]:
    return (await embed_many([text]))[0]


async def upsert_item_vector(
    attrs: Dict[str, Any], item_type: str, uid: str, vec: List[float]
) -> Dict[str, Any]:
    """Persist ``vec`` on the matching row.

    The new-candidate ingest path annotates *before* ``IgnoreItem.create``
    (see ``vid_utils._afinish_movie_candidate``), so when no row matches yet
    the vector is stashed in ``attrs["_synopsis_vector_tmp"]`` for the caller
    to attach after insert.
    """
    async with db_session() as session:
        result = await session.execute(
            update(IgnoreItem)
            .where(IgnoreItem.uid == uid)
            .where(IgnoreItem.item_type == item_type)
            .values(synopsis_vector=vec)
        )
        await session.commit()
    if result.rowcount == 0:
        attrs["_synopsis_vector_tmp"] = vec
    return attrs


def decided_by_user() -> Any:
    """Rows the user actually decided on: kept, or passed on after seeing it.

    ``ignore`` alone isn't a decision — filter rules ignore most candidates
    on ingest (``shown=False``) before anyone sees them. Plex-scanned library
    rows are ``added`` without ever being ``shown``, so ``added`` stands alone.
    """
    return or_(
        IgnoreItem.added.is_(True),
        and_(IgnoreItem.ignore.is_(True), IgnoreItem.shown.is_(True)),
    )
