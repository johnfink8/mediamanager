"""Read a precomputed movie screen without loading the training stack in web workers."""

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Optional

from decouple import config

logger = logging.getLogger(__name__)
INDEX = Path(
    config("MOVIE_SCREEN_PATH", default="/var/cache/mediamanager/screen.sqlite")
)
MAX_AGE = 21 * 86400


def screen_movie(uid: str) -> Optional[bool]:
    try:
        if not INDEX.is_file() or time.time() - INDEX.stat().st_mtime > MAX_AGE:
            return None
        with closing(
            sqlite3.connect(INDEX.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            row = db.execute(
                "SELECT eligible FROM screen WHERE imdb=?", (uid.lower(),)
            ).fetchone()
        if row is not None and row[0] in (0, 1):
            return bool(row[0])
    except (OSError, sqlite3.Error):
        logger.exception("Movie screen unavailable for %s", uid)
    return None
