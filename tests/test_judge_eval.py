import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from evals.report import report
from evals.run import run
from indexer_utils.judge import verdict
from indexer_utils.judge.verdict import Strategy, judge_messages


def test_judge_shares_only_verdict_fields_and_keeps_control_blind() -> None:
    a = dict(
        verdict="lean_add",
        reason="Specific precedent",
        evidence=["people"],
        usage={"secret": 1},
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
        # Exhaust the first independent call. Only B can run without A.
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
        await run(tmp_path, folder, 1, 0, 11, 1, "arrival", False)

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
    assert [r["tokens"] for r in results] == [5, 5, 10, 10]
    assert all(r["worthwhile"] == 1 and r["recall"] == 1 for r in results)
    with pytest.raises(ValueError, match="configuration"):
        await run(tmp_path, folder, 1, 0, 11, 1, "arrival", True)


def test_freeze_separates_labels_and_rejects_future_history(tmp_path: Path) -> None:
    import numpy as np

    from evals.prepare import prepare

    folder = tmp_path / "frozen"
    (tmp_path / "fit.json").write_text(
        json.dumps(dict(valid_pos=146, models={"cast": {"cuts": {"98": 0.5}}}))
    )
    np.savez(
        tmp_path / "scores.npz",
        keys=["old"] * 6661 + ["tt1", "tt2"],
        years=[2024] * 6661 + [2025, 2025],
        cast=[1] * 6663,
    )
    (tmp_path / "queue.csv").write_text("imdb,shown,judged_at\n")
    prompts = tmp_path / "production.jsonl"
    prompts.write_text("")
    for i in [1, 2]:
        row = dict(
            key=f"mv:tt{i}",
            actual="added",
            old_ai={"reason": "secret"},
            arrived="2026-02-23",
            prompt="BASE RATE\nITEM\nTitle: Movie"
            + ("\noffered 2026-02-23" if i == 2 else ""),
        )
        (tmp_path / f"mv{i}.json").write_text(json.dumps(row))
    prepare(folder, tmp_path, tmp_path, tmp_path, prompts)
    frozen = (folder / "inputs.json").read_text()
    assert list(json.loads(frozen)) == ["tt1"]
    assert "secret" not in frozen and "added" not in frozen
    assert json.loads((folder / "outcomes.json").read_text()) == {"tt1": True}
