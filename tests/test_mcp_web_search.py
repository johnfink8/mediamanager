"""The MCP ``web_search`` tool, called through FastMCP as a client would."""

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import indexer_utils.mcp_server as mcp_server
from indexer_utils.judge.web import WebError

RESULT = {
    "title": "pgvector release notes",
    "url": "https://a.com/r",
    "host": "a.com",
    "date": "2026-05-04",
    "snippet": "What changed in this version.",
}


@pytest.fixture
def searches(monkeypatch):
    calls = []

    async def fake_search(query, freshness=None, count=10):
        calls.append((query, freshness, count))
        return [RESULT]

    monkeypatch.setattr(mcp_server, "brave_search", fake_search)
    return calls


async def test_returns_results_and_passes_arguments(searches):
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "web_search",
            {"query": "pgvector release notes", "freshness": "py", "count": 5},
        )
    assert result.structured_content == {"result": [RESULT]}
    assert searches == [("pgvector release notes", "py", 5)]


@pytest.mark.parametrize(
    "bad", [{"query": ""}, {"count": 21}, {"count": 0}, {"freshness": "decade"}]
)
async def test_bad_arguments_never_reach_brave(searches, bad):
    async with Client(mcp_server.mcp) as client:
        with pytest.raises(ToolError):
            await client.call_tool("web_search", {"query": "pgvector", **bad})
    assert searches == []


async def test_search_failure_message_reaches_the_client(monkeypatch):
    async def failing(query, freshness=None, count=10):
        raise WebError("brave search HTTP 429")

    monkeypatch.setattr(mcp_server, "brave_search", failing)
    async with Client(mcp_server.mcp) as client:
        with pytest.raises(ToolError, match="brave search HTTP 429"):
            await client.call_tool("web_search", {"query": "pgvector"})


async def test_is_annotated_read_only():
    tool = await mcp_server.mcp.get_tool("web_search")
    assert tool.annotations.readOnlyHint is True
