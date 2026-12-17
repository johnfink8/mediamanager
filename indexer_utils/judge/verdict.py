"""The verdict call: one chat completion, parsed into a verdict and reason."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List

from decouple import config
from openai import AsyncOpenAI, OpenAIError

MODEL = config("OPENAI_MODEL", default="qwen3.8")
VERDICTS = ("add", "lean_add", "lean_skip", "skip")
EVIDENCE = ("examples", "people", "franchise", "buzz", "metadata")
# Where each verdict sorts in the queue; ``value`` (recommended) is the top two.
SCORES = {"add": 0.9, "lean_add": 0.7, "lean_skip": 0.3, "skip": 0.1}
ATTEMPTS = 3


class JudgeError(RuntimeError):
    pass


def parse_verdict(content: str) -> Dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"no JSON object in reply: {text[:200]!r}")
    obj = json.loads(m.group(0))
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


async def call_judge(system: str, user: str) -> Dict[str, Any]:
    """The parsed verdict plus timing and token usage. Raises ``JudgeError``
    with every attempt's error once ``ATTEMPTS`` replies failed."""
    errors: List[str] = []
    async with AsyncOpenAI(
        api_key=config("OPENAI_API_KEY"),
        base_url=config("OPENAI_BASE_URL", default=None),
        timeout=600,
    ) as client:
        for _ in range(ATTEMPTS):
            started = time.monotonic()
            try:
                resp = await client.chat.completions.create(
                    model=MODEL,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    temperature=0.3,
                    max_tokens=8000,
                )
                verdict = parse_verdict(resp.choices[0].message.content or "")
            except (OpenAIError, ValueError, IndexError) as exc:
                errors.append(f"{type(exc).__name__}: {exc}"[:300])
                continue
            verdict["elapsed_s"] = round(time.monotonic() - started, 1)
            verdict["usage"] = resp.usage.model_dump() if resp.usage else None
            return verdict
    raise JudgeError(" | ".join(errors))
