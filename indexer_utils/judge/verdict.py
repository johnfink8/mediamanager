"""The verdict call: one chat completion, parsed into a verdict and reason."""

from __future__ import annotations

import json
import re
from enum import Enum
from pathlib import Path
from typing import Any, List, Optional, TypedDict

from decouple import config
from openai import AsyncOpenAI, OpenAIError
from openai.types.chat import ChatCompletionMessageParam

from .usage import Attempt, Usage

MODEL = config("OPENAI_MODEL", default="qwen3.8")
VERDICTS = ("add", "lean_add", "lean_skip", "skip")
EVIDENCE = ("examples", "people", "franchise", "buzz", "metadata")
# Where each verdict sorts in the queue; ``value`` (recommended) is the top two.
SCORES = {"add": 0.9, "lean_add": 0.7, "lean_skip": 0.3, "skip": 0.1}
ATTEMPTS = 3


class JudgeError(RuntimeError):
    def __init__(self, message: str, attempts: list[Attempt] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


class Verdict(TypedDict):
    verdict: str
    reason: str
    evidence: list[str]


class Judgement(Verdict):
    elapsed_s: float
    usage: dict[str, int] | None
    attempts: list[Attempt]


def reply_object(content: str) -> dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    start = text.find("{")
    if start == -1:
        raise ValueError(f"no JSON object in reply: {text[:200]!r}")
    if text[:start].rstrip().endswith("["):
        raise ValueError("Expected a JSON object, got an array")
    obj, _ = json.JSONDecoder().raw_decode(text, start)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


def parse_verdict(content: str) -> Verdict:
    return validate_verdict(reply_object(content))


def validate_verdict(obj: object) -> Verdict:
    if not isinstance(obj, dict):
        raise ValueError("Expected a verdict object")
    if obj.get("verdict") not in VERDICTS:
        raise ValueError(f"bad verdict {obj.get('verdict')!r}")
    if not isinstance(obj.get("reason"), str) or not obj["reason"].strip():
        raise ValueError("missing reason")
    evidence = obj.get("evidence", [])
    if not isinstance(evidence, list):
        raise ValueError(f"evidence is not a list: {evidence!r}")
    return {
        "verdict": obj["verdict"],
        "reason": obj["reason"].strip(),
        "evidence": [e for e in evidence if e in EVIDENCE],
    }


class Strategy(str, Enum):
    INDEPENDENT = "A"
    INFORMED = "B"
    RECONSIDER = "C"
    SELF_REVIEW = "D"

    @property
    def needs_initial(self) -> bool:
        return self in (Strategy.RECONSIDER, Strategy.SELF_REVIEW)


PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
CARD = (PROMPTS / "statistical_context.md").read_text()
REVIEW = (PROMPTS / "reconsider.md").read_text()


def judge_messages(
    system: str,
    user: str,
    strategy: Strategy = Strategy.INDEPENDENT,
    within_screen: Optional[bool] = None,
    initial: Optional[Verdict] = None,
) -> List[ChatCompletionMessageParam]:
    if strategy in (Strategy.INFORMED, Strategy.RECONSIDER):
        if within_screen is None:
            raise ValueError("Missing statistical assessment")
        card = CARD.format(band="inside" if within_screen else "outside")
    else:
        card = ""
    if strategy == Strategy.INFORMED:
        system += "\n" + card
    messages: List[ChatCompletionMessageParam] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if strategy.needs_initial:
        if initial is None:
            raise ValueError("Missing initial verdict")
        answer = Verdict(
            verdict=initial["verdict"],
            reason=initial["reason"],
            evidence=initial["evidence"],
        )
        messages.append({"role": "assistant", "content": json.dumps(answer)})
        messages.append({"role": "user", "content": card + REVIEW})
    return messages


async def call_judge(
    system: str,
    user: str,
    *,
    strategy: Strategy = Strategy.INDEPENDENT,
    within_screen: Optional[bool] = None,
    initial: Optional[Verdict] = None,
) -> Judgement:
    """The parsed verdict plus timing and token usage. Raises ``JudgeError``
    with every attempt's error once ``ATTEMPTS`` replies failed."""
    messages = judge_messages(system, user, strategy, within_screen, initial)
    errors: List[str] = []
    usage = Usage()
    async with AsyncOpenAI(
        api_key=config("OPENAI_API_KEY"),
        base_url=config("OPENAI_BASE_URL", default=None),
        timeout=600,
        max_retries=0,
    ) as client:
        for _ in range(ATTEMPTS):
            try:
                with usage.measure():
                    resp = await client.chat.completions.create(
                        model=MODEL,
                        messages=messages,
                        temperature=0.3,
                        max_tokens=8000,
                    )
                    usage.record(resp.usage)
                    verdict = parse_verdict(resp.choices[0].message.content or "")
            except (OpenAIError, ValueError, IndexError) as exc:
                errors.append(f"{type(exc).__name__}: {exc}"[:300])
                continue
            return Judgement(
                **verdict,
                elapsed_s=sum(a["seconds"] for a in usage.attempts),
                usage=usage.total(),
                attempts=usage.attempts,
            )
    raise JudgeError(" | ".join(errors), usage.attempts)


GOAL = (PROMPTS / "curation_goal.md").read_text()


def recommended(verdict: str) -> bool:
    return verdict in ("add", "lean_add")


def next_stage(
    eligible: bool | None, initial: Verdict | None = None
) -> Strategy | None:
    """An unavailable screen leaves judgment to the LLM. Never expose its score."""
    if eligible is False:
        return None
    if initial is None:
        return Strategy.INDEPENDENT
    return Strategy.SELF_REVIEW if initial["verdict"] == "lean_skip" else None
