import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from evals import tv, tv_catalog, tv_screen
from evals.run import save


def test_catalog_uses_only_unique_premiere_credits(tmp_path: Path) -> None:
    def write(table: str, *rows: str) -> None:
        with gzip.open(tmp_path / f"title.{table}.tsv.gz", "wt") as f:
            print("header", *(row.replace(" ", "\t") for row in rows), sep="\n", file=f)

    write(
        "episode", "p1 tt1 1 1", "p2 tt1 1 2", "p3 tt2 1 1", "p4 tt2 1 1", "p5 tt3 1 1"
    )
    write(
        "basics",
        *(f"tt{i} tvSeries Show Original 0 2025 2026 99 Drama" for i in range(1, 4)),
        *(
            f"p{i} tvEpisode Episode Original 0 {2024 if i == 5 else 2025} - 31 Drama"
            for i in range(1, 6)
        ),
    )
    write(
        "principals",
        "p1 1 pilot actor",
        "tt1 1 series actress",
        "p2 1 later actor",
        "p1 2 writer writer",
    )
    data = tv_catalog.catalog(tmp_path, 2026)
    assert data["tt1"] == dict(
        imdb="tt1",
        year=2025,
        title="Show",
        genres="Drama",
        episode="p1",
        runtime="31",
        cast=["pilot"],
        writer=["writer"],
        director=[],
    )
    assert not data["tt2"]["episode"] and not data["tt3"]["episode"]
    assert tv_screen.series_features(data.values())[0] == ["tt1"]


def test_history_rejects_conflicting_or_unconfirmed_links(tmp_path: Path) -> None:
    (tmp_path / "queue.csv").write_text(
        "uid,imdb,added,plex_added\n1,tt1,t,1704067200\n2,tt2,t,1704067200\n3,,t,1704067200\n"
    )
    (tmp_path / "sonarr.jsonl").write_text(
        '{"tvdbId":1,"imdbId":"tt1","added":"2023-02-01T00:00:00Z"}\n{"tvdbId":2,"imdbId":"tt4","added":null}\n'
    )
    (tmp_path / "tmdb_map.json").write_text('{"tv:3":{"tmdb_id":33}}')
    (tmp_path / "tmdb").mkdir()
    (tmp_path / "tmdb/tv_33.json").write_text(
        '{"external_ids":{"tvdb_id":4,"imdb_id":"tt3"}}'
    )
    assert tv_catalog.history(tmp_path, tmp_path) == (
        {"1": "tt1"},
        {"tt1": "2023-02-01"},
    )


def test_evidence_excludes_target_and_later_acquisitions() -> None:
    series = {
        k: dict(
            imdb=k,
            year=2025,
            title=k,
            episode="pilot",
            genres="Drama",
            cast=[],
            director=[],
            writer=[],
            runtime="42",
            rating=9.99,
        )
        for k in ("self", "prior", "today", "later")
    }
    prompt, sources = tv.evidence(
        series["self"],
        "2025-10-02",
        series,
        dict(
            self="2025-01-01",
            prior="2025-09-09",
            today="2025-10-02",
            later="2025-10-03",
        ),
        {},
    )
    assert sources == {"prior": "2025-09-09"}
    assert prompt.count("self") == 1
    assert "prior" in prompt and "later" not in prompt and "9.99" not in prompt


async def test_paired_replay_is_blind_resumable_and_grades_missed_additions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    async def judge(system: str, user: str) -> dict[str, Any]:
        calls.append((system, user))
        return dict(
            verdict="lean_add" if tv.TV_GOAL in system else "skip",
            reason="Pilot",
            evidence=[],
        )

    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost")
    monkeypatch.setattr(tv, "call_judge", judge)
    cases = {
        uid: dict(day="2026-01-01", sources={}, prompt="Pilot", eligible=uid == "tt2")
        for uid in ("tt1", "tt2")
    }
    save(tmp_path / "inputs.json", cases)
    await tv.compare(tmp_path, 1)
    await tv.compare(tmp_path, 1)
    assert len(calls) == 4 and {user for _, user in calls} == {"Pilot"}
    save(tmp_path / "outcomes.json", dict(tt1=True, tt2=False))
    result = tv.report(tmp_path)
    assert result["base"]["recall"] == 0
    assert result["tv"]["recall"] == 1 and result["tv"]["precision"] == 0.5
    assert result["tv_screened"]["recall"] == 0
    assert result["tv_screened"]["cost"]["calls"] == 1
    (tmp_path / "paired/tt1-tv.json").unlink()
    with pytest.raises(FileNotFoundError):
        tv.report(tmp_path)
    await tv.compare(tmp_path, 1)
    assert len(calls) == 5
    cases["tt1"]["prompt"] = "Changed"
    (tmp_path / "inputs.json").write_text(json.dumps(cases))
    with pytest.raises(ValueError, match="configuration"):
        await tv.compare(tmp_path, 1)


def test_prepare_separates_outcomes_and_rejects_future_premieres(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "archive"
    (archive / "tmdb").mkdir(parents=True)
    save(tmp_path / "links.json", {"1": "tt1", "2": "tt2"})
    save(tmp_path / "owned.json", {"tt1": "2025-01-03"})
    save(tmp_path / "names.json", {})
    save(tmp_path / "screen.json", dict(eligible={"tt1": False, "tt2": True}))
    candidates = []
    with (tmp_path / "catalog.jsonl").open("w") as f:
        for key, first in (("1", "2025-01-01"), ("2", "2025-01-05")):
            uid = "tt" + key
            print(
                json.dumps(
                    dict(
                        imdb=uid,
                        year=2025,
                        title="Example",
                        genres="Drama",
                        episode="pilot",
                        runtime="45",
                        cast=[],
                        writer=[],
                        director=[],
                    )
                ),
                file=f,
            )
            save(
                archive / f"tmdb/tv_{key}.json",
                dict(
                    first_air_date=first,
                    overview="future spoiler",
                    external_ids=dict(tvdb_id=int(key), imdb_id=uid),
                ),
            )
            candidates.append(
                dict(
                    type="tv",
                    uid=key,
                    key="tv:" + key,
                    created_at=1735776000,
                    label="added",
                )
            )
    save(archive / "tmdb_map.json", {"tv:1": {"tmdb_id": 1}, "tv:2": {"tmdb_id": 2}})
    save(archive / "dataset.json", dict(candidates=candidates))
    tv.prepare(tmp_path, archive)
    _, cases = tv.inputs(tmp_path)
    assert list(cases) == ["tt1"]
    assert "spoiler" not in cases["tt1"]["prompt"]
    assert cases["tt1"]["sources"] == {} and cases["tt1"]["eligible"] is False
    assert json.loads((tmp_path / "outcomes.json").read_text()) == {"tt1": True}
    assert tv_screen.assess(tmp_path) == {"kept": 1, "hidden": 1, "hidden_added": 1}
