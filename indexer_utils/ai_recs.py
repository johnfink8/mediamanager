import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import uuid4

from decouple import config
from openai import OpenAI, OpenAIError

from indexer_utils.tmdb import get_movie_director, get_movie_id, get_tv_cast, get_tv_id

from .judge.buzz import BuzzError, research_buzz
from .judge.evidence import PoolItem, gather_evidence
from .judge.facts import FactsError, afetch_facts, embed_text
from .judge.prompt import build_prompt
from .judge.verdict import GOAL, SCORES, JudgeError, call_judge, next_stage, recommended
from .judge.verdict import MODEL as OPENAI_MODEL
from .log import item_context
from .models import IgnoreItem
from .radarr_utils import radarr_query
from .session import db_session
from .sonarr_utils import query_series
from .vector_search import embed, upsert_item_vector

logger = logging.getLogger(__name__)

_openai_client: Optional[OpenAI] = None


def get_openai_client() -> Optional[OpenAI]:
    global _openai_client
    if _openai_client is not None:
        return _openai_client
    try:
        api_key = config("OPENAI_API_KEY")
        _openai_client = OpenAI(
            api_key=api_key, base_url=config("OPENAI_BASE_URL", default=None)
        )
        return _openai_client
    except Exception:
        logger.exception("Failed to initialize OpenAI client")
        return None


def call_openai_json(
    system_prompt: str, user_prompt: str
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    client = get_openai_client()
    if client is None:
        return None, {
            "code": "client_not_configured",
            "message": "OpenAI client not configured",
            "stage": "client",
        }
    try:
        resp = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            reasoning_effort="high",
        )
        content = resp.choices[0].message.content or "{}"
        return json.loads(content), None
    except Exception as exc:
        logger.exception("OpenAI recommendation request failed")
        return None, {
            "code": exc.__class__.__name__,
            "message": str(exc),
            "stage": "request",
        }


def _add_attr(attrs: Dict[str, Any], show: Dict[str, Any], key: str) -> None:
    val = show.get(key)
    if not val:
        return
    if isinstance(val, list):
        attrs[key] = [str(x) for x in val]
    elif isinstance(val, dict):
        if "name" in val:
            attrs[key] = [str(val["name"])]
        else:
            attrs[key] = [str(x) for x in val.values()]
    else:
        attrs[key] = [str(val)]


def release_screen(item: IgnoreItem) -> None:
    """Make a screened title unassessed. Commit this before judging it, or a bulk
    accept that lands while the judge runs ignores it."""
    attrs = item.attributes or {}
    if (attrs.get("ai") or {}).get("screened_out"):
        item.attributes = {k: v for k, v in attrs.items() if k != "ai"}


def refresh_visible_item_attributes(item: IgnoreItem) -> Dict[str, Any]:
    attrs = dict(item.attributes or {})
    if item.item_type == "mv":
        try:
            result = radarr_query("movie/lookup", term="imdb:" + item.uid)[0]
            _add_attr(attrs, result, "genres")
            _add_attr(attrs, result, "originalLanguage")
            _add_attr(attrs, result, "studio")
            _add_attr(attrs, result, "runtime")
            attrs["year"] = result.get("year")
            tmdb_id = result.get("tmdbId") or get_movie_id(item.uid)
            if tmdb_id:
                attrs["tmdb_id"] = str(tmdb_id)
                if not attrs.get("director"):
                    try:
                        director = get_movie_director(int(tmdb_id))
                        if director:
                            attrs["director"] = director
                    except Exception:
                        logger.exception("Failed to refresh director for %s", item.uid)
            ratings = result.get("ratings")
            if ratings:
                # Mirror ingest: Radarr exposes per-source ratings
                # (imdb/rt/metacritic/…), which the judge's buzz reads.
                from indexer_utils.vid_utils import get_ratings_attrs

                attrs.update(get_ratings_attrs(ratings))
        except Exception:
            logger.exception("Failed to refresh movie attributes for %s", item.uid)
    else:
        try:
            show = query_series(item.uid)
            attrs["year"] = show.get("year")
            tmdb_id = show.get("tmdbId") or get_tv_id(item.uid)
            if tmdb_id:
                attrs["tmdb_id"] = str(tmdb_id)
                attrs["cast"] = get_tv_cast(tmdb_id, n=10)
            ratings = show.get("ratings")
            if ratings:
                attrs["rating_votes"] = ratings.get("votes")
                attrs["rating_value"] = ratings.get("value")
            for key in ("network", "genres", "status", "seriesType", "certification"):
                _add_attr(attrs, show, key)
        except Exception:
            logger.exception("Failed to refresh show attributes for %s", item.uid)
    return attrs


def _failed(stage: str, code: str, message: str) -> Dict[str, Any]:
    return {
        "model": OPENAI_MODEL,
        "value": None,
        "score": 0.0,
        "reason": message,
        "failure": {"code": code, "message": message, "stage": stage},
        "failed": True,
    }


def _titles(items: Iterable[PoolItem]) -> List[str]:
    return [it.facts["title"] for it in items]


def _apply_facts(item_type: str, attrs: Dict[str, Any], facts: Dict[str, Any]) -> None:
    attrs["facts"] = facts
    attrs["tmdb_id"] = str(facts["tmdb_id"])
    if not attrs.get("tmdb_title"):
        attrs["tmdb_title"] = facts["title"]
    if not attrs.get("cast"):
        attrs["cast"] = facts["cast"]
    if item_type == "mv" and not attrs.get("director") and facts["directors"]:
        attrs["director"] = facts["directors"][0]


async def annotate_with_ai_async(
    item_type: str,
    uid: str,
    release: str,
    attrs: Dict[str, Any],
) -> Dict[str, Any]:
    """Judge one candidate and return its attrs with a fresh ``ai`` block.

    ``release`` is the name the candidate arrived under. Steps: TMDB facts
    onto ``attrs["facts"]``, the facts' vector onto the row (or stashed in
    ``attrs["_synopsis_vector_tmp"]`` for a row not created yet), web buzz,
    the user's evidence from the DB, then judgment and selective movie review. A failure at any
    step is recorded as a failed ``ai`` block, which the repair job retries.
    """
    with item_context(f"{item_type}:{uid}"):
        started = time.monotonic()
        attrs = dict(attrs)
        attrs.pop("_synopsis_vector_tmp", None)
        ai = await _judge(item_type, uid, release, attrs)
        attrs["ai"] = ai
        elapsed = time.monotonic() - started
        if ai["failed"]:
            logger.warning(
                "judge FAIL %s:%s '%s' %.1fs %s",
                item_type,
                uid,
                release,
                elapsed,
                ai["failure"],
            )
        else:
            logger.info(
                "judge %s %s:%s '%s' %.1fs: %s",
                ai["verdict"],
                item_type,
                uid,
                release,
                elapsed,
                ai["reason"],
            )
        return attrs


async def _judge(
    item_type: str, uid: str, release: str, attrs: Dict[str, Any]
) -> Dict[str, Any]:
    """The ``ai`` block for one candidate; fills ``attrs`` with its facts."""
    if not config("OPENAI_API_KEY", default=""):
        return _failed(
            "client", "client_not_configured", "OPENAI_API_KEY not configured"
        )
    try:
        facts = await afetch_facts(item_type, uid, attrs.get("tmdb_id"))
    except FactsError as exc:
        return _failed("facts", "no_facts", str(exc))
    try:
        vec = await embed(embed_text(facts))
        await upsert_item_vector(attrs, item_type, uid, vec)
    except (OpenAIError, RuntimeError) as exc:
        # Without its vector the candidate has no neighbours, so a verdict
        # now would be uninformed.
        return _failed("embedding", "embedding_failed", f"{type(exc).__name__}: {exc}")
    # Facts only once their vector is stored, so a row never carries facts
    # beside a missing or stale vector.
    _apply_facts(item_type, attrs, facts)

    try:
        buzz = await research_buzz(item_type, facts, attrs)
    except BuzzError as exc:
        return _failed("buzz", "buzz_failed", str(exc))
    async with db_session() as session:
        ev = await gather_evidence(session, item_type, uid, facts, vec)
    system, user = build_prompt(item_type, release, facts, ev, buzz)
    if item_type == "mv":
        system += "\n" + GOAL
    try:
        verdict = await call_judge(system, user)
    except JudgeError as exc:
        return {**_failed("judge", "judge_failed", str(exc)), "attempts": exc.attempts}

    initial = None
    review = next_stage(True, verdict) if item_type == "mv" else None
    if review is not None:
        initial = verdict
        try:
            verdict = await call_judge(system, user, strategy=review, initial=initial)
        except JudgeError as exc:
            return {
                **_failed("judge", "review_failed", str(exc)),
                "initial": initial,
                "attempts": exc.attempts,
            }
    return {
        "annotation_id": uuid4().hex,
        "initial": initial,
        "model": OPENAI_MODEL,
        "verdict": verdict["verdict"],
        "value": recommended(verdict["verdict"]),
        "score": SCORES[verdict["verdict"]],
        "reason": verdict["reason"],
        "evidence": verdict["evidence"],
        "base_rate": list(ev.base_rate),
        "neighbours": {
            label: [[it.facts["title"], round(sim, 3)] for it, sim in pairs]
            for label, pairs in (("added", ev.added), ("skipped", ev.skipped))
        },
        "people": {
            name: {
                "added": _titles(i for i in items if i.added),
                "skipped": _titles(i for i in items if not i.added),
            }
            for name, items in ev.people.items()
            if items
        },
        "franchise": _titles(ev.franchise),
        "buzz": buzz,
        "prompt": user,
        "elapsed_s": verdict["elapsed_s"] + (initial["elapsed_s"] if initial else 0),
        "usage": verdict["usage"],
        "attempts": verdict.get("attempts", []),
        "judged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "failure": None,
        "failed": False,
    }
