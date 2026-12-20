import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from strawberry.relay import GlobalID

from indexer_utils import schema, vid_utils
from indexer_utils.judge import editor, screen, train
from indexer_utils.models import IgnoreItem
from indexer_utils.repairs import find_broken_pending
from indexer_utils.session import db_session


def test_missing_or_corrupt_screen_fails_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "index.sqlite"
    monkeypatch.setattr(screen, "INDEX", path)
    assert screen.screen_movie("tt1") is None
    db = sqlite3.connect(path)
    db.execute("create table screen(imdb text, eligible integer)")
    db.execute("insert into screen values ('tt1',0)")
    db.commit()
    db.close()
    assert screen.screen_movie("TT1") is False
    assert screen.screen_movie("tt2") is None
    path.write_bytes(b"broken")
    assert screen.screen_movie("tt1") is None


def test_credit_history_excludes_same_year_and_later_work() -> None:
    rows = [
        (year, f"tt{i}", "90", "Comedy", "d", "w")
        for i, year in enumerate([2020, 2021, 2021, 2022])
    ]
    _, _, x = train.matrix(rows, {k: {"actor"} for _, k, *_ in rows})
    for index in (-18, -12, -6):
        assert x[:, index].tolist() == [1, 1, 3]


async def test_screened_movie_stays_open_through_repairs_and_bulk_accept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vid_utils, "screen_movie", lambda uid: False)
    monkeypatch.setattr(vid_utils, "find_movie", lambda *args: None)

    async def unexpected(*args: Any) -> None:
        pytest.fail("Screened titles should not spend inference tokens")

    monkeypatch.setattr(vid_utils, "annotate_with_ai_async", unexpected)
    await vid_utils._afinish_movie_candidate(
        dict(
            imdb_id="tt42",
            normalized_title="Movie",
            attrs={},
            result=dict(title="Movie", year=2026),
        ),
        asyncio.Semaphore(1),
    )
    async with db_session() as s:
        assert not await find_broken_pending(s)
    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount ignoredCount }
        }""",
        variable_values={
            "input": {"ids": [str(GlobalID("IgnoreItem", "1"))], "itemType": "mv"}
        },
    )
    assert not result.errors
    assert result.data == {"acceptAllRecommended": {"addedCount": 0, "ignoredCount": 0}}
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row and not row.ignore and not row.added and row.attributes
        assert row.attributes["ai"]["screened_out"]


@pytest.mark.parametrize("action", ["publish", "retry", "decided", "superseded"])
async def test_editor_never_replaces_decisions_or_verdicts(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    ai = dict(annotation_id="v1", verdict="lean_add", reason="original")
    await IgnoreItem.create(
        item_type="mv",
        uid="tt42",
        title="test",
        shown=True,
        ignore=False,
        attributes={"ai": ai},
    )

    async def write(kind: str, attrs: dict[str, Any]) -> str:
        if action == "retry":
            raise TimeoutError()
        if action in ("superseded", "decided"):
            async with db_session() as s:
                row = await s.get(IgnoreItem, 1)
                assert row
                if action == "decided":
                    row.ignore = True
                else:
                    row.attributes = {"ai": dict(ai, annotation_id="v2")}
                await s.commit()
        return "A good reason."

    monkeypatch.setattr(editor, "write_copy", write)
    assert await editor.publish_pending() == int(action == "publish")
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row and row.attributes
        result = row.attributes["ai"]
        assert result["verdict"] == "lean_add" and result["reason"] == "original"
        assert ("editorial" in result) == (action == "publish")
        assert ("editor_retry_at" in result) == (action == "retry")
        assert row.ignore == (action == "decided")
        assert result["annotation_id"] == ("v2" if action == "superseded" else "v1")
