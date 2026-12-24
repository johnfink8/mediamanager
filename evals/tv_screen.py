"""Fit a separate series screen from premiere-year acquisitions and pilot credits."""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from indexer_utils.judge.train import matrix

VALIDATION_START = 2023
HOLDOUT_START = 2025


def series_features(
    catalog: Iterable[dict[str, Any]],
) -> tuple[list[str], np.ndarray, np.ndarray]:
    rows = []
    cast = {}
    for record in catalog:
        if not record["episode"]:
            continue
        uid = record["imdb"]
        rows.append(
            (
                record["year"],
                uid,
                record["runtime"],
                record["genres"],
                ",".join(record["director"]) or r"\N",
                ",".join(record["writer"]) or r"\N",
            )
        )
        cast[uid] = set(record["cast"])
    return matrix(sorted(rows), cast, first_year=2016, validation_year=VALIDATION_START)


def fit(root: Path) -> None:
    with (root / "catalog.jsonl").open() as f:
        keys, years, x = series_features(json.loads(line) for line in f)
    owned = json.loads((root / "owned.json").read_text())
    labels = {
        k: date.fromisoformat(day).year
        for k, day in owned.items()
        if date.fromisoformat(day).year < HOLDOUT_START
    }
    y = np.array([labels.get(k) == year for k, year in zip(keys, years)])
    train = years < VALIDATION_START
    valid = (years >= VALIDATION_START) & (years < HOLDOUT_START)
    test = years >= HOLDOUT_START
    if not y[train].any() or not y[valid].any() or not test.any():
        raise ValueError("Insufficient dated series history")
    model = HistGradientBoostingClassifier(
        learning_rate=0.06,
        max_iter=80,
        max_leaf_nodes=6,
        min_samples_leaf=80,
        l2_regularization=2,
        random_state=11,
        early_stopping=False,
    )
    model.fit(x[train], y[train])
    scores = model.predict_proba(x)[:, 1]
    if not np.isfinite(scores).all():
        raise ValueError("Missing series scores")
    positives = sorted(scores[valid & y], reverse=True)
    cut = float(positives[math.ceil(0.95 * len(positives)) - 1])
    calibration = dict(
        train=int(train.sum()),
        train_adds=int(y[train].sum()),
        valid=int(valid.sum()),
        valid_adds=len(positives),
        threshold=cut,
        retained=int(((scores >= cut) & valid & y).sum()),
    )
    print(calibration)
    with (root / "screen.json").open("x") as f:
        json.dump(
            dict(
                calibration=calibration,
                eligible={
                    k: bool(s >= cut) for k, s, keep in zip(keys, scores, test) if keep
                },
            ),
            f,
        )


def assess(root: Path) -> Counter[str]:
    """Score only after fitting. Absence from the library is not a confirmed skip."""
    owned = json.loads((root / "owned.json").read_text())
    screen = json.loads((root / "screen.json").read_text())["eligible"]
    totals: Counter[str] = Counter()
    with (root / "catalog.jsonl").open() as f:
        for line in f:
            row = json.loads(line)
            if row["year"] < HOLDOUT_START:
                continue
            uid = row["imdb"]
            status = (
                ("kept" if screen[uid] else "hidden") if uid in screen else "unscored"
            )
            totals[status] += 1
            if uid in owned and date.fromisoformat(owned[uid]).year == row["year"]:
                totals[status + "_added"] += 1
    return totals


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    fit(root)
    print(assess(root))
