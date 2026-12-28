import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from strawberry.relay import GlobalID

from indexer_utils import mcp_server, schema, vid_utils
from indexer_utils.judge import editor, screen, train
from indexer_utils.judge.usage import Usage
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


async def test_screened_movie_stays_open_until_bulk_accept_ignores_it(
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
        row = await s.get(IgnoreItem, 1)
        assert row and not row.ignore
    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount ignoredCount }
        }""",
        variable_values={
            "input": {"ids": [str(GlobalID("IgnoreItem", "1"))], "itemType": "mv"}
        },
    )
    assert not result.errors
    assert result.data == {"acceptAllRecommended": {"addedCount": 0, "ignoredCount": 1}}
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row and row.ignore and not row.added and row.attributes
        assert row.attributes["ai"]["screened_out"]


@pytest.mark.parametrize(
    "ai",
    [{"screened_out": True, "value": None}, {"value": True}],
    ids=["screened", "recommended"],
)
@pytest.mark.parametrize(
    ("columns", "failure"),
    [
        ({"ignore": True}, {}),
        ({"added": True}, {}),
        ({"defer_until": datetime(2999, 1, 1)}, {}),
        ({}, {"failed": True}),
    ],
    ids=["ignored", "added", "deferred", "failed"],
)
async def test_bulk_accept_skips_handled_deferred_and_unassessed_titles(
    monkeypatch: pytest.MonkeyPatch,
    columns: dict[str, Any],
    failure: dict[str, bool],
    ai: dict[str, Any],
) -> None:
    before = {"ignore": False, "added": False, "defer_until": None, **columns}
    monkeypatch.setattr(schema, "addMovie", lambda uid: pytest.fail(f"Added {uid}"))
    await IgnoreItem.create(
        item_type="mv",
        uid="tt1",
        title="test",
        shown=True,
        attributes={"ai": {**ai, **failure}},
        **before,
    )

    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount ignoredCount failures }
        }""",
        variable_values={
            "input": {"ids": [str(GlobalID("IgnoreItem", "1"))], "itemType": "mv"}
        },
    )

    assert not result.errors
    assert result.data == {
        "acceptAllRecommended": {"addedCount": 0, "ignoredCount": 0, "failures": []}
    }
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row
        assert {name: getattr(row, name) for name in before} == before


@pytest.mark.parametrize(
    "review",
    [
        lambda: schema.schema.execute(
            "mutation Retry($input: RetryAiInput!) { retryAi(data: $input) { id } }",
            variable_values={"input": {"id": str(GlobalID("IgnoreItem", "1"))}},
        ),
        lambda: schema.schema.execute(
            'mutation { recheckVisible(itemType: "mv") { id } }'
        ),
        lambda: mcp_server.retry_ai(1),
        lambda: mcp_server.refresh_item(1),
        lambda: mcp_server.recheck_visible("mv"),
    ],
    ids=["retry", "recheck", "mcp-retry", "mcp-refresh", "mcp-recheck"],
)
async def test_bulk_accept_leaves_a_screened_title_open_while_it_is_reviewed(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[], Awaitable[Any]]
) -> None:
    bulk_results: list[Any] = []

    async def judge(kind: str, uid: str, title: str, attrs: dict[str, Any]) -> Any:
        bulk_results.append(
            await schema.schema.execute(
                """mutation Bulk($input: AcceptAllRecommendedInput!) {
                    acceptAllRecommended(data: $input) { addedCount ignoredCount }
                }""",
                variable_values={
                    "input": {
                        "ids": [str(GlobalID("IgnoreItem", "1"))],
                        "itemType": "mv",
                    }
                },
            )
        )
        return {**attrs, "ai": {"verdict": "add", "value": True}}

    for module in (schema, mcp_server):
        monkeypatch.setattr(module, "annotate_with_ai_async", judge)
        monkeypatch.setattr(
            module,
            "refresh_visible_item_attributes",
            lambda item: dict(item.attributes or {}),
        )
    await IgnoreItem.create(
        item_type="mv",
        uid="tt1",
        title="test",
        shown=True,
        ignore=False,
        attributes={"year": 2026, "ai": {"screened_out": True, "value": None}},
    )

    await review()

    assert [r.data for r in bulk_results] == [
        {"acceptAllRecommended": {"addedCount": 0, "ignoredCount": 0}}
    ]
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row and not row.ignore
        assert row.attributes == {"year": 2026, "ai": {"verdict": "add", "value": True}}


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

    async def write(kind: str, attrs: dict[str, Any], usage: Usage) -> str:
        usage.attempts.append(dict(seconds=1.0, tokens=4, failed=action == "retry"))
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
        assert ("editor_attempts" in result) == (action in ("retry", "publish"))
        assert row.ignore == (action == "decided")
        assert result["annotation_id"] == ("v2" if action == "superseded" else "v1")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        ("true", True),
        (False, False),
        ("false", False),
        ("maybe", None),
        (None, None),
        (1, None),
        (0, None),
    ],
)
async def test_bulk_follows_displayed_assessment(
    value: object, expected: bool | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    added: list[str] = []
    monkeypatch.setattr(schema, "addMovie", added.append)
    await IgnoreItem.create(
        item_type="mv",
        uid="tt1",
        title="test",
        shown=True,
        ignore=False,
        attributes={"ai": {"value": value}},
    )
    async with db_session() as session:
        row = await session.get(IgnoreItem, 1)
        assert row
        attr = schema.IgnoreItemType.from_sqlalchemy(row).attributes[0]
        assert isinstance(attr.details, dict) and attr.details["value"] is expected
    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount ignoredCount }
        }""",
        variable_values={
            "input": {"ids": [str(GlobalID("IgnoreItem", "1"))], "itemType": "mv"}
        },
    )
    assert not result.errors
    assert result.data == {
        "acceptAllRecommended": {
            "addedCount": int(expected is True),
            "ignoredCount": int(expected is False),
        }
    }
    assert added == (["tt1"] if expected else [])
    async with db_session() as session:
        row = await session.get(IgnoreItem, 1)
        assert (
            row
            and row.ignore == (expected is not None)
            and row.added == (expected is True)
        )


def test_parent_cleans_training_workspace_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from indexer_utils import jobs

    index = tmp_path / "screen.sqlite"
    index.write_text("previous")
    monkeypatch.setattr(screen, "INDEX", index)

    def timeout(argv: list[str], **kwargs: Any) -> None:
        (Path(argv[-1]) / "partial").write_text("data")
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        jobs.refresh_movie_screen()
    assert list(tmp_path.iterdir()) == [index] and index.read_text() == "previous"


@pytest.mark.parametrize("failure", ["malformed", "missing_facts", "recover"])
async def test_editor_retries_are_bounded_per_annotation(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    ai = dict(annotation_id="v1", verdict="lean_add", value=True, reason="original")
    await IgnoreItem.create(
        item_type="tv",
        uid="100",
        title="test",
        shown=True,
        ignore=False,
        attributes={"ai": ai},
    )
    now = 1_800_000_000
    monkeypatch.setattr(editor, "time", SimpleNamespace(time=lambda: now))
    calls = 0

    async def write(kind: str, attrs: dict[str, Any], usage: Usage) -> str:
        nonlocal calls
        calls += 1
        if failure == "missing_facts":
            raise KeyError("facts")
        with usage.measure():
            if failure == "recover" and calls == editor.MAX_EDITOR_ATTEMPTS:
                return "Worth seeing."
            raise ValueError("invalid copy")

    monkeypatch.setattr(editor, "write_copy", write)
    for n in range(1, editor.MAX_EDITOR_ATTEMPTS + 1):
        assert await editor.publish_pending() == int(
            failure == "recover" and n == editor.MAX_EDITOR_ATTEMPTS
        )
        assert await editor.publish_pending() == 0
        assert calls == n
        now += 3601
    assert await editor.publish_pending() == 0
    assert calls == editor.MAX_EDITOR_ATTEMPTS
    async with db_session() as s:
        row = await s.get(IgnoreItem, 1)
        assert row and row.attributes
        result = row.attributes["ai"]
        assert all(result[k] == v for k, v in ai.items())
        assert "editor_retry_at" not in result
        assert len(result.get("editor_attempts", [])) == (
            0 if failure == "missing_facts" else editor.MAX_EDITOR_ATTEMPTS
        )
        assert not await find_broken_pending(s)
        if failure == "recover":
            assert result["editorial"] == "Worth seeing."
            assert "editor_failed" not in result and "editor_failures" not in result
        else:
            assert result["editor_failed"] is True
            assert result["editor_failures"] == editor.MAX_EDITOR_ATTEMPTS
        row.attributes = {"ai": dict(ai, annotation_id="v2")}
        await s.commit()
    monkeypatch.setattr(editor, "write_copy", AsyncMock(return_value="New note"))
    assert await editor.publish_pending() == 1
