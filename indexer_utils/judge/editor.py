"""Write display copy after the judgment is durable. Never rejudge an editorial failure."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any

from decouple import config
from openai import AsyncOpenAI
from sqlalchemy import Float, cast, or_, select

from ..models import IgnoreItem
from ..session import db_session
from .prompt import buzz_block, facts_block
from .usage import Usage
from .verdict import MODEL, PROMPTS, VERDICTS, reply_object

logger = logging.getLogger(__name__)
EDITOR = (PROMPTS / "editor.md").read_text()
MAX_EDITOR_ATTEMPTS = 3


async def write_copy(kind: str, attrs: dict[str, Any], usage: Usage) -> str:
    ai = attrs["ai"]
    facts = facts_block(kind, "", attrs["facts"])
    coverage = buzz_block(ai["buzz"])
    return await compose(ai["verdict"], ai["reason"], facts + "\n" + coverage, usage)


async def compose(decision: str, memo: str, source: str, usage: Usage) -> str:
    material = "\n".join(
        line
        for line in source.splitlines()
        if not line.startswith(("Release name", "Ratings:")) and "failed (" not in line
    )
    context = json.dumps(dict(decision=decision, private_memo=memo, material=material))
    with usage.measure():
        async with AsyncOpenAI(
            api_key=config("OPENAI_API_KEY"),
            base_url=config("OPENAI_BASE_URL", default=None),
            timeout=240,
            max_retries=0,
        ) as client:
            response = await client.chat.completions.create(
                model=MODEL,
                messages=[
                    {"role": "system", "content": EDITOR},
                    {"role": "user", "content": context},
                ],
                temperature=0.3,
                max_tokens=8000,
            )
        usage.record(response.usage)
        raw = response.choices[0].message.content or ""
        return validate_note(reply_object(raw).get("reason"))


def validate_note(prose: object) -> str:
    if not isinstance(prose, str) or not prose.strip() or len(prose) > 650:
        raise ValueError("Invalid editorial copy")
    return prose.strip()


async def publish_pending(limit: int = 6) -> int:
    ai = IgnoreItem.attributes["ai"]
    now = datetime.utcnow()
    async with db_session() as session:
        rows = (
            await session.execute(
                select(IgnoreItem.id, IgnoreItem.item_type, IgnoreItem.attributes)
                .where(
                    IgnoreItem.shown.is_(True),
                    IgnoreItem.ignore.is_(False),
                    IgnoreItem.added.is_(False),
                    or_(
                        IgnoreItem.defer_until.is_(None), IgnoreItem.defer_until <= now
                    ),
                    ai["verdict"].astext.in_(VERDICTS),
                    ai["annotation_id"].astext.is_not(None),
                    ai["editorial"].astext.is_(None),
                    ai["editor_failed"].astext.is_distinct_from("true"),
                    or_(
                        ai["editor_retry_at"].astext.is_(None),
                        cast(ai["editor_retry_at"].astext, Float) <= time.time(),
                    ),
                )
                .order_by(IgnoreItem.id.desc())
                .limit(limit)
            )
        ).all()
    completed = 0
    for item_id, kind, attrs in rows:
        usage = Usage()
        try:
            prose = await write_copy(kind, attrs, usage)
        except Exception:
            logger.exception("Editorial pass failed for %s", item_id)
            prose = None
        async with db_session() as session:
            row = await session.get(IgnoreItem, item_id, with_for_update=True)
            if not row or row.ignore or row.added or not row.shown:
                continue
            current = dict((row.attributes or {}).get("ai") or {})
            if (
                current.get("annotation_id") != attrs["ai"]["annotation_id"]
                or current.get("editorial")
                or current.get("editor_failed")
                or current.get("editor_failures") != attrs["ai"].get("editor_failures")
            ):
                continue
            if usage.attempts:
                current["editor_attempts"] = [
                    *current.get("editor_attempts", []),
                    *usage.attempts,
                ][-MAX_EDITOR_ATTEMPTS:]
            current.pop("editor_retry_at", None)
            if prose:
                current["editorial"] = prose
                current.pop("editor_failures", None)
                completed += 1
            else:
                # Missing facts can fail before an inference attempt is recorded.
                failures = current.get("editor_failures", 0) + 1
                current["editor_failures"] = failures
                if failures >= MAX_EDITOR_ATTEMPTS:
                    current["editor_failed"] = True
                else:
                    current["editor_retry_at"] = time.time() + 3600
            row.attributes = {**(row.attributes or {}), "ai": current}
            await session.commit()
    return completed
