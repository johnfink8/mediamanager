"""The proxy must never connect to a non-public address, however it's asked."""

import asyncio
import json
import socket
import threading
from urllib.parse import urlsplit

import egress
import pytest
import render


async def ask(request: bytes) -> bytes:
    proxy = urlsplit(render.EGRESS_URL)
    reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port)
    writer.write(request)
    reply = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return reply


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.18.0.4",
        "192.168.1.30",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
    ],
)
@pytest.mark.parametrize(
    "request_line",
    ["CONNECT inner.example:443 HTTP/1.1", "GET http://inner.example/ HTTP/1.1"],
)
async def test_non_public_addresses_are_refused(internet, address, request_line):
    internet.names["inner.example"] = address
    reply = await ask(request_line.encode() + b"\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 403")
    assert b"non-public address" in reply
    assert internet.dialed == []


async def test_one_private_address_among_public_ones_refuses_the_host(
    internet, monkeypatch
):
    async def resolve(host, port):
        return ["93.184.215.14", "10.0.0.5"]

    monkeypatch.setattr(egress, "resolve", resolve)
    with pytest.raises(egress.Refused, match="non-public"):
        await egress.connect("mixed.example", 443)
    assert internet.dialed == []


async def test_connects_to_the_address_it_checked(internet, monkeypatch):
    answers = iter([["93.184.215.14"], ["10.0.0.5"]])

    async def rebinding(host, port):
        return next(answers)

    monkeypatch.setattr(egress, "resolve", rebinding)
    _reader, writer = await egress.connect("rebind.example", 80)
    writer.close()
    assert internet.dialed == [("93.184.215.14", 80)]
    with pytest.raises(egress.Refused, match="non-public"):
        await egress.connect("rebind.example", 80)


@pytest.mark.parametrize("literal", ["127.0.0.1", "2130706433", "0x7f.1", "localhost"])
async def test_spellings_of_loopback_are_refused(literal):
    with pytest.raises(egress.Refused, match="non-public"):
        await egress.connect(literal, 80)


async def test_other_ports_are_refused(internet):
    reply = await ask(b"CONNECT site.example:5432 HTTP/1.1\r\n\r\n")
    assert b"port 5432 is not allowed" in reply


async def test_unresolvable_host_says_so(internet):
    reply = await ask(b"CONNECT nowhere.example:443 HTTP/1.1\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 502")
    assert b"could not resolve nowhere.example to an IPv4 address: not found" in reply


async def test_a_dead_site_is_not_a_dead_network(internet):
    line = b"CONNECT down.example:443 HTTP/1.1\r\n\r\n"
    assert (await ask(line)).startswith(b"HTTP/1.1 502")
    internet.online = False
    reply = await ask(line)
    assert reply.startswith(b"HTTP/1.1 503")
    assert b"this network can't reach the internet" in reply


async def test_stalled_lookups_do_not_hold_up_the_others(monkeypatch):
    answered = threading.Event()

    def getaddrinfo(host, port, *_rest):
        if host.startswith("stalled"):
            answered.wait(10)
            raise socket.gaierror("no answer")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    async def dial(address, port):
        return address, port

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(egress, "dial", dial)
    stalled = [
        asyncio.ensure_future(egress.connect(f"stalled{n}.example", 443))
        for n in range(40)
    ]
    await asyncio.sleep(0.1)
    assert await asyncio.wait_for(egress.connect("site.example", 443), 2)
    answered.set()
    await asyncio.gather(*stalled, return_exceptions=True)


async def test_browser_leaving_midway_is_not_an_error(internet, broken_site, caplog):
    proxy = urlsplit(render.EGRESS_URL)
    _reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port)
    writer.write(b"GET http://site.example/ HTTP/1.1\r\n\r\n")
    await asyncio.sleep(0.2)
    egress._reset(writer)
    await asyncio.sleep(0.8)
    assert "Unhandled exception" not in caplog.text


async def test_a_broken_response_does_not_end_like_a_whole_one(internet, broken_site):
    with pytest.raises(ConnectionResetError):
        await ask(b"GET http://site.example/ HTTP/1.1\r\n\r\n")


@pytest.mark.parametrize("length, status", [(-5, 400), (1_000_001, 413)])
async def test_request_body_sizes_are_limited(internet, length, status):
    head = f"POST http://site.example/ HTTP/1.1\r\nContent-Length: {length}\r\n\r\n"
    assert (await ask(head.encode())).startswith(f"HTTP/1.1 {status}".encode())
    assert internet.dialed == []


async def test_small_request_bodies_get_through(internet):
    head = b"POST http://site.example/echo-body HTTP/1.1\r\nHost: site.example\r\n"
    reply = await ask(head + b"Content-Length: 5\r\n\r\nquery")
    assert reply.endswith(b"query")


async def test_a_second_request_never_reaches_the_first_ones_host(internet):
    reply = await ask(
        b"GET http://site.example/echo HTTP/1.1\r\nHost: site.example\r\n"
        b"Proxy-Connection: keep-alive\r\n\r\n"
        b"GET http://other.example/api/key HTTP/1.1\r\nHost: other.example\r\n\r\n"
    )
    assert reply.count(b"HTTP/1.1 200") == 1
    assert b"secret" not in reply
    seen = json.loads(reply.split(b"\r\n\r\n", 1)[1])
    assert seen["host"] == "site.example"
    assert "proxy-connection" not in seen
