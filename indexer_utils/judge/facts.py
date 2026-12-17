"""TMDB facts for a title, stored on its row as ``attributes["facts"]``.

Every decided row and every candidate carries the same compact record, so
evidence queries (people, franchise) and prompt lines read one shape. The
row's ``synopsis_vector`` embeds ``embed_text(facts)``.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import requests

from ..tmdb import find_tmdb_id, get_title_record

CAST_LIMIT = 8


class FactsError(RuntimeError):
    """The title's TMDB facts could not be established. Raised as is when
    TMDB couldn't be asked (outage, bad key, rate limit)."""


class FactsNotFound(FactsError):
    """TMDB answered and has no title for this uid; retrying won't help."""


def build_facts(item_type: str, d: Dict[str, Any]) -> Dict[str, Any]:
    date = d.get("release_date") or d.get("first_air_date") or ""
    credits = d.get("credits") or {}
    cast = [
        c["name"] for c in (credits.get("cast") or [])[:CAST_LIMIT] if c.get("name")
    ]
    title = d.get("title") or d.get("name") or ""
    original = d.get("original_title") or d.get("original_name") or ""
    facts: Dict[str, Any] = {
        "tmdb_id": int(d["id"]),
        "title": title,
        "original_title": original if original != title else "",
        "date": date,
        "year": date[:4],
        "genres": [g["name"] for g in d.get("genres") or [] if g.get("name")],
        "overview": (d.get("overview") or "").replace("\n", " ").strip(),
        "original_language": d.get("original_language") or "",
        "countries": d.get("origin_country")
        or [c["iso_3166_1"] for c in d.get("production_countries") or []],
        "companies": [c["name"] for c in (d.get("production_companies") or [])[:4]],
        "cast": cast,
        "tmdb_rating": d.get("vote_average"),
        "tmdb_votes": d.get("vote_count"),
        "wikidata_id": (d.get("external_ids") or {}).get("wikidata_id") or "",
    }
    if item_type == "mv":
        collection = d.get("belongs_to_collection") or {}
        directors = [
            c["name"] for c in credits.get("crew") or [] if c.get("job") == "Director"
        ]
        facts.update(
            collection=(
                {"id": int(collection["id"]), "name": collection.get("name") or ""}
                if collection.get("id")
                else None
            ),
            runtime=d.get("runtime"),
            directors=directors,
        )
        makers: List[str] = directors
    else:
        creators = [c["name"] for c in d.get("created_by") or [] if c.get("name")]
        facts.update(
            networks=[n["name"] for n in d.get("networks") or [] if n.get("name")],
            created_by=creators,
            series_type=d.get("type") or "",
        )
        makers = creators
    facts["people"] = list(dict.fromkeys(cast + makers))
    return facts


def embed_text(facts: Dict[str, Any]) -> str:
    genres = ", ".join(facts["genres"])
    return f"{facts['title']} ({facts['year']}). Genres: {genres}. {facts['overview']}".strip()


def fetch_facts(item_type: str, uid: str, tmdb_id: Any) -> Dict[str, Any]:
    """Resolve the title on TMDB (by stored id, else by uid) and build its facts."""
    try:
        resolved = int(tmdb_id) if str(tmdb_id or "").isdigit() else None
        if resolved is None:
            resolved = find_tmdb_id(item_type, uid)
        if resolved is None:
            raise FactsNotFound(f"no TMDB match for {uid}")
        return build_facts(item_type, get_title_record(item_type, resolved))
    except requests.RequestException as exc:
        raise FactsError(f"TMDB lookup failed for {uid}: {exc}") from exc


async def afetch_facts(item_type: str, uid: str, tmdb_id: Any) -> Dict[str, Any]:
    return await asyncio.to_thread(fetch_facts, item_type, uid, tmdb_id)
