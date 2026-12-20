from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from indexer_utils.judge.verdict import next_stage, recommended

from .results import Cost, read_note, read_result


def policy_report(
    folder: Path,
    manifest: dict[str, Any],
    cases: dict[str, Any],
    labels: dict[str, bool],
    outcomes_sha256: str,
    coverage: dict[str, int] | None,
) -> None:
    costs = {stage: Cost() for stage in ("judgment", "review", "editor")}
    rows = []
    missing = []
    for uid in manifest["ids"]:
        eligible = cases[uid]["eligible"]
        for n in range(manifest["repeats"]):
            prefix = f"{uid}-{n}"
            stage = next_stage(eligible)
            initial = None
            final = "screened"
            if stage:
                path = folder / f"{prefix}-{stage.value}.json"
                costs["judgment"].collect(path)
                if not path.exists():
                    missing.append(path.name)
                    continue
                initial = read_result(path)
                final = initial["verdict"]
                review = next_stage(eligible, initial)
                if review:
                    path = folder / f"{prefix}-{review.value}.json"
                    costs["review"].collect(path)
                    if not path.exists():
                        missing.append(path.name)
                        continue
                    final = read_result(path)["verdict"]
                path = folder / f"{prefix}-editor.json"
                costs["editor"].collect(path)
                if path.exists():
                    read_note(path)
                else:
                    missing.append(path.name)
            rows.append(
                dict(
                    imdb=uid,
                    repeat=n,
                    added=labels[uid],
                    initial=initial["verdict"] if initial else None,
                    final=final,
                )
            )
    picks = [r for r in rows if recommended(r["final"])]
    hits = sum(r["added"] for r in picks)
    adds = sum(r["added"] for r in rows)
    recovered = [r for r in picks if r["initial"] == "lean_skip"]
    screened = [r for r in rows if r["final"] == "screened"]
    summary = dict(
        cohort=manifest["cohort"],
        scope="Scored holdout only (2025+ releases through arrival year). Live intake also judges unscored titles.",
        preparation_counts=coverage,
        requested_titles=len(manifest["ids"]),
        outcomes_sha256=outcomes_sha256,
        complete=not missing,
        missing=missing,
        decisions=len(rows),
        recommended=len(picks),
        adds=adds,
        hits=hits,
        recall=hits / adds if adds and not missing else None,
        precision=hits / len(picks) if picks and not missing else None,
        recovered=len(recovered),
        recovered_adds=sum(r["added"] for r in recovered),
        screened=len(screened),
        screened_adds=[r["imdb"] for r in screened if r["added"]],
        cost={k: v.summary() for k, v in costs.items()},
    )
    with (folder / "decisions.csv").open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["imdb", "repeat", "added", "initial", "final"]
        )
        writer.writeheader()
        writer.writerows(rows)
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    if missing:
        raise SystemExit("Incomplete policy replay")
