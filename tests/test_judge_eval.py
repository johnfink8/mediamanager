import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from evals.report import report
from evals.run import run
from indexer_utils.judge import verdict
from indexer_utils.judge.verdict import Judgement, Strategy, judge_messages


def test_judge_shares_only_verdict_fields_and_keeps_control_blind() -> None:
    a: Judgement = dict(
        elapsed_s=1.0,
        usage={"secret": 1},
        attempts=[],
        verdict="lean_add",
        reason="Specific precedent",
        evidence=["people"],
    )
    first = judge_messages("system", "evidence")
    assert first == [
        dict(role="system", content="system"),
        dict(role="user", content="evidence"),
    ]
    for arm in (Strategy.RECONSIDER, Strategy.SELF_REVIEW):
        messages = judge_messages("system", "evidence", arm, True, a)
        assert messages[:2] == first
        assert "secret" not in str(messages)
        assert ("secondary classifier" in str(messages)) == (arm == Strategy.RECONSIDER)
        assert "Specific precedent" in str(messages)
    with pytest.raises(ValueError, match="statistical"):
        judge_messages("s", "u", Strategy.INFORMED)


class Client:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        # Only B can run without A.
        text = (
            "bad"
            if len(self.calls) <= verdict.ATTEMPTS
            else '{"verdict":"lean_add","reason":"Similar audience"}'
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=SimpleNamespace(model_dump=lambda: dict(total_tokens=5)),
        )

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass


async def test_failed_initial_is_resumed_and_paired_before_grading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Client()
    monkeypatch.setattr(verdict, "AsyncOpenAI", lambda **kwargs: client)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    inputs = {
        "tt1": dict(
            prompt="BASE RATE\nITEM\nTitle: Example\n\nMOST SIMILAR\nprivate history",
            day="2026-02-23",
            group="arrival",
            inside=False,
        )
    }
    (tmp_path / "inputs.json").write_text(json.dumps(inputs))
    folder = tmp_path / "run"

    async def replay() -> None:
        await run(
            tmp_path,
            folder,
            workers=1,
            limit=0,
            seed=11,
            repeats=1,
            cohort="arrival",
            production=False,
        )

    with pytest.raises(SystemExit, match="Incomplete"):
        await replay()
    assert len(client.calls) == 4
    (tmp_path / "outcomes.json").write_text('{"tt1":true}')
    with pytest.raises(SystemExit, match="Incomplete"):
        report(tmp_path, folder)
    assert json.loads((folder / "summary.json").read_text())["paired"] == 0
    sheet = folder / "grades.csv"
    assert "private history" not in sheet.read_text()
    sheet.write_text(sheet.read_text().replace("Example,", "Example,reasonable"))
    await replay()
    await replay()
    assert len(client.calls) == 7
    assert all(
        c["temperature"] == 0.3 and c["max_tokens"] == 8000 for c in client.calls
    )
    assert "outside its broad screen" in str(client.calls[3])
    report(tmp_path, folder)
    results = json.loads((folder / "summary.json").read_text())["results"]
    assert [r["tokens"] for r in results] == [20, 5, 25, 25]
    assert results[0]["failed_attempts"] == 3
    assert all(r["worthwhile"] == 1 and r["recall"] == 1 for r in results)
    with pytest.raises(ValueError, match="configuration"):
        await run(
            tmp_path,
            folder,
            workers=1,
            limit=0,
            seed=11,
            repeats=1,
            cohort="arrival",
            production=True,
        )


def test_freeze_separates_labels_and_rejects_future_history(tmp_path: Path) -> None:
    import numpy as np

    from evals.prepare import prepare

    folder = tmp_path / "frozen"
    (tmp_path / "fit.json").write_text(
        json.dumps(
            dict(valid_pos=146, models={"cast": {"cuts": {"98": 0.5, "95": 0.7}}})
        )
    )
    np.savez(
        tmp_path / "scores.npz",
        keys=["old"] * 6661 + ["tt1", "tt2", "tt3"],
        years=[2024] * 6661 + [2025, 2025, 2027],
        cast=[1] * 6664,
    )
    (tmp_path / "movies.csv").write_text(
        "imdb,plex_added\ntt1,1234567890\ntt2,\ntt3,1577836800\ntt4,1790000000\n"
    )
    (tmp_path / "tmdb_map.json").write_text(
        json.dumps({f"mv:tt{i}": {"tmdb_id": i} for i in range(1, 5)})
    )
    (tmp_path / "tmdb").mkdir()
    for i in range(1, 5):
        (tmp_path / "tmdb" / f"mv_{i}.json").write_text(
            json.dumps(
                dict(
                    id=i,
                    imdb_id=f"tt{i}",
                    title=f"film{i}",
                    vote_average=9,
                    overview="later consensus",
                    genres=[{"name": "Drama"}],
                    release_date="2027-01-01" if i == 2 else "2020-01-01",
                )
            )
        )
    replay = tmp_path / "verdicts"
    replay.mkdir()
    (tmp_path / "queue.csv").write_text("imdb,shown,judged_at\n")
    prompts = tmp_path / "production.jsonl"
    prompts.write_text("")
    for i in [1, 2, 3]:
        row = dict(
            key=f"mv:tt{i}",
            actual="added",
            old_ai={"reason": "secret"},
            arrived="2026-02-23",
            prompt="BASE RATE\nITEM\nTitle: Movie"
            + ("\noffered 2026-02-23" if i == 2 else ""),
        )
        (replay / f"mv{i}.json").write_text(json.dumps(row))
    prepare(folder, replay, tmp_path, tmp_path, prompts)
    cases = json.loads((folder / "inputs.json").read_text())
    assert "tt3" not in cases
    assert (
        json.loads((folder / "coverage.json").read_text())["reconstructed_future_score"]
        == 1
    )
    assert cases["tt2"]["group"] == "exploratory"
    assert cases["tt1"]["group"] == "reconstructed"
    prompt = cases["tt1"]["prompt"]
    assert prompt.count("film1") == 1
    assert "film3" in prompt
    for value in ("film4", "film2", "secret", "later consensus", "Movie"):
        assert value not in prompt
    assert json.loads((folder / "sources.json").read_text()) == {
        "tt1": {"tt3": "2020-01-01"}
    }
    assert json.loads((folder / "outcomes.json").read_text()) == {
        "tt1": True,
        "tt2": True,
    }


async def test_policy_replay_shares_selective_review_and_counts_missing_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from indexer_utils.judge import editor

    client = Client()
    responses = iter(
        [
            "invalid",
            '{"verdict":"lean_skip","reason":"uncertain"}',
            '{"verdict":"add","reason":"compelling"}',
            '{"reason":"Try this one."}',
        ]
    )

    async def create(**kwargs: Any) -> Any:
        text = next(responses)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=None
            if text == "invalid"
            else SimpleNamespace(model_dump=lambda: {"total_tokens": 10}),
        )

    client.chat.completions.create = create
    for module in (verdict, editor):
        monkeypatch.setattr(module, "AsyncOpenAI", lambda **kwargs: client)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    folder = tmp_path / "policy"
    inputs = {
        f"tt{i}": dict(
            day="2026-01-01",
            group="arrival",
            inside=True,
            eligible=i == 1,
            prompt="BASE RATE\nITEM\nTitle: Movie\n\nMOST SIMILAR",
        )
        for i in (1, 2)
    }
    (tmp_path / "inputs.json").write_text(json.dumps(inputs))
    (tmp_path / "outcomes.json").write_text('{"tt1":true,"tt2":true}')

    async def capture() -> None:
        await run(
            tmp_path,
            folder,
            workers=1,
            limit=0,
            seed=1,
            repeats=1,
            cohort="arrival",
            production=True,
        )

    await capture()
    await capture()
    report(tmp_path, folder)
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["recall"] == 0.5 and summary["precision"] == 1
    assert summary["screened_adds"] == ["tt2"]
    assert summary["recovered_adds"] == 1
    cost = summary["cost"]
    assert cost["judgment"]["tokens"] is None
    assert cost["judgment"]["missing_usage"] == cost["judgment"]["retries"] == 1
    assert cost["review"]["tokens"] == cost["editor"]["tokens"] == 10
    path = folder / "tt1-0-A.json"
    path.write_text(path.read_text().replace("lean_skip", "unknown"))
    with pytest.raises(ValueError, match="bad verdict"):
        await capture()
    with pytest.raises(ValueError, match="bad verdict"):
        report(tmp_path, folder)


def test_invalid_flags_and_legacy_telemetry(tmp_path: Path) -> None:
    from evals.results import Cost, read_cases

    with pytest.raises(ValueError, match="screen flags"):
        read_cases(b'{"tt1":{"inside":true,"eligible":"false"}}')
    path = tmp_path / "tt1-0-A.json"
    path.write_text('{"attempts":[{"seconds":3,"tokens":"10","failed":false}]}')
    (tmp_path / "tt1-0-A-1.error").write_text('{"error":"unmeasured"}')
    cost = Cost()
    cost.collect(path)
    totals = cost.summary()
    assert totals["known_attempts"] == 1 and totals["known_seconds"] == 3
    assert totals["tokens"] is totals["seconds"] is totals["attempts"] is None


@pytest.mark.parametrize(
    "raw",
    [
        '<think>{"reason":"private"}</think>\n```json\n{"reason":"A tense chase."}\n```',
        'Here you go: {"reason":"A tense chase."} Hope that helps.',
    ],
)
async def test_wrapped_editor_response(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from indexer_utils.judge import editor
    from indexer_utils.judge.usage import Usage

    client = Client()
    client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=raw))], usage=None
        )
    )
    monkeypatch.setattr(editor, "AsyncOpenAI", lambda **kwargs: client)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert (
        await editor.compose("lean_add", "memo", "facts", Usage()) == "A tense chase."
    )


@pytest.mark.parametrize(
    "raw", ['[{"reason":"nested"}]', "null", "garbage", "{broken}"]
)
def test_reject_non_object_replies(raw: str) -> None:
    with pytest.raises(ValueError):
        verdict.reply_object(raw)
