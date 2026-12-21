"""Offline paired metrics and a blind, per-movie grading sheet."""

import argparse
import csv
import hashlib
import json
import random
from pathlib import Path
from typing import Any, Optional

from indexer_utils.judge.verdict import Strategy, recommended

from .policy import policy_report
from .results import Cost, read_cases, read_result

GRADES = ("definitely", "reasonable", "waste")


def read_grades(folder: Path, ids: list[str], cases: dict[str, Any]) -> dict[str, str]:
    path = folder / "grades.csv"
    if not path.exists():
        order = ids.copy()
        random.Random(17).shuffle(order)
        with path.open("x", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["imdb", "item", "grade"])
            for uid in order:
                item = (
                    cases[uid]["prompt"]
                    .split("\nITEM\n", 1)[1]
                    .split("\n\nMOST SIMILAR", 1)[0]
                )
                writer.writerow([uid, item, ""])
    with path.open(newline="") as f:
        grades = {r["imdb"]: r["grade"].strip().lower() for r in csv.DictReader(f)}
    if grades.keys() != set(ids) or any(g and g not in GRADES for g in grades.values()):
        raise ValueError("Check grades.csv IDs and grade values")
    return grades


def report(root: Path, folder: Path, grades_folder: Optional[Path] = None) -> None:
    manifest = json.loads((folder / "manifest.json").read_text())
    raw = (root / "inputs.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["inputs"]:
        raise ValueError("Inputs changed")
    cases = read_cases(raw)
    outcomes = (root / "outcomes.json").read_bytes()
    labels = json.loads(outcomes)
    if labels.keys() != cases.keys() or not all(
        isinstance(v, bool) for v in labels.values()
    ):
        raise ValueError("Invalid outcomes")
    digest = hashlib.sha256(outcomes).hexdigest()
    if manifest.get("production"):
        coverage = root / "coverage.json"
        policy_report(
            folder,
            manifest,
            cases,
            labels,
            digest,
            json.loads(coverage.read_text()) if coverage.exists() else None,
        )
        return
    ids = manifest["ids"]
    grades = (
        read_grades(grades_folder, sorted(cases), cases)
        if grades_folder
        else read_grades(folder, ids, cases)
    )
    samples: dict[str, list[dict[str, Any]]] = {}
    missing = []
    for uid in ids:
        runs = []
        for n in range(manifest["repeats"]):
            answers = {}
            for arm in Strategy:
                path = folder / f"{uid}-{n}-{arm.value}.json"
                if path.exists():
                    answers[arm.value] = read_result(path)
                else:
                    missing.append(path.name)
            if len(answers) == len(Strategy):
                runs.append(answers)
        if len(runs) == manifest["repeats"]:
            samples[uid] = runs
    results = []
    for arm in Strategy:
        picks = hits = adds = changed = 0
        waste = graded = missed = worthwhile = 0
        cost = Cost()
        for uid in ids:
            for n in range(manifest["repeats"]):
                for stage in (
                    [Strategy.INDEPENDENT, arm] if arm.needs_initial else [arm]
                ):
                    cost.collect(folder / f"{uid}-{n}-{stage.value}.json")
        for uid, runs in samples.items():
            votes = set()
            for answers in runs:
                result = answers[arm.value]
                yes = recommended(result["verdict"])
                votes.add(yes)
                adds += labels[uid]
                picks += yes
                hits += yes and labels[uid]
                grade = grades[uid]
                graded += yes and bool(grade)
                waste += yes and grade == "waste"
                good = grade in ("definitely", "reasonable")
                worthwhile += good
                missed += good and not yes
            changed += len(votes) > 1
        total = len(samples) * manifest["repeats"]
        results.append(
            dict(
                arm=arm.value,
                decisions=total,
                recommended=picks,
                adds=adds,
                hits=hits,
                recall=hits / adds if adds else None,
                acceptance=hits / picks if picks else None,
                graded_picks=graded,
                waste=waste,
                worthwhile=worthwhile,
                missed_worthwhile=missed,
                unstable_titles=changed if manifest["repeats"] > 1 else None,
                **cost.summary(),
            )
        )
    summary = dict(
        cohort=manifest["cohort"],
        requested=len(ids),
        paired=len(samples),
        missing=missing,
        outcomes_sha256=digest,
        results=results,
    )
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    with (folder / "decisions.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["imdb", "repeat", "added", "grade", "screen", *[a.value for a in Strategy]]
        )
        for uid, runs in samples.items():
            for i, answers in enumerate(runs):
                w.writerow(
                    [
                        uid,
                        i,
                        labels[uid],
                        grades[uid],
                        cases[uid]["inside"],
                        *[answers[a.value]["verdict"] for a in Strategy],
                    ]
                )
    print(json.dumps(summary, indent=2))
    if missing:
        raise SystemExit("Incomplete paired sample")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--grades-folder",
        type=Path,
        help="Shared blind sheet covering the entire frozen dataset",
    )
    report(**vars(parser.parse_args()))
