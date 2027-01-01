"""webfetch — reads web pages the way a browser shows them, for the MCP tools.

``POST /fetch {"url": …}`` renders the page in Chromium (render.py) and returns
screenshots of it, top to bottom, along with its text as markdown (extract.py): the
main content and the whole page. Documents that aren't HTML have only text.

A 502 is the site's doing and a 500 is ours; either way ``detail`` says why, in
words meant for the caller.

There is no token: the service listens only on a network shared with the app, and
all it can do is read public pages.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Dict, List, Optional
from urllib.parse import urlsplit

import extract
import render
from anyio import to_process
from fastapi import FastAPI, HTTPException
from pydantic import AnyHttpUrl, BaseModel, TypeAdapter, ValidationError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger("webfetch")

DEADLINE = 60.0
QUEUE_LIMIT = 15.0
CONCURRENT_BROWSERS = 3
_slots = asyncio.Semaphore(CONCURRENT_BROWSERS)
_web_url: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)


class FetchRequest(BaseModel):
    url: str


class FetchResult(BaseModel):
    url: str
    content_type: str
    title: str
    metadata: Dict[str, str]
    screens: List[str]
    main: Optional[str]
    full: str
    notes: List[str]


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await render.self_check()
    yield


app = FastAPI(title="webfetch", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> Dict[str, str]:
    proxy = urlsplit(render.EGRESS_URL)
    try:
        _reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port)
    except OSError as exc:
        raise HTTPException(503, f"egress proxy: {exc}") from exc
    writer.close()
    return {"status": "ok"}


async def read(url: str, progress: Optional[render.Progress] = None) -> FetchResult:
    progress = progress or render.Progress()
    try:
        url = str(_web_url.validate_python(url))
    except ValidationError as exc:
        raise render.FetchError(f"not an absolute http(s) URL: {url}") from exc
    page = await render.render(url, progress)
    progress.stage = "extracting its text"
    work = (
        functools.partial(extract.from_html, page.html)
        if page.html
        else functools.partial(extract.from_body, page.body, page.content_type)
    )
    document = await to_process.run_sync(extract.run, work, cancellable=True)
    notes = [*page.notes, *document.notes]
    if not document.full:
        notes.append("the page shows no text")
    return FetchResult(
        url=page.url,
        content_type=page.content_type,
        title=page.title or document.title,
        metadata=page.metadata,
        screens=[base64.b64encode(s).decode() for s in page.screens],
        main=document.main,
        full=document.full,
        notes=notes,
    )


@app.post("/fetch")
async def fetch(request: FetchRequest) -> FetchResult:
    url = request.url
    try:
        await asyncio.wait_for(_slots.acquire(), QUEUE_LIMIT)
    except asyncio.TimeoutError as exc:
        logger.error("%s: no free browser in %.0fs", url, QUEUE_LIMIT)
        raise HTTPException(500, "all browsers are busy; try again shortly") from exc
    progress = render.Progress()
    try:
        return await asyncio.wait_for(read(url, progress), DEADLINE)
    except asyncio.TimeoutError as exc:
        loading = progress.stage == render.LOADING
        level = logging.WARNING if loading else logging.ERROR
        logger.log(level, "%s: %.0fs ran out while %s", url, DEADLINE, progress.stage)
        if loading:
            raise HTTPException(
                502, f"{url} took longer than {DEADLINE:.0f}s to load"
            ) from exc
        raise HTTPException(
            500, f"{url}: the {DEADLINE:.0f}s limit ran out while {progress.stage}"
        ) from exc
    except (render.FetchError, extract.Unreadable) as exc:
        logger.warning("%s: %s", url, exc)
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        logger.exception("%s: failed here", url)
        summary = (str(exc).splitlines() or [""])[0]
        raise HTTPException(500, f"{type(exc).__name__}: {summary}") from exc
    finally:
        _slots.release()
