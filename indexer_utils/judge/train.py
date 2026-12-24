"""Build a versioned high-recall screen from IMDb credits and dated Plex additions."""

from __future__ import annotations

import asyncio
import gzip
import itertools
import logging
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import numpy as np
import requests
from sklearn.ensemble import HistGradientBoostingClassifier
from sqlalchemy import select

from ..models import IgnoreItem
from ..session import db_session
from .screen import INDEX

logger = logging.getLogger(__name__)
VALIDATION_YEAR = 2024
TARGET = 0.95
Movie = tuple[int, str, str, str, str, str]


async def acquisitions() -> dict[str, int]:
    async with db_session() as session:
        rows = await session.execute(
            select(IgnoreItem.uid, IgnoreItem.attributes["addedAt"].astext)
            .order_by(IgnoreItem.id)
            .where(
                IgnoreItem.item_type == "mv",
                IgnoreItem.added.is_(True),
                IgnoreItem.attributes.has_key("addedAt"),
            )
        )
        # Match the Plex scanner's lowest-id canonical row for duplicate UIDs.
        owned: dict[str, int] = {}
        for uid, ts in rows:
            if ts and ts.isdigit() and int(ts) > 0:
                owned.setdefault(
                    uid.lower(), datetime.fromtimestamp(int(ts), timezone.utc).year
                )
        return owned


def records(root: Path, name: str) -> Iterator[list[str]]:
    with gzip.open(root / f"title.{name}.tsv.gz", "rt", encoding="utf-8") as f:
        next(f)
        for line in f:
            yield line.rstrip("\n").split("\t")


def credits(value: str) -> set[str]:
    return set() if value == r"\N" else set(value.split(","))


def load(root: Path) -> tuple[list[Movie], dict[str, set[str]]]:
    movies = {
        uid: (int(year), duration, genres)
        for uid, kind, _, _, _, year, _, duration, genres in records(root, "basics")
        if kind == "movie"
        and year.isdigit()
        and 1870 <= int(year) <= datetime.now(timezone.utc).year
    }
    cast: dict[str, set[str]] = defaultdict(set)
    for uid, _, person, role, *_ in records(root, "principals"):
        if uid in movies and role in ("actor", "actress"):
            cast[uid].add(person)
    rows = []
    for uid, directors, writers in records(root, "crew"):
        if uid in movies:
            year, duration, genres = movies[uid]
            rows.append((year, uid, duration, genres, directors, writers))
    return sorted(rows), cast


def matrix(
    rows: list[Movie],
    cast: dict[str, set[str]],
    *,
    first_year: int = 2021,
    validation_year: int = VALIDATION_YEAR,
) -> tuple[list[str], np.ndarray, np.ndarray]:
    genres = sorted(
        {
            g
            for year, _, _, tags, _, _ in rows
            if year < validation_year
            for g in credits(tags)
        }
    )
    keys, years, data = [], [], []
    history: list[Counter[str]] = [Counter() for _ in range(3)]
    for year, batch in itertools.groupby(rows, key=lambda row: row[0]):
        updates: list[Counter[str]] = [Counter() for _ in history]
        for _, uid, minutes, tags, d, w in batch:
            groups = credits(d), credits(w), cast.get(uid, set())
            values = [float(minutes) if minutes.isdigit() else float("nan")]
            labels = credits(tags)
            values.extend(int(g in labels) for g in genres)
            for past, current, people in zip(history, updates, groups):
                counts = sorted((past[p] for p in people), reverse=True) + [0] * 5
                values.extend(
                    [
                        counts[0],
                        counts[1],
                        counts[2],
                        counts[4],
                        sum(n >= 5 for n in counts),
                        sum(n >= 15 for n in counts),
                    ]
                )
                current.update(people)
            if year >= first_year:
                keys.append(uid)
                years.append(year)
                data.append(values)
        # Never count a film or its same-year peers in their own prior credits.
        for past, current in zip(history, updates):
            past.update(current)
    return keys, np.array(years), np.asarray(data, dtype="f")


def build(root: Path, owned: dict[str, int], dest: Path) -> None:
    keys, years, x = matrix(*load(root))
    y = np.array([owned.get(k) == year for k, year in zip(keys, years)])
    train = years < VALIDATION_YEAR
    valid = years == VALIDATION_YEAR
    if y[train].sum() < 100 or y[valid].sum() < 50:
        raise ValueError("Insufficient dated Plex history to calibrate the screen")
    model = HistGradientBoostingClassifier(
        learning_rate=0.07,
        max_iter=120,
        max_leaf_nodes=12,
        min_samples_leaf=60,
        l2_regularization=2,
        random_state=11,
        early_stopping=False,
    )
    model.fit(x[train], y[train])
    scores = model.predict_proba(x)[:, 1]
    positives = sorted(scores[valid & y], reverse=True)
    cut = float(positives[math.ceil(TARGET * len(positives)) - 1])
    if not np.isfinite(scores).all() or not (years > VALIDATION_YEAR).any():
        raise ValueError("Incomplete IMDb screen")
    with closing(sqlite3.connect(dest)) as db:
        db.execute(
            "CREATE TABLE screen(imdb TEXT PRIMARY KEY,eligible INTEGER NOT NULL)"
        )
        db.executemany(
            "INSERT INTO screen VALUES(?,?)",
            (
                (k, int(p >= cut))
                for k, yr, p in zip(keys, years, scores)
                if yr > VALIDATION_YEAR
            ),
        )
        db.commit()
    logger.info(
        "Screen cutoff %.6f retained %d/%d on validation",
        cut,
        sum(p >= cut for p in positives),
        len(positives),
    )


def refresh(root: Path) -> None:
    owned = asyncio.run(acquisitions())
    if not owned:
        raise ValueError("Run Plex scan before training")
    for name in ("basics", "principals", "crew"):
        path = root / f"title.{name}.tsv.gz"
        with requests.get(
            f"https://datasets.imdbws.com/{path.name}",
            stream=True,
            timeout=(15, 120),
        ) as response:
            response.raise_for_status()
            with path.open("wb") as f:
                for chunk in response.iter_content(1024 * 1024):
                    f.write(chunk)
    dest = root / "screen.sqlite"
    build(root, owned, dest)
    dest.replace(INDEX)


if __name__ == "__main__":
    refresh(Path(sys.argv[1]))
