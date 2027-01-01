"""The browser's only way out: an HTTP proxy that reaches public addresses only.

Chromium runs pages nobody vetted, on a home network full of unauthenticated
services. Checking URLs before navigating isn't enough: pages redirect, load
subresources and open sockets by themselves, and a hostname can resolve to a
public address when checked and a private one when used. So the browser sits on
a Docker network with no route out, and every connection it makes comes through
here, where the name is resolved once, every address it has must be public, and
the connection goes to the address that was checked.

IPv4 only, which also rules out IPv6 forms that embed a private IPv4 address.
Only ports 80 and 443: a page that rebinds its name to this network's own public
address could otherwise reach whatever the router serves there.

A refusal says whose fault it is: 502 for the site's, 503 when this network has
no working way to the internet.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import logging
import os
import socket
import struct
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger("egress")

PORTS = (80, 443)
HEAD_LIMIT = 64 * 1024
HEAD_TIMEOUT = 30.0
# For a lookup and for each of two addresses. With REFERENCE_TIMEOUT it has to
# add up to less than the browser waits for a page (render.py).
CONNECT_TIMEOUT = 5.0
# Resolves and answers whenever this network works.
REFERENCE = ("example.com", 443)
REFERENCE_TIMEOUT = 3.0
# A lookup that gets no answer holds its thread long after CONNECT_TIMEOUT. The
# reference has its own, so that a queue of those doesn't look like an outage.
_lookups = ThreadPoolExecutor(64)
_reference_lookups = ThreadPoolExecutor(2)
IDLE_TIMEOUT = 60.0
CHUNK = 64 * 1024
# Request bodies are held in memory, which every fetch shares.
MAX_BODY = 1_000_000
HOP_BY_HOP = {"connection", "proxy-connection", "keep-alive", "proxy-authorization"}

Streams = Tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Refused(Exception):
    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast


async def resolve(host: str, port: int) -> List[str]:
    infos = await asyncio.get_running_loop().run_in_executor(
        _reference_lookups if (host, port) == REFERENCE else _lookups,
        functools.partial(
            socket.getaddrinfo, host, port, socket.AF_INET, socket.SOCK_STREAM
        ),
    )
    return [str(info[4][0]) for info in infos]


async def dial(address: str, port: int) -> Streams:
    return await asyncio.open_connection(address, port)


async def _online() -> bool:
    async def reach() -> None:
        host, port = REFERENCE
        _reader, writer = await dial((await resolve(host, port))[0], port)
        writer.close()

    try:
        await asyncio.wait_for(reach(), REFERENCE_TIMEOUT)
    except (OSError, asyncio.TimeoutError):
        return False
    return True


async def _unreachable(reason: str) -> Refused:
    if await _online():
        return Refused("502 Bad Gateway", reason)
    return Refused(
        "503 Service Unavailable", f"this network can't reach the internet ({reason})"
    )


async def connect(host: str, port: int) -> Streams:
    """A connection to ``host`` at an address that was checked to be public."""
    if port not in PORTS:
        raise Refused("403 Forbidden", f"port {port} is not allowed (only 80 and 443)")
    try:
        addresses = await asyncio.wait_for(resolve(host, port), CONNECT_TIMEOUT)
    except (OSError, UnicodeError, asyncio.TimeoutError) as exc:
        why = str(exc) or "timed out"
        raise await _unreachable(
            f"could not resolve {host} to an IPv4 address: {why}"
        ) from exc
    if not addresses or not all(is_public(a) for a in addresses):
        raise Refused("403 Forbidden", f"{host} resolves to a non-public address")
    failure = ""
    for address in addresses[:2]:
        try:
            return await asyncio.wait_for(dial(address, port), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError) as exc:
            failure = str(exc) or "timed out"
    raise await _unreachable(f"could not connect to {host}:{port}: {failure}")


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await asyncio.wait_for(reader.read(CHUNK), IDLE_TIMEOUT):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


def _reset(writer: asyncio.StreamWriter) -> None:
    """Close with a reset. An ordinary close reads as the end of the response."""
    if writer.transport.is_closing():
        return
    writer.get_extra_info("socket").setsockopt(
        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
    )
    writer.transport.abort()


async def _tunnel(client: Streams, upstream: Streams) -> None:
    both = [
        asyncio.ensure_future(_copy(client[0], upstream[1])),
        asyncio.ensure_future(_copy(upstream[0], client[1])),
    ]
    try:
        await asyncio.gather(*both)
    finally:
        for task in both:
            task.cancel()


def _parse_head(head: bytes) -> Tuple[str, str, List[str], Dict[str, str]]:
    request, *lines = head.decode("latin-1").rstrip("\r\n").split("\r\n")
    try:
        method, target, _version = request.split(" ")
    except ValueError as exc:
        raise Refused("400 Bad Request", "malformed request line") from exc
    headers = {}
    for line in lines:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return method, target, lines, headers


async def _forward_http(
    client: Streams,
    opened: List[asyncio.StreamWriter],
    method: str,
    target: str,
    lines: List[str],
    headers: Dict[str, str],
) -> None:
    """Relay exactly one plain-HTTP request and its response.

    Browsers reuse a proxy connection across origins, so bytes past this
    request's body belong to some other host and are never sent to this one.
    """
    parts = urlsplit(target)
    if parts.scheme != "http" or not parts.hostname:
        raise Refused("400 Bad Request", "expected an absolute http:// URL")
    if "transfer-encoding" in headers:
        raise Refused("501 Not Implemented", "chunked request bodies are not supported")
    try:
        port, length = parts.port or 80, int(headers.get("content-length", "0"))
        if length < 0:
            raise ValueError("negative content length")
    except ValueError as exc:
        raise Refused("400 Bad Request", "malformed port or content length") from exc
    if length > MAX_BODY:
        raise Refused("413 Content Too Large", f"request body over {MAX_BODY} bytes")
    upstream = await connect(parts.hostname, port)
    opened.append(upstream[1])
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    kept = [
        line
        for line in lines
        if line.partition(":")[0].strip().lower() not in HOP_BY_HOP
    ]
    head = "\r\n".join([f"{method} {path} HTTP/1.1", *kept, "Connection: close"])
    upstream[1].write(head.encode("latin-1") + b"\r\n\r\n")
    if length:
        upstream[1].write(await client[0].readexactly(length))
    await upstream[1].drain()
    await _copy(upstream[0], client[1])


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    target = "?"
    opened = [writer]
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
        method, target, lines, headers = _parse_head(head)
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            if not host or not port.isdigit():
                raise Refused("400 Bad Request", "expected CONNECT host:port")
            upstream = await connect(host, int(port))
            opened.append(upstream[1])
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await _tunnel((reader, writer), upstream)
        else:
            await _forward_http(
                (reader, writer), opened, method, target, lines, headers
            )
    except Refused as exc:
        logger.warning("refused %s: %s", target[:200], exc)
        reason = str(exc).encode("latin-1", "replace")
        writer.write(
            b"HTTP/1.1 " + exc.status.encode() + b"\r\nX-Egress-Error: " + reason
            + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )  # fmt: skip
    except (OSError, EOFError, asyncio.LimitOverrunError, asyncio.TimeoutError) as exc:
        if target == "?" and not getattr(exc, "partial", b"?"):
            return  # a health check: connected and said nothing
        logger.info("connection for %s ended: %r", target[:200], exc)
        _reset(writer)
    finally:
        for stream in opened:
            stream.close()


async def serve(host: str, port: int) -> asyncio.AbstractServer:
    return await asyncio.start_server(handle, host, port, limit=HEAD_LIMIT)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    server = await serve("0.0.0.0", int(os.environ.get("EGRESS_PORT", "8888")))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
