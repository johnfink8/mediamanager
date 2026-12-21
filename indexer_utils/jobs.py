"""Top-level callables registered with APScheduler.

APScheduler pickles its job's ``func`` reference into the jobstore as a
``module:attribute`` string, so each job target needs a stable, importable
location. Keep these wrappers thin — actual work lives in ``vid_utils``
and ``plex_utils``.

The underlying work is async (postgres + AsyncSession). APScheduler's
threadpool executor runs sync callables, so each wrapper bridges with
``asyncio.run`` — each scheduled tick gets its own event loop.
"""

from __future__ import annotations

import asyncio
import logging

from .judge.backfill import hydrate_pool
from .plex_utils import scan_and_index_plex_library
from .vid_utils import check_movies, check_shows, get_movie_titles, get_show_titles

logger = logging.getLogger(__name__)

CHECK_NEW_DAYS = (1, 4, 30)


def _signal_event(item_type: str) -> None:
    """Notify any open GraphQL subscriptions that the queue changed."""
    # Lazy import: schema.py is heavy and we don't want to pull it in
    # during scheduler / migration boot.
    from .schema import events

    event = events.get(item_type)
    if event is not None:
        event.set()


async def _plex_scan_and_hydrate() -> None:
    await scan_and_index_plex_library()
    stats = await hydrate_pool()
    logger.info(
        "Judge backfill finished: %d rows, %d hydrated, %d without TMDB facts",
        stats["rows"],
        stats["hydrated"],
        stats["no_facts"],
    )


def run_plex_library_scan() -> None:
    """Job: weekly walk of every Plex library, upsert ``IgnoreItem`` rows,
    then give new library titles the facts and vectors the judge reads."""
    asyncio.run(_plex_scan_and_hydrate())


async def _run_check_new_items_async() -> None:
    for window in CHECK_NEW_DAYS:
        try:
            await check_movies(window)
        except Exception:
            logger.exception("check_movies(%s) failed", window)
    _signal_event("mv")
    for window in CHECK_NEW_DAYS:
        try:
            await check_shows(window)
        except Exception:
            logger.exception("check_shows(%s) failed", window)
    _signal_event("tv")


def run_check_new_items() -> None:
    """Job: ingest new candidates from the configured indexers.

    Mirrors the work the legacy ``GET /check_new/`` curl-cron used to do —
    runs the movie + show checks across the configured day-windows and
    fires the GraphQL subscription events so any open clients refresh.
    """
    logger.info("Scheduled check_new starting")
    asyncio.run(_run_check_new_items_async())
    logger.info("Scheduled check_new finished")


async def _run_check_titles_async() -> None:
    try:
        await get_movie_titles()
    except Exception:
        logger.exception("get_movie_titles failed")
    _signal_event("mv")
    try:
        await get_show_titles()
    except Exception:
        logger.exception("get_show_titles failed")
    _signal_event("tv")


def run_check_titles() -> None:
    """Job: backfill checked titles + thumbnail URLs for pending items."""
    logger.info("Scheduled check_titles starting")
    asyncio.run(_run_check_titles_async())
    logger.info("Scheduled check_titles finished")


def run_annotation_repairs() -> None:
    """Job: re-annotate pending candidates whose AI verdict failed.

    Keeps the queue self-healing after transient model-server outages; see
    ``indexer_utils.repairs`` for the selection + backoff policy.
    """
    from .repairs import repair_broken_annotations

    logger.info("Scheduled annotation repair starting")
    stats = asyncio.run(repair_broken_annotations())
    logger.info(
        "Scheduled annotation repair finished: found=%s backed_off=%s "
        "attempted=%s repaired=%s still_failed=%s decided_away=%s",
        stats["found"],
        stats["backed_off"],
        stats["attempted"],
        stats["repaired"],
        stats["still_failed"],
        stats["decided_away"],
    )


def run_editorial() -> None:
    from .judge.editor import publish_pending

    if asyncio.run(publish_pending()):
        _signal_event("mv")
        _signal_event("tv")


def refresh_movie_screen() -> None:
    import os
    import subprocess
    import sys
    import tempfile

    from .judge.screen import INDEX

    # Release the full IMDb working set when training finishes.
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    # A killed trainer cannot run its own cleanup.
    with tempfile.TemporaryDirectory(dir=INDEX.parent) as workspace:
        subprocess.run(
            [sys.executable, "-m", "indexer_utils.judge.train", workspace],
            env={**os.environ, "OMP_NUM_THREADS": "3"},
            timeout=3600,
            check=True,
        )
