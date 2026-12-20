from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator, TypedDict

from openai.types import CompletionUsage


class Attempt(TypedDict):
    seconds: float
    tokens: int | None
    failed: bool


def token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


class Usage:
    def __init__(self) -> None:
        self.attempts: list[Attempt] = []

    @contextmanager
    def measure(self) -> Iterator[Usage]:
        """Keep failed calls even when validation rejects a billable completion."""
        start = time.monotonic()
        current = Attempt(seconds=0, tokens=None, failed=True)
        self.attempts.append(current)
        try:
            yield self
            current["failed"] = False
        finally:
            current["seconds"] = round(time.monotonic() - start, 3)

    def record(self, usage: CompletionUsage | None) -> None:
        if usage:
            self.attempts[-1]["tokens"] = token_count(
                usage.model_dump().get("total_tokens")
            )

    def total(self) -> dict[str, int] | None:
        tokens = [a["tokens"] for a in self.attempts]
        if not tokens or None in tokens:
            return None
        return {"total_tokens": sum(n for n in tokens if n is not None)}
