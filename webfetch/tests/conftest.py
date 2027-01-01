"""A fake internet for webfetch: real Chromium, the real egress proxy and its
checks, with only name resolution and the final socket replaced."""

import asyncio
import errno
import ipaddress
import socket
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import egress
import pytest_asyncio
import render
import site_app
import uvicorn

PUBLIC = "93.184.215.14"
DOWN = "93.184.215.15"


@dataclass
class Internet:
    names: Dict[str, str]
    dialed: List[Tuple[str, int]] = field(default_factory=list)
    online: bool = True


@pytest_asyncio.fixture
async def internet(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    site_port = listener.getsockname()[1]
    site = uvicorn.Server(uvicorn.Config(site_app.app, log_level="warning"))
    serving = asyncio.ensure_future(site.serve(sockets=[listener]))

    net = Internet(
        names={
            egress.REFERENCE[0]: PUBLIC,
            "site.example": PUBLIC,
            "other.example": PUBLIC,
            "api.site.example": PUBLIC,
            "down.example": DOWN,
            "radarr.example": "172.18.0.4",
        }
    )

    async def resolve(host, port):
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        if host not in net.names:
            raise socket.gaierror("not found")
        return [net.names[host]]

    async def dial(address, port):
        net.dialed.append((address, port))
        if not net.online:
            raise OSError(errno.ENETUNREACH, "Network is unreachable")
        if address == DOWN:
            raise ConnectionRefusedError("Connection refused")
        return await asyncio.open_connection("127.0.0.1", site_port)

    monkeypatch.setattr(egress, "resolve", resolve)
    monkeypatch.setattr(egress, "dial", dial)
    proxy = await egress.serve("127.0.0.1", 0)
    proxy_port = proxy.sockets[0].getsockname()[1]
    monkeypatch.setattr(render, "EGRESS_URL", f"http://127.0.0.1:{proxy_port}")
    while not site.started:
        await asyncio.sleep(0.01)
    yield net
    proxy.close()
    site.should_exit = True
    await serving


@pytest_asyncio.fixture
async def broken_site(internet, monkeypatch):
    """Every site sends the start of a page of unstated length, then resets."""

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n"
        writer.write(head + b"<!DOCTYPE html><p>First half</p>" + b" " * 4096)
        await writer.drain()
        await asyncio.sleep(0.5)
        egress._reset(writer)

    site = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = site.sockets[0].getsockname()[1]

    async def dial(address, _port):
        return await asyncio.open_connection("127.0.0.1", port)

    monkeypatch.setattr(egress, "dial", dial)
    yield
    site.close()
