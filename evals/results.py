import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from indexer_utils.judge.editor import validate_note
from indexer_utils.judge.usage import Attempt, token_count
from indexer_utils.judge.verdict import Verdict, validate_verdict


def read_cases(raw: bytes) -> dict[str, dict[str, Any]]:
    cases: dict[str, dict[str, Any]] = json.loads(raw)
    for uid, case in cases.items():
        if not isinstance(case.get("inside"), bool) or (
            "eligible" in case and not isinstance(case["eligible"], bool)
        ):
            raise ValueError(f"Invalid screen flags for {uid}")
    return cases


def read_result(path: Path) -> Verdict:
    data: dict[str, Any] = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"Invalid result in {path}")
    parsed = validate_verdict(data)
    if parsed["evidence"] != data.get("evidence"):
        raise ValueError(f"Invalid evidence in {path}")
    return parsed


def read_note(path: Path) -> str:
    data = json.loads(path.read_text())
    note = data.get("note") if isinstance(data, dict) else None
    return validate_note(note)


def read_attempt(data: dict[str, Any]) -> Attempt:
    seconds = data.get("seconds")
    failed = data.get("failed")
    if (
        not isinstance(failed, bool)
        or not isinstance(seconds, (int, float))
        or isinstance(seconds, bool)
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        raise ValueError("Invalid attempt telemetry")
    return Attempt(
        failed=failed, seconds=seconds, tokens=token_count(data.get("tokens"))
    )


@dataclass
class Cost:
    attempts: list[Attempt] = field(default_factory=list)
    calls: int = 0
    unmeasured: int = 0

    def collect(self, path: Path) -> None:
        """Include exhausted attempts saved before a resumed run succeeded."""
        files = [*sorted(path.parent.glob(f"{path.stem}-*.error")), path]
        if not any(p.exists() for p in files):
            return
        self.calls += 1
        for p in files:
            if not p.exists():
                continue
            data = json.loads(p.read_text())
            if data.get("attempts"):
                self.attempts.extend(read_attempt(item) for item in data["attempts"])
            else:
                self.unmeasured += 1

    def summary(self) -> dict[str, Any]:
        missing = sum(a["tokens"] is None for a in self.attempts)
        known = sum(a["tokens"] for a in self.attempts if a["tokens"] is not None)
        failures = sum(a["failed"] for a in self.attempts)
        count = len(self.attempts)
        seconds = sum(a["seconds"] for a in self.attempts)
        if self.unmeasured:
            return dict(
                calls=self.calls,
                attempts=None,
                retries=None,
                retry_fraction=None,
                failed_attempts=None,
                failure_rate=None,
                tokens=None,
                known_tokens=known,
                known_seconds=round(seconds, 3),
                known_attempts=count,
                unmeasured_calls=self.unmeasured,
                missing_usage=None,
                seconds=None,
                mean_seconds=None,
            )
        return dict(
            calls=self.calls,
            attempts=count,
            retries=count - self.calls,
            retry_fraction=(count - self.calls) / count if count else None,
            failed_attempts=failures,
            failure_rate=failures / count if count else None,
            tokens=None if missing else known,
            known_tokens=known,
            missing_usage=missing,
            seconds=round(seconds, 3),
            mean_seconds=round(seconds / self.calls, 3) if self.calls else None,
        )
