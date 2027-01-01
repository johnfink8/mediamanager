"""The MCP ``web_fetch`` tool, called through FastMCP as a client would, with the
webfetch service's HTTP answers faked."""

import json

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import indexer_utils.mcp_server as mcp_server
from indexer_utils import web_fetch

PAGE = {
    "url": "https://a.com/r",
    "content_type": "text/html",
    "title": "Heat review",
    "metadata": {"author": "R. Critic"},
    "screens": ["c2NyZWVuMA==", "c2NyZWVuMQ==", "c2NyZWVuMg=="],
    "main": "A tense heist.",
    "full": "Menu\n\nA tense heist.",
    "notes": ["the page was still changing when it was captured"],
}


class FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def setex(self, key, ttl, value):
        self.data[key] = value


@pytest.fixture
def service(monkeypatch):
    """Answers with ``respond``; counts the pages it was asked to load."""

    class Service:
        asked = []
        respond = staticmethod(lambda request: httpx.Response(200, json=PAGE))

    state = Service()
    state.asked = []
    real = httpx.AsyncClient

    def handler(request):
        state.asked.append(json.loads(request.content)["url"])
        return state.respond(request)

    monkeypatch.setattr(
        web_fetch,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    redis = FakeRedis()
    monkeypatch.setattr(web_fetch, "get_redis_client", lambda: redis)
    return state


async def call(**arguments):
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "web_fetch", {"url": "https://a.com/r", **arguments}
        )
    summary, *images = result.content
    return json.loads(summary.text), images


async def test_shows_screens_by_default_with_the_notes(service):
    info, images = await call(screens=2)
    assert [(i.type, i.mimeType, i.data) for i in images] == [
        ("image", "image/webp", "c2NyZWVuMA=="),
        ("image", "image/webp", "c2NyZWVuMQ=="),
    ]
    assert (info["view"], info["total"], info["next"]) == ("screens", 3, 2)
    assert info["notes"] == PAGE["notes"]


async def test_paging_and_switching_views_load_the_page_once(service):
    info, images = await call(start=2)
    assert [i.data for i in images] == ["c2NyZWVuMg=="]
    assert info["next"] is None
    info, images = await call(view="text")
    assert (info["text"], images) == ("A tense heist.", [])
    assert info["chars"] == {"main": 14, "full_page": 20}
    info, _ = await call(view="text", full_page=True)
    assert info["text"] == PAGE["full"]
    assert service.asked == ["https://a.com/r"]


async def test_long_text_is_paged(service, monkeypatch):
    monkeypatch.setattr(mcp_server, "TEXT_CHARS", 8)
    first, _ = await call(view="text")
    second, _ = await call(view="text", start=first["next"])
    assert first["text"] + second["text"] == PAGE["main"]
    assert second["next"] is None


async def test_document_without_screens_comes_back_as_text(service):
    pdf = {**PAGE, "screens": [], "main": None, "content_type": "application/pdf"}
    service.respond = lambda request: httpx.Response(200, json=pdf)
    info, images = await call()
    assert (info["view"], info["text"], images) == ("text", PAGE["full"], [])


async def test_start_past_the_end_is_an_error(service):
    with pytest.raises(ToolError, match="past the end; this view has 3"):
        await call(start=3)


@pytest.mark.parametrize(
    "status, body, message",
    [
        (502, {"detail": "HTTP 404 from https://a.com/r: Lost"}, "HTTP 404 from"),
        (500, {"detail": "all browsers are busy"}, "failed .*: all browsers are busy"),
    ],
)
async def test_failures_reach_the_client_and_are_not_cached(
    service, status, body, message
):
    service.respond = lambda request: httpx.Response(status, json=body)
    with pytest.raises(ToolError, match=message):
        await call()
    service.respond = lambda request: httpx.Response(200, json=PAGE)
    info, _ = await call()
    assert info["title"] == "Heat review"


async def test_refresh_loads_the_page_again(service):
    first, _ = await call()
    assert first["captured"]
    await call(refresh=True)
    assert len(service.asked) == 2


async def test_page_cached_in_another_format_is_loaded_again(service, monkeypatch):
    await call()
    redis = web_fetch.get_redis_client()
    redis.data = {key: '{"old": true}' for key in redis.data}
    info, _ = await call()
    assert info["title"] == "Heat review"
    assert len(service.asked) == 2


async def test_unreadable_reply_is_our_fault_not_the_callers(service):
    service.respond = lambda request: httpx.Response(200, json={"url": "x"})
    with pytest.raises(RuntimeError, match="unreadable reply from webfetch"):
        await web_fetch.fetch_page("https://a.com/r")
    with pytest.raises(ToolError) as caught:
        await call()
    assert "unreadable" not in str(caught.value)


async def test_unreachable_service_is_named(service):
    def refuse(request):
        raise httpx.ConnectError("refused")

    service.respond = refuse
    with pytest.raises(ToolError, match="webfetch service did not answer"):
        await call()


async def test_is_annotated_read_only():
    tool = await mcp_server.mcp.get_tool("web_fetch")
    assert tool.annotations.readOnlyHint is True
