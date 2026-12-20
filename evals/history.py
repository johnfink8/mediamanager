"""Evidence from dated Plex additions only. Queue creation is not a decision date."""

import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from indexer_utils.judge.facts import build_facts
from indexer_utils.judge.prompt import facts_block

TEMPLATE = Path(__file__).with_name("reconstructed.md").read_text().rstrip()


def load_history(
    catalog: Path, archive: Path, targets: set[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    owned = {}
    with (catalog / "movies.csv").open() as f:
        for row in csv.DictReader(f):
            stamp = row["plex_added"]
            if stamp.isdigit() and int(stamp) > 0:
                owned[row["imdb"]] = (
                    datetime.fromtimestamp(int(stamp), timezone.utc).date().isoformat()
                )
    mapping = json.loads((archive / "tmdb_map.json").read_text())
    facts = {}
    for uid in sorted(targets | owned.keys()):
        key = mapping.get("mv:" + uid, {}).get("tmdb_id")
        if not key:
            continue
        raw = json.loads((archive / "tmdb" / f"mv_{int(key)}.json").read_text())
        if raw.get("imdb_id") != uid or not raw.get("release_date"):
            continue
        # Exclude mutable plots, collections, reception and all popularity metadata.
        facts[uid] = build_facts(
            "mv",
            {
                k: raw.get(k)
                for k in (
                    "id",
                    "title",
                    "original_title",
                    "release_date",
                    "genres",
                    "credits",
                    "runtime",
                    "original_language",
                    "origin_country",
                    "production_companies",
                )
            },
        )
    return facts, owned


def reconstruct(
    uid: str, day: str, facts: dict[str, dict[str, Any]], owned: dict[str, str]
) -> tuple[str, dict[str, str]] | None:
    cutoff = date.fromisoformat(day)
    if uid not in facts or date.fromisoformat(facts[uid]["date"]) > cutoff:
        return None
    target = facts[uid]
    item = facts_block("mv", "", target).replace(
        "Franchise: none", "Franchise: unavailable"
    )
    people = set(target["people"])
    genres = set(target["genres"])
    candidates = []
    for key, acquired in owned.items():
        if key == uid or key not in facts or acquired >= day:
            continue
        other = facts[key]
        if other["date"] >= day or other["tmdb_id"] == target["tmdb_id"]:
            continue
        shared = sorted(people.intersection(other["people"]))
        overlap = genres.intersection(other["genres"])
        if shared or overlap:
            candidates.append((len(shared), len(overlap), acquired, key, shared))
    lines = []
    sources = {}
    for _, _, acquired, key, shared in sorted(candidates, reverse=True)[:10]:
        f = facts[key]
        sources[key] = acquired
        lines.append(
            f"- {f['title']} ({f['year']}) · {', '.join(f['genres'])} · library as of {acquired} · shared credits: {', '.join(shared) or 'none'}"
        )
    history = "\n".join(lines) or "- unavailable"
    return TEMPLATE.format(item=item, history=history), sources
