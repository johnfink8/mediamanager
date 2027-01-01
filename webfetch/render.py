"""Load a page in real Chromium and capture what it shows once it settles: as
screenshots, and as the HTML of what is displayed.

Every fetch gets its own browser process, so pages share no state and a crash or
hang costs one fetch. The browser keeps its sandbox on and has no network except
the egress proxy (see egress.py).

``FetchError`` means the site is the reason there is no page. Any other exception
is a failure here.
"""

from __future__ import annotations

import asyncio
import errno
import os
import pathlib
import re
import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import (
    Any,
    AsyncIterator,
    Dict,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)
from urllib.parse import urldefrag, urlsplit

import httpx
from playwright.async_api import (
    Browser,
    Frame,
    Page,
    Request,
    Response,
    Route,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError

EGRESS_URL = os.environ.get("EGRESS_URL", "http://webfetch-egress:8888")
# Any public address: this container must have no route to it.
OUTSIDE = ("1.1.1.1", 443)
_HERE = pathlib.Path(__file__).parent
SNAPSHOT_JS = (_HERE / "snapshot.js").read_text()
UNCOVER_JS = (_HERE / "uncover.js").read_text()

# Claude reads an image in 28px patches and shrinks it past 1568 of them or 1568px
# a side (the tighter of its model tiers), which blurs small text. Screens are cut
# to fit: 1036x1176 at the default width.
PATCH = 28
MAX_PATCHES = 1568
MIN_WIDTH = 37 * PATCH
MAX_WIDTH = 56 * PATCH
# Repeated between consecutive screens so that no line of text is only ever cut.
OVERLAP = 56
MAX_SCREENS = 30
SCREEN_QUALITY = 60

NAVIGATION_TIMEOUT = 20.0
SCREENSHOT_TIMEOUT = 10.0
SETTLE_LIMIT = 12.0
RESETTLE_LIMIT = 5.0
# The page is settled once it has stopped changing for QUIET with no requests in
# flight, or for STILL with only images and other sites' (trackers never finish).
# Its own site's code and data are waited for up to the limit.
QUIET = 0.6
STILL = 2.5
POLL = 0.15
SCROLL_STEPS = 40
# For what a page adds at the bottom once it has been scrolled.
RESCROLL_STEPS = 15
SCROLL_PAUSE_MS = 80
MAX_HTML = 5_000_000
MAX_DOWNLOAD = 25_000_000
ERROR_EXCERPT = 300

HTML_TYPES = ("", "text/html", "application/xhtml+xml")
AWAITED_RESOURCES = {"document", "script", "stylesheet", "xhr", "fetch", "image"}
# What a page is built from: without one of these, content may be missing.
ESSENTIAL_RESOURCES = {"script", "stylesheet", "xhr", "fetch"}
SHARED_SUFFIXES = {"ac", "co", "com", "edu", "gov", "net", "org"}
# Everything the browser asks for goes through the proxy, so these are never about
# the site.
OUR_ERRORS = {
    "ERR_ADDRESS_UNREACHABLE",
    "ERR_FAILED",
    "ERR_INSUFFICIENT_RESOURCES",
    "ERR_INTERNET_DISCONNECTED",
    "ERR_NAME_NOT_RESOLVED",
    "ERR_NETWORK_ACCESS_DENIED",
    "ERR_NETWORK_CHANGED",
    "ERR_OUT_OF_MEMORY",
    "ERR_PROXY_CONNECTION_FAILED",
    "ERR_UNEXPECTED",
}

MEASURE_JS = """() => [
  location.href,
  document.readyState === "loading",
  document.getElementsByTagName("*").length,
  document.body ? document.body.innerText.length : 0,
  document.scrollingElement ? document.scrollingElement.scrollHeight : 0,
]"""
# [width the page needs, height hidden inside a scrolling container when the page
# itself doesn't scroll].
EXTENT_JS = """() => {
  const page = document.scrollingElement || document.documentElement;
  let inner = 0;
  if (page.scrollHeight <= window.innerHeight + 50) {
    for (const el of document.querySelectorAll("body *")) {
      const hidden = el.scrollHeight - el.clientHeight;
      if (hidden <= inner || el.clientWidth < window.innerWidth / 2) continue;
      if (["auto", "scroll"].includes(getComputedStyle(el).overflowY)) inner = hidden;
    }
  }
  return [page.scrollWidth, inner];
}"""
# Lets a page scroll again when a dialog has pinned or clipped it in place.
UNLOCK_JS = """() => {
  const { body, documentElement: root } = document;
  if (!body) return;
  const clipped =
    (document.scrollingElement || root).scrollHeight <= window.innerHeight + 50 &&
    body.scrollHeight > window.innerHeight + 50;
  if (!clipped && getComputedStyle(body).position !== "fixed") return;
  for (const el of [root, body]) {
    el.style.setProperty("overflow", "visible", "important");
    el.style.setProperty("position", "static", "important");
  }
}"""
# Scrolls down from ``from`` to trigger lazy loading, then returns to the top. Gives
# how far down it has seen, whether the page would not scroll, and every line of text
# seen on the way.
SCROLL_JS = """async ([from, steps, pause]) => {
  const page = document.scrollingElement || document.documentElement;
  const seen = new Set();
  let reached = 0;
  let stuck = false;
  if (from) window.scrollTo({ top: from - window.innerHeight, behavior: "instant" });
  for (let i = 0; i < steps; i++) {
    for (const line of (document.body ? document.body.innerText : "").split("\\n")) {
      if (line.trim()) seen.add(line.trim());
    }
    reached = Math.ceil(window.scrollY + window.innerHeight);
    if (reached >= page.scrollHeight) break;
    const before = window.scrollY;
    window.scrollBy({ top: window.innerHeight, behavior: "instant" });
    await new Promise((done) => setTimeout(done, pause));
    stuck = window.scrollY <= before;
    if (stuck) break;
  }
  window.scrollTo({ top: 0, behavior: "instant" });
  return [reached, stuck, [...seen]];
}"""
# Whether the page seems to draw only what is in view, as long lists do: much of the
# text seen while scrolling is gone again, or a long stretch is blank. Tickers and
# rotating banners lose a little text.
DRAWS_IN_VIEW_JS = """(seen) => {
  const text = document.body ? document.body.innerText : "";
  const now = new Set(text.split("\\n").map((line) => line.trim()));
  const gone = seen.filter((line) => !now.has(line)).join("").length;
  if (gone > 500 && gone > text.length / 10) return true;

  const LEAVES = new Set([
    "img", "svg", "canvas", "video", "iframe", "object", "embed", "input", "textarea",
  ]);
  const drawn = [];
  const visit = (el) => {
    const leaf = LEAVES.has(el.localName);
    const opaque = el.localName.includes("-") && !el.shadowRoot && !el.children.length;
    if (
      leaf || opaque || getComputedStyle(el).backgroundImage !== "none" ||
      [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.data.trim())
    ) {
      const box = el.getBoundingClientRect();
      if (box.height) drawn.push([box.top + window.scrollY, box.bottom + window.scrollY]);
    }
    if (leaf) return;
    for (const child of el.shadowRoot ? el.shadowRoot.children : []) visit(child);
    for (const child of el.children) visit(child);
  };
  if (document.body) visit(document.body);
  const page = document.scrollingElement || document.documentElement;
  drawn.push([page.scrollHeight, page.scrollHeight]);
  let bottom = 0;
  let blank = 0;
  for (const [from, to] of drawn.sort((a, b) => a[0] - b[0])) {
    blank = Math.max(blank, from - bottom);
    bottom = Math.max(bottom, to);
  }
  return blank > window.innerHeight * 1.5;
}"""
HEIGHT_JS = "(document.scrollingElement || document.documentElement).scrollHeight"
EXCERPT_JS = (
    "(n) => [document.title, document.body ? document.body.innerText.slice(0, n) : '']"
)


class FetchError(RuntimeError):
    """The site gave no readable page, for the reason in the message."""


LOADING = "loading"


@dataclass
class Progress:
    """What a fetch is busy with, so that one that runs out of time says on what."""

    stage: str = "starting the browser"


@dataclass
class Fetched:
    """A captured page (``html`` and ``screens``, top to bottom, as WebP) or a
    non-HTML document (``body``)."""

    url: str
    content_type: str
    html: str = ""
    screens: List[bytes] = field(default_factory=list)
    body: bytes = b""
    title: str = ""
    metadata: Dict[str, str] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)


def _content_type(response: Response) -> str:
    raw: str = response.headers.get("content-type", "")
    return raw.split(";")[0].strip().lower()


def _is_file(response: Optional[Response]) -> bool:
    """A document Chromium downloads or shows in a viewer."""
    return (
        response is not None
        and response.status < 400
        and _content_type(response) not in HTML_TYPES
    )


def _site(url: str) -> str:
    """The part of a hostname one owner controls: example.com, example.co.uk."""
    labels = (urlsplit(url).hostname or "").split(".")
    shared = len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in SHARED_SUFFIXES
    return ".".join(labels[-3 if shared else -2 :])


def _listed(items: Sequence[str], limit: int = 5) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} and {len(items) - limit} more" if len(items) > limit else shown


class _Watch:
    """What the page is showing, and how its requests are doing."""

    def __init__(self, page: Page) -> None:
        # The last answer to a main-frame navigation, and the one on display. They
        # differ when the navigation became a download or an error page.
        self.arriving: Optional[Response] = None
        self.document: Optional[Response] = None
        self.failed_url = ""
        self.failure = ""
        self.cut_short = False
        self.pending: Set[Request] = set()
        self._unloaded: Dict[str, str] = {}
        # Hosts of other sites whose code or data failed, in order.
        self._elsewhere: Dict[str, None] = {}
        self._page = page
        page.on("request", self._on_request)
        page.on("requestfinished", self.pending.discard)
        page.on("requestfailed", self._on_failed)
        page.on("response", self._on_response)
        page.on("framenavigated", self._on_navigated)

    def _is_main_document(self, request: Request) -> bool:
        if not request.is_navigation_request():
            return False
        main: bool = request.frame == self._page.main_frame
        return main

    def _is_essential(self, request: Request) -> bool:
        """The page's own code or data; another site's is likely an ad or tracker."""
        return request.resource_type in ESSENTIAL_RESOURCES and (
            _site(request.url) == _site(self._page.url)
        )

    def _missed(self, request: Request, why: str) -> None:
        if self._is_essential(request):
            self._unloaded[request.url.split("?")[0]] = why
        elif request.resource_type in ESSENTIAL_RESOURCES:
            self._elsewhere[urlsplit(request.url).hostname or request.url] = None

    def _on_request(self, request: Request) -> None:
        if request.resource_type in AWAITED_RESOURCES:
            self.pending.add(request)

    def _on_failed(self, request: Request) -> None:
        self.pending.discard(request)
        failure = request.failure or "failed"
        if self._is_main_document(request):
            self.failed_url, self.failure = request.url, failure
            if self.document and self.document.request == request:
                self.cut_short = True
        # A page cancels its own requests as a matter of course.
        elif "ERR_ABORTED" not in failure:
            self._missed(request, failure)

    def _on_response(self, response: Response) -> None:
        if self._is_main_document(response.request):
            self.arriving = response
        elif response.status >= 400:
            self._missed(response.request, f"HTTP {response.status}")

    def _on_navigated(self, frame: Frame) -> None:
        arriving = self.arriving
        if frame != self._page.main_frame or arriving in (None, self.document):
            return
        if arriving and urldefrag(arriving.url).url == urldefrag(frame.url).url:
            self.document = arriving
            self.failed_url = self.failure = ""
            self.cut_short = False
            self._unloaded.clear()
            self._elsewhere.clear()

    @property
    def awaiting_essentials(self) -> List[str]:
        return [r.url.split("?")[0] for r in self.pending if self._is_essential(r)]

    @property
    def unloaded(self) -> List[str]:
        waiting = {url: "no answer yet" for url in self.awaiting_essentials}
        return [f"{url} ({why})" for url, why in {**self._unloaded, **waiting}.items()]

    @property
    def lacking_elsewhere(self) -> List[str]:
        """Hosts of other sites that owe the page code or data."""
        waiting = {
            urlsplit(request.url).hostname or request.url: None
            for request in self.pending
            if request.resource_type in ESSENTIAL_RESOURCES
            and not self._is_essential(request)
        }
        return list({**self._elsewhere, **waiting})

    @property
    def challenged(self) -> bool:
        """The site answered with a bot check (Cloudflare, AWS WAF) in place of
        the page. Some clear by themselves in a real browser."""
        headers = self.document.headers if self.document else {}
        return headers.get("cf-mitigated") == "challenge" or (
            "x-amzn-waf-action" in headers
        )


def screen_height(width: int) -> int:
    """The tallest screen of this width that Claude reads at full resolution."""
    return MAX_PATCHES // -(-width // PATCH) * PATCH


@asynccontextmanager
async def _browser() -> AsyncIterator[Browser]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chromium",
            chromium_sandbox=True,
            # Chromium sends loopback around the proxy unless told otherwise.
            proxy={"server": EGRESS_URL, "bypass": "<-loopback>"},
            # WebRTC's UDP ignores the proxy. Chromium ignores switches it doesn't
            # know, and headless-shell has another name for this one.
            args=["--webrtc-ip-handling-policy=disable_non_proxied_udp"],
        )
        try:
            yield browser
        finally:
            await browser.close()


def _user_agent(version: str) -> str:
    """Chromium's own, as it reads with a window: many sites serve the headless
    string an error page."""
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{version.split('.')[0]}.0.0.0 Safari/537.36"
    )


def _origin(url: str) -> Tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


def _skipped(request: Request, page: Page) -> bool:
    """Audio and video, and frames from other origins. Those are mostly ads, each
    its own renderer process: a handful of ad-heavy pages with their frames
    loaded run a 3 GB container out of memory."""
    if request.resource_type == "media":
        return True
    return (
        request.is_navigation_request()
        and request.frame != page.main_frame
        and _origin(request.url) != _origin(page.url)
    )


async def _new_page(browser: Browser) -> Page:
    context = await browser.new_context(
        user_agent=_user_agent(browser.version),
        viewport={"width": MIN_WIDTH, "height": screen_height(MIN_WIDTH)},
        locale="en-US",
        service_workers="block",
        accept_downloads=False,
    )
    page = await context.new_page()

    async def admit(route: Route) -> None:
        if _skipped(route.request, page):
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/*", admit)
    return page


class Refusal(NamedTuple):
    """The proxy's reason for not connecting. 503 means no site could be reached."""

    status: int
    reason: str

    def error(self, url: str) -> Exception:
        kind = RuntimeError if self.status == 503 else FetchError
        return kind(f"could not load {url}: {self.reason}")


async def egress_refusal(url: str) -> Optional[Refusal]:
    """Why the proxy won't connect to ``url``'s host, or None when it will.
    Chromium reports every refused tunnel as the same error, without the reason."""
    target, proxy = urlsplit(url), urlsplit(EGRESS_URL)
    port = target.port or (443 if target.scheme == "https" else 80)
    try:
        reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port)
        try:
            writer.write(f"CONNECT {target.hostname}:{port} HTTP/1.1\r\n\r\n".encode())
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        finally:
            writer.close()
    except (OSError, EOFError) as exc:
        raise RuntimeError(
            f"the egress proxy at {EGRESS_URL} is not answering: {exc!r}"
        ) from exc
    match = re.search(r"^X-Egress-Error: (.*)\r$", head, re.M)
    return Refusal(int(head.split(" ")[1]), match.group(1)) if match else None


def _passed_on_refusal(status: int, headers: Mapping[str, str]) -> Optional[Refusal]:
    """The same, from the proxy's answer to a plain-HTTP request."""
    reason = headers.get("x-egress-error")
    return Refusal(status, reason) if reason else None


async def _failure(message: str, watch: _Watch, url: str) -> Exception:
    """The error for a navigation that ended without a page."""
    url = watch.failed_url or url
    answer = watch.arriving
    if answer and (refusal := _passed_on_refusal(answer.status, answer.headers)):
        return refusal.error(answer.url)
    match = re.search(r"net::(ERR_\w+)", message)
    if match is None:
        if "Timeout" in message:
            return FetchError(f"no response from {url} in {NAVIGATION_TIMEOUT:.0f}s")
        return RuntimeError(f"the browser failed on {url}: {message.splitlines()[0]}")
    code = match.group(1)
    if code == "ERR_HTTP_RESPONSE_CODE_FAILURE" and answer:
        return FetchError(f"HTTP {answer.status} from {answer.url}, with no page")
    if code in ("ERR_PROXY_CONNECTION_FAILED", "ERR_TUNNEL_CONNECTION_FAILED"):
        if refusal := await egress_refusal(url):
            return refusal.error(url)
    kind = RuntimeError if code in OUR_ERRORS else FetchError
    return kind(f"could not load {url}: {code}")


def _navigated_away(exc: PlaywrightError) -> bool:
    return "Execution context was destroyed" in exc.message


async def _measure(page: Page) -> Optional[List[Any]]:
    """A fingerprint that changes while the page does; None mid-navigation."""
    try:
        result: List[Any] = await page.evaluate(MEASURE_JS)
        return result
    except PlaywrightError as exc:
        if _navigated_away(exc):
            return None
        raise


async def _settle(page: Page, watch: _Watch, limit: float) -> bool:
    """Wait for the page to stop changing. False when it still was at ``limit``."""
    clock = asyncio.get_running_loop().time
    end = clock() + limit
    last: Optional[List[Any]] = None
    since = clock()
    while clock() < end:
        now = await _measure(page)
        busy = now is None or now[1] or watch.challenged
        if busy or now != last:
            last, since = now, clock()
        elif not watch.awaiting_essentials:
            if clock() - since >= (STILL if watch.pending else QUIET):
                return True
        await asyncio.sleep(POLL)
    return clock() - since >= QUIET


async def _fit(page: Page) -> bool:
    """Size the window so the whole page can be seen: as wide as its layout needs,
    and tall enough to open up an app that scrolls inside itself. Returns whether
    that changed the window."""
    window = page.viewport_size
    assert window is not None
    needed, inner = await page.evaluate(EXTENT_JS)
    width = min(max(int(needed), window["width"]), MAX_WIDTH)
    opened = window["height"] > screen_height(window["width"])
    height = (window["height"] if opened else screen_height(width)) + int(inner)
    height = min(height, MAX_SCREENS * screen_height(width))
    if (width, height) == (window["width"], window["height"]):
        return False
    await page.set_viewport_size({"width": width, "height": height})
    return True


async def _show_at_once(page: Page) -> None:
    """Make the window as tall as the page, up to what will be captured."""
    window = page.viewport_size
    assert window is not None
    height = min(
        int(await page.evaluate(HEIGHT_JS)),
        MAX_SCREENS * screen_height(window["width"]),
    )
    await page.set_viewport_size(
        {"width": window["width"], "height": max(window["height"], height)}
    )


async def _screenshots(page: Page) -> Tuple[List[bytes], int]:
    """The page top to bottom, and how many screens it has in all."""
    window = page.viewport_size
    assert window is not None
    width = window["width"]
    height = int(await page.evaluate(HEIGHT_JS))
    tall = screen_height(width)
    step = tall - OVERLAP
    total = max(1, -(-(height - OVERLAP) // step))
    screens = []
    for top in range(0, min(total, MAX_SCREENS) * step, step):
        screens.append(
            await page.screenshot(
                type="webp",
                quality=SCREEN_QUALITY,
                full_page=True,
                animations="disabled",
                timeout=SCREENSHOT_TIMEOUT * 1000,
                clip={
                    "x": 0,
                    "y": top,
                    "width": width,
                    "height": min(tall, height - top),
                },
            )
        )
    return screens, total


async def _landed_on_page(page: Page, watch: _Watch, url: str) -> bool:
    """Whether the browser is showing a web page; False for a file. Raises when it
    shows neither, since scripts can navigate somewhere that fails at any time."""
    if page.url.startswith("chrome-error:"):
        raise await _failure(watch.failure, watch, url)
    document = watch.document
    if document is None:
        raise FetchError(f"no document received from {url}")
    if watch.challenged:
        host = urlsplit(document.url).hostname
        raise FetchError(f"{host} served a bot check instead of the page")
    if document.status >= 400:
        title, text = await page.evaluate(EXCERPT_JS, ERROR_EXCERPT)
        said = " / ".join(s for s in (title.strip(), " ".join(text.split())) if s)
        raise FetchError(f"HTTP {document.status} from {document.url}: {said}")
    return not _is_file(document)


def _proxy_unreachable(exc: BaseException) -> bool:
    """Whether httpx failed on its way to the proxy. It reports that and a failed TLS
    handshake with the site as the same error; only the causes differ."""
    cause: Optional[BaseException] = exc
    while cause:
        if isinstance(cause, (ConnectionRefusedError, socket.gaierror)):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


async def _download(page: Page, document: Response) -> Fetched:
    """Fetch a file again, as the browser asked for it: Playwright can't hand over
    the body of one that Chromium opened in a viewer."""
    url, kind = document.url, _content_type(document)
    cookies = "; ".join(
        f"{cookie['name']}={cookie['value']}"
        for cookie in await page.context.cookies(url)
    )
    headers = {"User-Agent": document.request.headers["user-agent"]}
    if cookies:
        headers["Cookie"] = cookies
    body = bytearray()
    try:
        async with httpx.AsyncClient(
            proxy=EGRESS_URL, headers=headers, timeout=NAVIGATION_TIMEOUT
        ) as client:
            async with client.stream("GET", url) as response:
                if refusal := _passed_on_refusal(
                    response.status_code, response.headers
                ):
                    raise refusal.error(url)
                raw = response.headers.get("content-type", "")
                got = raw.split(";")[0].strip().lower()
                if response.status_code != 200 or got != kind:
                    raise FetchError(
                        f"{url} is {kind} in the browser, but downloading it gave "
                        f"HTTP {response.status_code} {got}"
                    )
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_DOWNLOAD:
                        raise FetchError(
                            f"{url} is larger than {MAX_DOWNLOAD // 1_000_000} MB"
                        )
    except httpx.HTTPError as exc:
        if _proxy_unreachable(exc):
            raise RuntimeError(
                f"could not download {url} through {EGRESS_URL}: {exc!r}"
            ) from exc
        if refusal := await egress_refusal(url):
            raise refusal.error(url) from exc
        raise FetchError(f"could not download {url}: {exc!r}") from exc
    return Fetched(url=url, content_type=raw, body=bytes(body))


async def _open(page: Page, watch: _Watch, url: str) -> None:
    try:
        await page.goto(url, wait_until="commit", timeout=NAVIGATION_TIMEOUT * 1000)
    except PlaywrightError as exc:
        # Chromium abandons a navigation that turns out to be a download.
        if not _is_file(watch.arriving):
            raise await _failure(exc.message, watch, url) from exc


async def _capture(
    page: Page, watch: _Watch, url: str, progress: Progress
) -> Optional[Fetched]:
    """The page on display once it settles, or None when that is a file."""
    settled = await _settle(page, watch, SETTLE_LIMIT)
    if not await _landed_on_page(page, watch, url):
        return None
    await page.evaluate(UNLOCK_JS)
    await _fit(page)
    reached, stuck, seen = await page.evaluate(
        SCROLL_JS, [0, SCROLL_STEPS, SCROLL_PAUSE_MS]
    )
    settled = await _settle(page, watch, RESETTLE_LIMIT) and settled
    if not stuck and reached < await page.evaluate(HEIGHT_JS):
        reached, stuck, more = await page.evaluate(
            SCROLL_JS, [reached, RESCROLL_STEPS, SCROLL_PAUSE_MS]
        )
        seen += more
        settled = await _settle(page, watch, RESETTLE_LIMIT) and settled
    resized = await _fit(page)
    draws_in_view = stuck or await page.evaluate(DRAWS_IN_VIEW_JS, seen)
    if draws_in_view:
        # A dialog that opened during the scrolling may have pinned the page.
        await page.evaluate(UNLOCK_JS)
        await _show_at_once(page)
    if resized or draws_in_view:
        settled = await _settle(page, watch, RESETTLE_LIMIT) and settled
    undrawn = draws_in_view and await page.evaluate(DRAWS_IN_VIEW_JS, seen)
    if not await _landed_on_page(page, watch, url):
        return None
    progress.stage = "capturing it"
    window = page.viewport_size
    assert window is not None
    document, unloaded = watch.document, watch.unloaded
    elsewhere = watch.lacking_elsewhere
    snapshot = await page.evaluate(SNAPSHOT_JS, MAX_HTML)
    lacking = await page.evaluate(UNCOVER_JS, _site(page.url))
    height = int(await page.evaluate(HEIGHT_JS))
    screens, total = await _screenshots(page)
    if watch.document is not document or page.url.startswith("chrome-error:"):
        raise FetchError(f"{url} went to another page while it was being captured")

    notes = []
    if not settled:
        notes.append("the page was still changing when it was captured")
    if watch.cut_short:
        notes.append(f"the connection broke off mid-page ({watch.failure})")
    if unloaded:
        notes.append(
            "some of the page's own code or data did not load, so content may be "
            f"missing: {_listed(unloaded)}"
        )
    if elsewhere:
        notes.append(
            "code or data from other sites did not load, often only ads or trackers: "
            f"{_listed(elsewhere)}"
        )
    if undrawn or (draws_in_view and height > window["height"]):
        notes.append(
            "the page draws only what is in view and could not be shown all at once, "
            "so some of it is missing"
        )
    elif height > max(reached, window["height"]):
        notes.append(
            f"the page was scrolled through to {reached}px of {height}px; whatever "
            "loads further down is missing"
        )
    if lacking["overlays"]:
        notes.append(
            f"overlays left out of the screenshots: {_listed(lacking['overlays'])}"
        )
    if lacking["frames"]:
        notes.append(
            "embedded frames not loaded (other sites' never are): "
            f"{_listed(lacking['frames'])}"
        )
    if lacking["images"]:
        notes.append(f"{lacking['images']} image(s) did not load")
    if lacking["players"]:
        notes.append(f"{lacking['players']} video(s) on the page were not loaded")
    width = window["width"]
    if lacking["width"] > width:
        notes.append(
            f"the page is {lacking['width']}px wide and the screenshots show the left "
            f"{width}px; the text view has the rest"
        )
    if lacking["panels"]:
        notes.append(
            f"{lacking['panels']} scrolling panel(s) show only part of their content "
            "in the screenshots; the text view has all that was loaded"
        )
    if total > len(screens):
        notes.append(f"only the first {len(screens)} of {total} screens were captured")
    if snapshot["truncated"]:
        notes.append(f"the page's HTML is over {MAX_HTML} characters; text is cut off")
    return Fetched(
        url=page.url,
        content_type=(document and _content_type(document)) or "text/html",
        html=snapshot["html"],
        screens=screens,
        title=snapshot["title"],
        metadata=snapshot["metadata"],
        notes=notes,
    )


async def render(url: str, progress: Progress) -> Fetched:
    """Load ``url`` and capture it. Raises ``FetchError``."""
    async with _browser() as browser:
        page = await _new_page(browser)
        watch = _Watch(page)
        progress.stage = LOADING
        await _open(page, watch, url)
        if watch.arriving and _is_file(watch.arriving):
            return await _download(page, watch.arriving)
        try:
            fetched = await _capture(page, watch, url, progress)
        except PlaywrightError as exc:
            if _navigated_away(exc):
                raise FetchError(f"{url} kept going to other pages") from exc
            raise
        if fetched is None:
            assert watch.document is not None
            return await _download(page, watch.document)
        return fetched


def _has_route(address: Tuple[str, int]) -> bool:
    """Whether the kernel knows a way to ``address``. Nothing is sent: a connection
    that is refused or times out would leave that open."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(address)
        except OSError as exc:
            if exc.errno == errno.ENETUNREACH:
                return False
            raise
    return True


async def check_isolation() -> None:
    """Raise unless the proxy refuses private addresses, for that reason, and is
    the only way out."""
    refusal = await egress_refusal("https://127.0.0.1/")
    if refusal is None or "non-public address" not in refusal.reason:
        raise RuntimeError(f"{EGRESS_URL} did not refuse a private address: {refusal}")
    if _has_route(OUTSIDE):
        raise RuntimeError(
            "this container has a route to the internet: its only network must be one "
            "declared internal"
        )


async def self_check() -> None:
    """Prove at startup that the sandboxed browser runs and is isolated."""
    await check_isolation()
    async with _browser() as browser:
        page = await _new_page(browser)
        await page.set_content("<p>ready</p>")
        snapshot = await page.evaluate(SNAPSHOT_JS, MAX_HTML)
        screens, _total = await _screenshots(page)
    if "ready" not in snapshot["html"] or not screens:
        raise RuntimeError("the browser did not render the startup page")
