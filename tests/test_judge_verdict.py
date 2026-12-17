"""Parsing the judge's reply, and retrying a bad one."""

from types import SimpleNamespace
from typing import Any, List

import pytest

from indexer_utils.judge import verdict as verdict_mod
from indexer_utils.judge.verdict import JudgeError, call_judge, parse_verdict


def test_parse_strips_thinking_and_unknown_evidence() -> None:
    reply = (
        '<think>{"verdict": "add"} hmm</think>\n'
        'Here: {"verdict": "lean_skip", "reason": " Filler. ", '
        '"evidence": ["buzz", "vibes", "examples"]}'
    )
    assert parse_verdict(reply) == {
        "verdict": "lean_skip",
        "reason": "Filler.",
        "evidence": ["buzz", "examples"],
    }


@pytest.mark.parametrize(
    "reply, error",
    [
        ("no json here", "no JSON object"),
        ('{"verdict": "maybe", "reason": "x"}', "bad verdict"),
        ('{"verdict": "add", "reason": "  "}', "missing reason"),
        ('{"verdict": "add", "reason": "x", "evidence": true}', "not a list"),
        ('{"verdict": "add", "reason": "x", "evidence": null}', "not a list"),
    ],
)
def test_parse_rejects(reply: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        parse_verdict(reply)


class _Client:
    def __init__(self, replies: List[str]) -> None:
        self.replies = replies
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.calls += 1
        content = self.replies.pop(0)
        usage = SimpleNamespace(model_dump=lambda: {"total_tokens": 10})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=usage,
        )

    async def __aenter__(self) -> "_Client":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _use(monkeypatch: Any, client: _Client) -> None:
    monkeypatch.setattr(verdict_mod, "AsyncOpenAI", lambda **kwargs: client)
    monkeypatch.setattr(verdict_mod, "config", lambda key, default=None: "x")


async def test_call_retries_a_bad_reply(monkeypatch: Any) -> None:
    client = _Client(["garbage", '{"verdict": "skip", "reason": "No footprint."}'])
    _use(monkeypatch, client)
    out = await call_judge("system", "user")
    assert out["verdict"] == "skip"
    assert out["usage"] == {"total_tokens": 10}
    assert client.calls == 2


async def test_call_raises_with_every_error(monkeypatch: Any) -> None:
    client = _Client(["a", "b", "c"])
    _use(monkeypatch, client)
    with pytest.raises(JudgeError) as exc:
        await call_judge("system", "user")
    assert str(exc.value).count("no JSON object") == 3
