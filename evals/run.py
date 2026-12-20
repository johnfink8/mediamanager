"""Paired replay. No access to the outcome file or live retrieval."""

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import time
from datetime import date
from pathlib import Path
from typing import Any

from decouple import config

from indexer_utils.judge import verdict
from indexer_utils.judge.prompt import system_prompt
from indexer_utils.judge.verdict import MODEL, PROMPTS, JudgeError, Strategy, call_judge


def save(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def freeze(folder: Path, settings: dict[str, Any]) -> None:
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = folder / "manifest.json"
    if path.exists():
        if json.loads(path.read_text()) != settings:
            raise ValueError("Run configuration changed. Use a fresh run directory.")
    else:
        save(path, settings)


async def compare(folder: Path, uid: str, system: str, user: str, inside: bool) -> bool:
    initial = None
    success = True
    for arm in Strategy:
        if arm.needs_initial and initial is None:
            continue
        path = folder / f"{uid}-{arm.value}.json"
        if path.exists():
            result = json.loads(path.read_text())
        else:
            started = time.time()
            try:
                result = await call_judge(
                    system,
                    user,
                    strategy=arm,
                    within_screen=inside,
                    initial=initial if arm.needs_initial else None,
                )
            except JudgeError as exc:
                save(
                    folder / f"{uid}-{arm.value}-{time.time_ns()}.error",
                    dict(error=str(exc), started=started),
                )
                success = False
                continue
            result.update(started=started, wall_seconds=time.time() - started)
            save(path, result)
        if arm == Strategy.INDEPENDENT:
            initial = result
    return success


async def run(
    root: Path,
    folder: Path,
    workers: int,
    limit: int,
    seed: int,
    repeats: int,
    cohort: str,
    production: bool,
) -> None:
    if workers < 1 or repeats < 1 or limit < 0:
        raise ValueError("Invalid run size")
    inputs = (root / "inputs.json").read_bytes()
    cases = json.loads(inputs)
    ids = sorted(k for k, r in cases.items() if r["group"] == cohort)
    random.Random(seed).shuffle(ids)
    ids = ids[: limit or None]
    if not ids or any(not re.fullmatch("tt[0-9]+", k) for k in ids):
        raise ValueError("Invalid sample")
    goal = "" if production else "\n" + (PROMPTS / "curation_goal.md").read_text()
    systems = {
        r["day"]: system_prompt(date.fromisoformat(r["day"])) + goal
        for r in cases.values()
    }
    endpoint = os.environ.get("OPENAI_BASE_URL")
    if not endpoint or endpoint != config("OPENAI_BASE_URL"):
        raise ValueError("Set OPENAI_BASE_URL explicitly for private evidence")
    files = [Path(__file__), Path(verdict.__file__)]
    freeze(
        folder,
        dict(
            ids=ids,
            seed=seed,
            repeats=repeats,
            cohort=cohort,
            model=MODEL,
            endpoint=endpoint,
            inputs=hashlib.sha256(inputs).hexdigest(),
            systems=systems,
            card=verdict.CARD,
            review=verdict.REVIEW,
            code={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        ),
    )
    sem = asyncio.Semaphore(workers)

    async def one(uid: str, n: int) -> bool:
        row = cases[uid]
        async with sem:
            ok = await compare(
                folder, f"{uid}-{n}", systems[row["day"]], row["prompt"], row["inside"]
            )
            print(uid, n, "complete" if ok else "incomplete", flush=True)
            return ok

    if not all(await asyncio.gather(*(one(k, n) for n in range(repeats) for k in ids))):
        raise SystemExit("Incomplete run. Retry with the same command.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--cohort", choices=["arrival", "reconstructed"], required=True)
    parser.add_argument(
        "--production",
        action="store_true",
        help="Use original rubric without shared curation goal",
    )
    asyncio.run(run(**vars(parser.parse_args())))
