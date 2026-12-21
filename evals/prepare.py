"""Freeze arrival and reconstructed cohorts separately from their outcomes."""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .history import load_history, reconstruct


def prepare(
    root: Path, replay: Path, catalog: Path, ranker: Path, prompts: Path
) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    fit = json.loads((ranker / "fit.json").read_text())
    cut = fit["models"]["cast"]["cuts"]["98"]
    production_cut = fit["models"]["cast"]["cuts"]["95"]
    if not 0 <= cut <= production_cut <= 1:
        raise ValueError("Invalid calibration thresholds")
    with np.load(ranker / "scores.npz") as scores:
        if not np.isfinite(scores["cast"]).all():
            raise ValueError("Missing cast scores")
        valid = scores["years"] == 2024
        if fit["valid_pos"] != 146 or int((scores["cast"][valid] >= cut).sum()) != 6661:
            raise ValueError("Statistical prompt needs recalibration for this ranker")
        bands = {
            str(k): (int(y), bool(p >= cut), bool(p >= production_cut))
            for k, p, y in zip(scores["keys"], scores["cast"], scores["years"])
            if y >= 2025
        }
    counts: Counter[str] = Counter()
    cases: dict[str, dict[str, Any]] = {}
    labels: dict[str, bool] = {}

    sources: dict[str, dict[str, str]] = {}

    def add(uid: str, day: str, prompt: str, group: str, added: bool) -> None:
        if uid not in bands:
            counts[group + "_no_heldout_score"] += 1
            return
        if not re.fullmatch("tt[0-9]+", uid) or uid in cases:
            raise ValueError(f"Invalid or duplicate key {uid}")
        if not prompt.startswith("BASE RATE") or "\nITEM\nTitle: " not in prompt:
            raise ValueError(f"Malformed prompt {uid}")
        release_year, inside, eligible = bands[uid]
        if release_year > date.fromisoformat(day).year:
            counts[group + "_future_score"] += 1
            return
        cases[uid] = dict(
            day=day, prompt=prompt, group=group, inside=inside, eligible=eligible
        )
        labels[uid] = added
        counts[group] += 1

    facts, owned = load_history(catalog, replay.parent, set(bands))
    for path in sorted(replay.glob("mv*.json")):
        row = json.loads(path.read_text())
        if row.get("actual") not in ("added", "skipped"):
            counts["missing_replay"] += 1
            continue
        uid = row["key"].split(":")[1]
        day = date.fromisoformat(row["arrived"]).isoformat()
        if uid not in bands or day < "2025-01-01":
            counts["outside_holdout"] += 1
            continue
        rebuilt = reconstruct(uid, day, facts, owned)
        if rebuilt is None:
            counts["unverified"] += 1
            if row.get("prompt"):
                add(uid, day, row["prompt"], "exploratory", row["actual"] == "added")
            continue
        prompt, evidence = rebuilt
        add(uid, day, prompt, "reconstructed", row["actual"] == "added")
        if uid in cases:
            sources[uid] = evidence
    with (catalog / "queue.csv").open() as f:
        queue = {
            (r["imdb"], r["judged_at"]): r
            for r in csv.DictReader(f)
            if r["shown"] == "t" and (r["added"] == "t" or r["ignore"] == "t")
        }
    for line in prompts.read_text().splitlines():
        if not line.strip().startswith("{"):
            continue
        row = json.loads(line)
        uid = row["id"]
        record = queue.get((uid, row["judged"]))
        when = datetime.fromisoformat(row["judged"])
        if (
            not record
            or when.tzinfo is None
            or when.astimezone(timezone.utc).year < 2025
            or int(record["created_at"]) != row["arrival"]
            or abs(when.timestamp() - row["arrival"]) > 10
        ):
            counts["unmatched_or_delayed"] += 1
            continue
        add(
            uid,
            when.astimezone(timezone.utc).date().isoformat(),
            row["prompt"],
            "arrival",
            record["added"] == "t",
        )
    if not cases:
        raise ValueError("Empty cohort")
    for name, data in [
        ("inputs", cases),
        ("outcomes", labels),
        ("coverage", counts),
        ("sources", sources),
    ]:
        (root / f"{name}.json").write_text(json.dumps(data, indent=2))
    print(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    for name in ["replay", "catalog", "ranker", "prompts"]:
        parser.add_argument("--" + name, required=True, type=Path)
    prepare(**vars(parser.parse_args()))
