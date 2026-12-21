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

from indexer_utils.judge import editor, usage, verdict
from indexer_utils.judge.prompt import system_prompt
from indexer_utils.judge.verdict import MODEL, JudgeError, Strategy, call_judge

from .results import read_cases, read_note, read_result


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


async def compare(
    folder: Path,
    uid: str,
    system: str,
    user: str,
    inside: bool,
    *,
    eligible: bool | None = None,
    production: bool = False,
) -> bool:
    initial = None
    final = None
    success = True
    for arm in Strategy:
        if production and arm != verdict.next_stage(eligible, initial):
            continue
        if arm.needs_initial and initial is None:
            continue
        path = folder / f"{uid}-{arm.value}.json"
        if path.exists():
            result = read_result(path)
        else:
            started = time.time()
            try:
                answer = await call_judge(
                    system,
                    user,
                    strategy=arm,
                    within_screen=inside,
                    initial=initial if arm.needs_initial else None,
                )
            except JudgeError as exc:
                save(
                    folder / f"{uid}-{arm.value}-{time.time_ns()}.error",
                    dict(error=str(exc), started=started, attempts=exc.attempts),
                )
                if production:
                    return False
                success = False
                continue
            save(
                path,
                dict(**answer, started=started, wall_seconds=time.time() - started),
            )
            result = answer
        if arm == Strategy.INDEPENDENT:
            initial = result
        final = result
    if production and final is not None:
        path = folder / f"{uid}-editor.json"
        if path.exists():
            read_note(path)
        else:
            facts, separator, history = user.split("\nITEM\n", 1)[1].partition(
                "\n\nMOST SIMILAR"
            )
            if not separator:
                raise ValueError(f"Missing item boundary for {uid}")
            buzz = history.partition("\nBUZZ AS OF TODAY\n")[2]
            meter = usage.Usage()
            try:
                note = await editor.compose(
                    final["verdict"], final["reason"], facts + "\n" + buzz, meter
                )
            except Exception as exc:
                save(
                    folder / f"{uid}-editor-{time.time_ns()}.error",
                    dict(error=str(exc), attempts=meter.attempts),
                )
                return False
            save(path, dict(note=note, attempts=meter.attempts))
    return success


async def run(
    root: Path,
    folder: Path,
    *,
    workers: int,
    limit: int,
    seed: int,
    repeats: int,
    cohort: str,
    production: bool,
    original_rubric: bool = False,
) -> None:
    if workers < 1 or repeats < 1 or limit < 0:
        raise ValueError("Invalid run size")
    inputs = (root / "inputs.json").read_bytes()
    cases = read_cases(inputs)
    ids = sorted(k for k, r in cases.items() if r["group"] == cohort)
    random.Random(seed).shuffle(ids)
    ids = ids[: limit or None]
    if not ids or any(not re.fullmatch("tt[0-9]+", k) for k in ids):
        raise ValueError("Invalid sample")
    if production and (original_rubric or cohort == "exploratory"):
        raise ValueError(
            "Production replay requires verified inputs and the production rubric"
        )
    goal = "" if original_rubric else "\n" + verdict.GOAL
    systems = {
        r["day"]: system_prompt(date.fromisoformat(r["day"])) + goal
        for r in cases.values()
    }
    endpoint = os.environ.get("OPENAI_BASE_URL")
    if not endpoint or endpoint != config("OPENAI_BASE_URL"):
        raise ValueError("Set OPENAI_BASE_URL explicitly for private evidence")
    files = [
        Path(__file__).with_name("results.py"),
        Path(__file__),
        Path(verdict.__file__),
        Path(usage.__file__),
        Path(editor.__file__),
    ]
    freeze(
        folder,
        dict(
            production=production,
            editor=editor.EDITOR,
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
                folder,
                f"{uid}-{n}",
                systems[row["day"]],
                row["prompt"],
                row["inside"],
                eligible=row["eligible"] if production else None,
                production=production,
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
    parser.add_argument(
        "--cohort", choices=["arrival", "reconstructed", "exploratory"], required=True
    )
    parser.add_argument(
        "--production",
        action="store_true",
        help="Replay intake, selective review and editorial copy",
    )
    parser.add_argument(
        "--original-rubric",
        action="store_true",
        help="Use original rubric without shared curation goal",
    )
    asyncio.run(run(**vars(parser.parse_args())))
