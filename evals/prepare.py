"""Freeze arrival and reconstructed cohorts separately from their outcomes."""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np


def prepare(
    root: Path, replay: Path, catalog: Path, ranker: Path, prompts: Path
) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    fit = json.loads((ranker / "fit.json").read_text())
    cut = fit["models"]["cast"]["cuts"]["98"]
    with np.load(ranker / "scores.npz") as scores:
        valid = scores["years"] == 2024
        if fit["valid_pos"] != 146 or int((scores["cast"][valid] >= cut).sum()) != 6661:
            raise ValueError("Statistical prompt needs recalibration for this ranker")
        bands = {
            str(k): bool(p >= cut)
            for k, p, y in zip(scores["keys"], scores["cast"], scores["years"])
            if y >= 2025
        }
    counts: Counter[str] = Counter()
    cases: dict[str, dict[str, Any]] = {}
    labels: dict[str, bool] = {}

    def add(uid: str, day: str, prompt: str, group: str, added: bool) -> None:
        if uid not in bands:
            counts[group + "_no_heldout_score"] += 1
            return
        if not re.fullmatch("tt[0-9]+", uid) or uid in cases:
            raise ValueError(f"Invalid or duplicate key {uid}")
        if not prompt.startswith("BASE RATE") or "\nITEM\nTitle: " not in prompt:
            raise ValueError(f"Malformed prompt {uid}")
        if (
            any(d >= day for d in re.findall(r"offered (\d{4}-\d\d-\d\d)", prompt))
            and group == "reconstructed"
        ):
            counts["ambiguous_history"] += 1
            return
        cases[uid] = dict(day=day, prompt=prompt, group=group, inside=bands[uid])
        labels[uid] = added
        counts[group] += 1

    for path in sorted(replay.glob("mv*.json")):
        row = json.loads(path.read_text())
        if not row.get("prompt") or row.get("actual") not in ("added", "skipped"):
            counts["missing_replay"] += 1
            continue
        add(
            row["key"].split(":")[1],
            row["arrived"],
            row["prompt"],
            "reconstructed",
            row["actual"] == "added",
        )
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
            or int(record["created_at"]) != row["arrival"]
            or abs(when.timestamp() - row["arrival"]) > 10
        ):
            counts["unmatched_or_delayed"] += 1
            continue
        add(uid, row["judged"][:10], row["prompt"], "arrival", record["added"] == "t")
    if not cases:
        raise ValueError("Empty cohort")
    for name, data in [("inputs", cases), ("outcomes", labels), ("coverage", counts)]:
        (root / f"{name}.json").write_text(json.dumps(data, indent=2))
    print(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    for name in ["replay", "catalog", "ranker", "prompts"]:
        parser.add_argument("--" + name, required=True, type=Path)
    prepare(**vars(parser.parse_args()))
