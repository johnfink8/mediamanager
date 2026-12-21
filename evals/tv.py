"""Compare the current judge with a TV rubric on the same dated premiere evidence."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from indexer_utils.judge.prompt import system_prompt
from indexer_utils.judge.verdict import (
    MODEL,
    PROMPTS,
    JudgeError,
    call_judge,
    recommended,
)

from .results import Cost, read_result
from .run import freeze, save
from .tv_screen import HOLDOUT_START

TEMPLATE = Path(__file__).with_name("tv_reconstructed.md").read_text().rstrip()
TV_GOAL = (PROMPTS / "tv_goal.md").read_text()


def evidence(
    target: dict[str, Any],
    day: str,
    series: dict[str, dict[str, Any]],
    owned: dict[str, str],
    names: dict[str, str],
) -> tuple[str, dict[str, str]]:
    def people(row: dict[str, Any]) -> set[str]:
        return set(row["cast"] + row["director"] + row["writer"])

    def display(role: str) -> str:
        return ", ".join(names[k] for k in target[role] if k in names) or "unknown"

    cast = people(target)
    genres = set(target["genres"].split(",")) - {r"\N"}
    matches = []
    for uid, stamp in owned.items():
        other = series.get(uid)
        if (
            uid == target["imdb"]
            or not other
            or not other["episode"]
            or stamp >= day
            or other["year"] > int(day[:4])
        ):
            continue
        shared = cast & people(other)
        overlap = genres.intersection(other["genres"].split(","))
        if shared or overlap:
            matches.append((len(shared), len(overlap), stamp, uid, sorted(shared)))
    lines = []
    sources = {}
    for _, _, stamp, uid, people_ids in sorted(matches, reverse=True)[:10]:
        other = series[uid]
        credits = ", ".join(names[p] for p in people_ids if p in names) or "none"
        lines.append(
            f"- {other['title']} ({other['year']}) · {other['genres']} · acquired {stamp} · shared credits: {credits}"
        )
        sources[uid] = stamp
    item = "\n".join(
        [
            f"Title: {target['title']}",
            "Type: TV series",
            f"Premiere year: {target['year']}",
            f"Genres: {target['genres']}",
            f"Pilot runtime (minutes): {target['runtime']}",
            f"Pilot director: {display('director')}",
            f"Pilot writers: {display('writer')}",
            f"Pilot cast: {display('cast')}",
        ]
    )
    return TEMPLATE.format(item=item, history="\n".join(lines) or "unknown"), sources


def prepare(root: Path, archive: Path) -> None:
    def load(name: str) -> Any:
        return json.loads((root / name).read_text())

    links = load("links.json")
    wanted = set(links.values())
    owned = load("owned.json")
    names = load("names.json")
    screen = load("screen.json")["eligible"]
    series = {}
    with (root / "catalog.jsonl").open() as f:
        for line in f:
            row = json.loads(line)
            if row["imdb"] in wanted:
                series[row["imdb"]] = row
    mapping = json.loads((archive / "tmdb_map.json").read_text())
    cases = {}
    outcomes = {}
    counts: Counter[str] = Counter()
    queue: Counter[str] = Counter()
    for r in json.loads((archive / "dataset.json").read_text())["candidates"]:
        if r["type"] != "tv":
            continue
        uid = links.get(r["uid"])
        key = mapping.get(r["key"], {}).get("tmdb_id")
        day = datetime.fromtimestamp(r["created_at"], timezone.utc).date().isoformat()
        if date.fromisoformat(day).year < HOLDOUT_START:
            counts["before_holdout"] += 1
            continue
        if r["label"] not in ("added", "skipped"):
            raise ValueError("Unknown TV decision")
        status = ("kept" if screen[uid] else "hidden") if uid in screen else "unscored"
        queue[f"{status}_{r['label']}"] += 1
        if not key or uid not in screen or uid not in series:
            counts["unscored_or_unmapped"] += 1
            continue
        raw = json.loads((archive / "tmdb" / f"tv_{int(key)}.json").read_text())
        ids = raw.get("external_ids") or {}
        if str(ids.get("tvdb_id")) != r["uid"] or ids.get("imdb_id") != uid:
            counts["unconfirmed_identity"] += 1
            continue
        first = raw.get("first_air_date")
        if (
            not first
            or date.fromisoformat(first) > date.fromisoformat(day)
            or series[uid]["year"] > int(day[:4])
        ):
            counts["unverified_premiere"] += 1
            continue
        if uid in cases:
            raise ValueError(f"Invalid candidate {uid}")
        prompt, sources = evidence(series[uid], day, series, owned, names)
        cases[uid] = dict(day=day, prompt=prompt, sources=sources, eligible=screen[uid])
        outcomes[uid] = r["label"] == "added"
        counts["reconstructed"] += 1
    if not cases:
        raise ValueError("No verified series")
    for key, data in (
        ("inputs", cases),
        ("outcomes", outcomes),
        ("coverage", counts),
        ("queue_screen", queue),
    ):
        with (root / f"{key}.json").open("x") as f:
            json.dump(data, f, indent=2)
    print(counts, queue)


def inputs(root: Path) -> tuple[str, dict[str, dict[str, Any]]]:
    raw = (root / "inputs.json").read_bytes()
    cases = json.loads(raw)
    for uid, row in cases.items():
        if not re.fullmatch("tt[0-9]+", uid) or not isinstance(row["eligible"], bool):
            raise ValueError("Invalid series identifier or eligibility")
        if uid in row["sources"] or any(
            date.fromisoformat(d) >= date.fromisoformat(row["day"])
            for d in row["sources"].values()
        ):
            raise ValueError("Invalid historical evidence")
    return hashlib.sha256(raw).hexdigest(), cases


async def compare(root: Path, workers: int) -> None:
    digest, cases = inputs(root)
    endpoint = os.environ.get("OPENAI_BASE_URL")
    if not endpoint or workers < 1 or not cases:
        raise ValueError("Set the private judge endpoint and a positive worker count")
    folder = root / "paired"
    systems = {
        r["day"]: system_prompt(date.fromisoformat(r["day"])) for r in cases.values()
    }
    freeze(
        folder,
        dict(
            inputs=digest,
            systems=systems,
            goal=TV_GOAL,
            model=MODEL,
            endpoint=endpoint,
        ),
    )
    sem = asyncio.Semaphore(workers)

    async def one(uid: str, arm: str) -> bool:
        path = folder / f"{uid}-{arm}.json"
        if path.exists():
            read_result(path)
            return True
        r = cases[uid]
        system = systems[r["day"]] + ("\n" + TV_GOAL if arm == "tv" else "")
        async with sem:
            try:
                result = await call_judge(system, r["prompt"])
            except JudgeError as exc:
                save(
                    folder
                    / f"{uid}-{arm}-{datetime.now(timezone.utc).timestamp()}.error",
                    dict(error=str(exc), attempts=exc.attempts),
                )
                return False
            save(path, result)
            print(uid, arm, flush=True)
            return True

    if not all(
        await asyncio.gather(
            *(one(uid, arm) for uid in sorted(cases) for arm in ("base", "tv"))
        )
    ):
        raise SystemExit("Incomplete, rerun to resume")


def report(root: Path) -> dict[str, Any]:
    digest, cases = inputs(root)
    folder = root / "paired"
    manifest = json.loads((folder / "manifest.json").read_text())
    labels = json.loads((root / "outcomes.json").read_text())
    if (
        manifest["inputs"] != digest
        or labels.keys() != cases.keys()
        or not all(isinstance(v, bool) for v in labels.values())
    ):
        raise ValueError("Mismatched inputs or outcomes")
    rows = {}
    costs = {arm: Cost() for arm in ("base", "tv", "tv_screened")}
    for uid, case in cases.items():
        decisions = {}
        for arm in ("base", "tv"):
            path = folder / f"{uid}-{arm}.json"
            decisions[arm] = read_result(path)["verdict"]
            costs[arm].collect(path)
        if case["eligible"]:
            costs["tv_screened"].collect(folder / f"{uid}-tv.json")
        decisions["tv_screened"] = decisions["tv"] if case["eligible"] else "screened"
        rows[uid] = dict(added=labels[uid], **decisions)
    adds = sum(labels.values())
    summary = {}
    for arm, cost in costs.items():
        picks = [
            r for r in rows.values() if r[arm] != "screened" and recommended(r[arm])
        ]
        hits = sum(r["added"] for r in picks)
        summary[arm] = dict(
            cases=len(rows),
            adds=adds,
            hits=hits,
            recommended=len(picks),
            precision=hits / len(picks) if picks else None,
            recall=hits / adds if adds else None,
            cost=cost.summary(),
        )
    save(folder / "decisions.json", rows)
    save(folder / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--report", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.root, args.prepare)
    elif args.report:
        print(json.dumps(report(args.root), indent=2))
    else:
        asyncio.run(compare(args.root, args.workers))
