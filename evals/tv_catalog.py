"""Combine private snapshots with IMDb S1E1 credits for a dated TV replay.

Supply queue.csv (TVDB uid, imdb, added t/f, plex_added Unix seconds),
optional backup.csv with the same columns, Sonarr series as sonarr.jsonl,
and IMDb title.{episode,basics,principals} and name.basics TSV gzip files.
The archive contains the replay dataset, TMDB map and cached TV details.
"""

import argparse
import csv
import gzip
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from indexer_utils.judge.train import records


def history(root: Path, archive: Path) -> tuple[dict[str, str], dict[str, str]]:
    ids: dict[str, set[str]] = defaultdict(set)
    dates: dict[str, list[str]] = defaultdict(list)

    def link(key: str, imdb: str | None) -> None:
        if key.isdigit() and int(key) > 0 and imdb and re.fullmatch(r"tt[0-9]+", imdb):
            ids[key].add(imdb)

    for source in [root / "queue.csv", *root.glob("backup.csv")]:
        with source.open() as f:
            for row in csv.DictReader(f):
                key = row["uid"]
                link(key, row["imdb"])
                stamp = row["plex_added"]
                if row["added"] == "t" and stamp.isdigit() and int(stamp) > 946684800:
                    dates[key].append(
                        datetime.fromtimestamp(int(stamp), timezone.utc)
                        .date()
                        .isoformat()
                    )
    with (root / "sonarr.jsonl").open() as f:
        for line in f:
            show = json.loads(line)
            key = str(show["tvdbId"])
            link(key, show["imdbId"])
            if show["added"]:
                day = date.fromisoformat(show["added"][:10])
                if day.year > 2000:
                    dates[key].append(day.isoformat())
    for k, v in json.loads((archive / "tmdb_map.json").read_text()).items():
        if not k.startswith("tv:") or not v.get("tmdb_id"):
            continue
        raw = json.loads(
            (archive / "tmdb" / f"tv_{int(v['tmdb_id'])}.json").read_text()
        )
        external = raw.get("external_ids") or {}
        if str(external.get("tvdb_id")) == k[3:]:
            link(k[3:], external.get("imdb_id"))
    links = {k: next(iter(v)) for k, v in ids.items() if len(v) == 1}
    owned: dict[str, str] = {}
    for key, days in dates.items():
        if key in links:
            uid = links[key]
            owned[uid] = min(*days, owned.get(uid, "9999"))
    return links, owned


def catalog(root: Path, through: int) -> dict[str, dict[str, Any]]:
    premieres: dict[str, str | None] = {}
    for episode, parent, season, number in records(root, "episode"):
        if season == number == "1":
            premieres[parent] = episode if parent not in premieres else None
    wanted = set(premieres.values())
    series: dict[str, dict[str, Any]] = {}
    pilots = {}
    for uid, kind, title, _, _, year, _, minutes, genres in records(root, "basics"):
        if not year.isdigit() or int(year) > through:
            continue
        if kind in ("tvSeries", "tvMiniSeries"):
            series[uid] = dict(
                imdb=uid,
                year=int(year),
                title=title,
                genres=genres,
                episode="",
                runtime="",
                cast=[],
                director=[],
                writer=[],
            )
        if uid in wanted and kind == "tvEpisode":
            pilots[uid] = (int(year), minutes)
    by_episode = {}
    for key, row in series.items():
        pilot = premieres.get(key)
        if pilot and pilot in pilots and pilots[pilot][0] == row["year"]:
            row.update(episode=pilot, runtime=pilots[pilot][1])
            by_episode[pilot] = row
    for uid, _, person, role, *_ in records(root, "principals"):
        if uid in by_episode and role in ("actor", "actress", "director", "writer"):
            by_episode[uid]["cast" if role in ("actor", "actress") else role].append(
                person
            )
    return series


def build(root: Path, archive: Path, through: int) -> None:
    links, owned = history(root, archive)
    series = catalog(root, through)
    people = {
        p
        for uid in set(links.values())
        if uid in series
        for role in ("cast", "writer", "director")
        for p in series[uid][role]
    }
    names = {}
    with gzip.open(root / "name.basics.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            person, name, *_ = line.split("\t", 2)
            if person in people:
                names[person] = name
    with (root / "catalog.jsonl").open("x") as f:
        for row in series.values():
            print(json.dumps(row), file=f)
    for key, values in (("links", links), ("owned", owned), ("names", names)):
        with (root / f"{key}.json").open("x") as f:
            json.dump(values, f)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--through", type=int, required=True)
    args = parser.parse_args()
    build(args.root, args.archive, args.through)
