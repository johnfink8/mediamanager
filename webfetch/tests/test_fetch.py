"""What a caller gets back for a page, through real Chromium and the real proxy."""

import asyncio
import base64
import io
from types import SimpleNamespace

import egress
import extract
import pytest
import render
import server
from PIL import Image
from fastapi import HTTPException

SITE = "http://site.example"


def screens(result):
    return [
        Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        for data in result.screens
    ]


async def test_waits_for_content_loaded_by_script(internet):
    result = await server.read(f"{SITE}/late")
    assert "Arrived by script" in result.full
    assert result.title == "Late"
    assert result.metadata == {"article:published_time": "2026-05-04"}
    assert result.notes == []


async def test_reads_shadow_dom_and_slots(internet):
    result = await server.read(f"{SITE}/shadow")
    assert "Shadow score 84%" in result.full
    assert "Slotted name" in result.full


@pytest.mark.parametrize(
    "page", ["lazy", "pinned", "clipped", "pins", "scrolls-back", "grows"]
)
async def test_scrolls_to_trigger_lazy_content(internet, page):
    assert "Lazy text arrived" in (await server.read(f"{SITE}/{page}")).full


@pytest.mark.parametrize("kind", ["", "&delay=150", "&placeholders"])
async def test_list_that_draws_only_what_is_in_view_is_read_whole(internet, kind):
    result = await server.read(f"{SITE}/virtual?rows=200{kind}")
    assert all(f"Row number {n} of" in result.full for n in range(200))
    assert result.notes == []


@pytest.mark.parametrize("rows, kind", [(450, ""), (200, "&deaf"), (200, "&batch")])
async def test_list_that_cannot_be_shown_at_once_says_so(internet, rows, kind):
    result = await server.read(f"{SITE}/virtual?rows={rows}{kind}")
    assert f"Row number {rows - 1} of" not in result.full
    assert any("draws only what is in view" in note for note in result.notes)


async def test_page_without_a_doctype_is_shown_to_the_end(internet):
    assert len((await server.read(f"{SITE}/quirks")).screens) == 4


async def test_leaves_out_what_is_not_displayed(internet):
    assert (await server.read(f"{SITE}/hidden")).full == "Shown"


async def test_overlay_is_cleared_from_screens_and_reported(internet):
    result = await server.read(f"{SITE}/overlay")
    first = screens(result)[0]
    assert first.getpixel((first.width // 2, first.height // 2)) == (255, 255, 255)
    assert any("Accept cookies" in note for note in result.notes)
    assert "Accept cookies" in result.full
    assert "The review" in result.main
    assert "Accept cookies" not in result.main
    assert "Menu link" not in result.main


async def test_window_widens_to_the_page(internet):
    assert screens(await server.read(f"{SITE}/wide"))[0].width == 1300


async def test_app_that_scrolls_inside_itself_is_shown_whole(internet):
    last = screens(await server.read(f"{SITE}/app"))[-1]
    red, _green, blue = last.getpixel((last.width // 2, last.height - 50))
    assert blue > 200 and red < 50


async def test_overlong_page_says_how_much_was_captured(internet):
    result = await server.read(f"{SITE}/tall")
    assert len(result.screens) == render.MAX_SCREENS
    assert any("only the first 30 of 45 screens" in note for note in result.notes)


async def test_feed_without_end_says_how_far_it_was_read(internet):
    notes = (await server.read(f"{SITE}/feed")).notes
    assert any("whatever loads further down is missing" in note for note in notes)


@pytest.mark.parametrize("width", range(render.MIN_WIDTH, render.MAX_WIDTH + 1, 7))
def test_screens_stay_within_what_claude_reads_unscaled(width):
    height = render.screen_height(width)
    assert -(-width // 28) * -(-height // 28) <= 1568
    assert max(width, height) <= 1568
    assert height > 2 * render.OVERLAP


async def test_page_that_never_settles_is_flagged(internet, monkeypatch):
    monkeypatch.setattr(render, "SETTLE_LIMIT", 1.5)
    monkeypatch.setattr(render, "RESETTLE_LIMIT", 0.5)
    result = await server.read(f"{SITE}/restless")
    assert "Ticker" in result.full
    assert "the page was still changing when it was captured" in result.notes


async def test_refused_data_requests_are_reported(internet):
    result = await server.read(f"{SITE}/refused")
    assert any(f"{SITE}/api/reviews (HTTP 401)" in note for note in result.notes)


async def test_frames_from_other_sites_become_links(internet):
    result = await server.read(f"{SITE}/frames")
    assert "Same-site frame text" in result.full
    assert "Third-party frame text" not in result.full
    assert "[[embedded frame: Chart]](http://other.example/ad)" in result.full
    assert any("other.example" in note for note in result.notes)


async def test_own_frame_that_never_answered_is_reported(internet):
    notes = (await server.read(f"{SITE}/hung-frame")).notes
    assert any("frames not loaded" in n and "site.example" in n for n in notes)


async def test_missing_images_and_videos_are_counted(internet):
    notes = (await server.read(f"{SITE}/media")).notes
    assert "4 image(s) did not load" in notes
    assert "1 video(s) on the page were not loaded" in notes


@pytest.mark.parametrize("page", ["cdn", "slow-cdn"])
async def test_code_missing_from_another_site_is_mentioned(internet, page):
    notes = (await server.read(f"{SITE}/{page}")).notes
    assert any("from other sites" in n and "other.example" in n for n in notes)


async def test_page_cut_off_midway_says_so(internet, broken_site):
    result = await server.read(f"{SITE}/")
    assert result.full == "First half"
    assert any("the connection broke off mid-page" in note for note in result.notes)


async def test_layout_tables_unwrap_and_data_tables_stay(internet):
    text = (await server.read(f"{SITE}/tables")).full
    assert "| Heat | 1995 |" in text
    assert "| 1." not in text
    assert "[A story](http://site.example/x)" in text


async def test_code_keeps_its_lines(internet):
    assert "def f():\n    return 1" in (await server.read(f"{SITE}/code")).full


async def test_redirect_to_a_private_address_is_refused(internet):
    with pytest.raises(render.FetchError, match="radarr.example.*non-public address"):
        await server.read(f"{SITE}/to-internal")
    assert {address for address, _port in internet.dialed} == {"93.184.215.14"}


async def test_pages_cannot_reach_private_addresses(internet, caplog):
    result = await server.read(f"{SITE}/probe")
    assert "Visible" in result.full
    assert "refused http://radarr.example/api/key" in caplog.text
    assert {address for address, _port in internet.dialed} == {"93.184.215.14"}


async def test_http_error_carries_the_pages_explanation(internet):
    with pytest.raises(render.FetchError, match="HTTP 404 .*Lost / No such film"):
        await server.read(f"{SITE}/missing")


async def test_http_error_without_a_page_keeps_its_status(internet):
    with pytest.raises(render.FetchError, match="HTTP 429 from .*/empty"):
        await server.read(f"{SITE}/empty")


async def test_bot_check_is_named(internet, monkeypatch):
    monkeypatch.setattr(render, "SETTLE_LIMIT", 1.0)
    with pytest.raises(render.FetchError, match="site.example served a bot check"):
        await server.read(f"{SITE}/challenge")


async def test_unresolvable_host_says_so(internet):
    with pytest.raises(render.FetchError, match="could not resolve"):
        await server.read("https://nowhere.example/")


async def test_pdf_and_json_come_back_as_text(internet):
    pdf = await server.read(f"{SITE}/kit.pdf")
    assert "Press kit text" in pdf.full
    assert any("1 of the PDF's 2 pages have no text" in note for note in pdf.notes)
    assert pdf.screens == []
    assert (await server.read(f"{SITE}/data.json")).full == '{"title":"Heat"}'


async def test_binary_is_refused_by_type(internet):
    with pytest.raises(extract.Unreadable, match="image/png"):
        await server.read(f"{SITE}/logo.png")


async def test_deadline_ends_the_fetch_with_a_reason(internet, monkeypatch):
    monkeypatch.setattr(server, "DEADLINE", 2.0)
    with pytest.raises(HTTPException) as caught:
        await server.fetch(server.FetchRequest(url=f"{SITE}/hang"))
    assert caught.value.status_code == 502
    assert "took longer than 2s" in caught.value.detail


async def test_running_out_of_time_here_is_not_blamed_on_the_site(
    internet, monkeypatch
):
    async def stuck(page):
        await asyncio.sleep(60)

    monkeypatch.setattr(render, "_screenshots", stuck)
    monkeypatch.setattr(server, "DEADLINE", 8.0)
    with pytest.raises(HTTPException) as caught:
        await server.fetch(server.FetchRequest(url=f"{SITE}/hidden"))
    assert caught.value.status_code == 500
    assert "limit ran out while capturing it" in caught.value.detail


def test_extraction_crash_keeps_its_traceback():
    def crash():
        return {}["/Font"]

    with pytest.raises(RuntimeError, match="KeyError") as caught:
        extract.run(crash)
    assert "in crash" in str(caught.value)


async def test_self_check_passes_behind_the_guard(internet):
    await render.self_check()


async def test_self_check_fails_without_the_guard(internet, monkeypatch):
    async def refused(address, port):
        raise ConnectionRefusedError("nothing listens there")

    monkeypatch.setattr(egress, "is_public", lambda address: True)
    monkeypatch.setattr(egress, "dial", refused)
    with pytest.raises(RuntimeError, match="did not refuse a private address"):
        await render.self_check()


async def test_self_check_fails_with_another_way_out(internet, monkeypatch):
    # There is a route here, though nothing answers.
    monkeypatch.setattr(render, "OUTSIDE", ("127.0.0.1", 1))
    with pytest.raises(RuntimeError, match="has a route to the internet"):
        await render.self_check()


async def test_webrtc_sends_nothing_around_the_proxy(internet):
    received = []

    class Listener(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            received.append(data)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        Listener, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]
    assert "Call" in (await server.read(f"{SITE}/webrtc?port={port}")).full
    transport.close()
    assert received == []


@pytest.mark.parametrize(
    "page, message",
    [
        ("go-dead", "could not resolve nowhere.example"),
        ("go-missing", "HTTP 404 .*/missing"),
        ("go-challenge", "served a bot check"),
    ],
)
async def test_script_redirect_to_a_failure_is_a_failure(
    internet, monkeypatch, page, message
):
    monkeypatch.setattr(render, "RESETTLE_LIMIT", 2.0)
    with pytest.raises(render.FetchError, match=message):
        await server.read(f"{SITE}/{page}")


async def test_script_redirect_to_a_file_reads_it_with_the_pages_cookies(internet):
    result = await server.read(f"{SITE}/go-pdf")
    assert "Members only" in result.full
    assert result.url == f"{SITE}/gated.pdf"


async def test_slow_data_is_waited_for(internet):
    result = await server.read(f"{SITE}/slow")
    assert (result.full, result.notes) == ("Loaded", [])


async def test_data_that_never_came_is_reported(internet, monkeypatch):
    monkeypatch.setattr(render, "SETTLE_LIMIT", 1.5)
    monkeypatch.setattr(render, "RESETTLE_LIMIT", 1.0)
    result = await server.read(f"{SITE}/slow")
    assert result.full == "Loading"
    assert any(f"{SITE}/very-slow (no answer yet)" in note for note in result.notes)


async def test_page_whose_code_did_not_load_says_so(internet):
    result = await server.read(f"{SITE}/broken")
    assert any(f"{SITE}/bundle.js (HTTP 503)" in note for note in result.notes)
    assert "the page shows no text" in result.notes


async def test_data_from_a_sibling_host_counts_as_the_pages_own(internet):
    result = await server.read(f"{SITE}/sibling")
    assert any("http://api.site.example/api/reviews" in note for note in result.notes)


@pytest.mark.parametrize("page", ["canvas", "shadow-app"])
async def test_a_page_in_a_fixed_container_is_not_an_overlay(internet, page):
    first = screens(await server.read(f"{SITE}/{page}"))[0]
    red, _green, blue = first.getpixel((first.width // 2, first.height // 2))
    assert blue > 200 and red < 50


async def test_what_screenshots_cut_off_is_reported(internet):
    wide = await server.read(f"{SITE}/very-wide")
    assert any("3000px wide" in note for note in wide.notes)
    panel = await server.read(f"{SITE}/panel")
    assert any("1 scrolling panel(s)" in note for note in panel.notes)


async def test_our_own_failures_are_not_blamed_on_the_site(internet, monkeypatch):
    monkeypatch.setattr(render, "EGRESS_URL", "http://127.0.0.1:1")
    with pytest.raises(HTTPException) as caught:
        await server.fetch(server.FetchRequest(url=f"{SITE}/late"))
    assert caught.value.status_code == 500
    assert "egress proxy at http://127.0.0.1:1 is not answering" in caught.value.detail


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_our_network_being_down_is_not_blamed_on_the_site(internet, scheme):
    request = server.FetchRequest(url=f"{scheme}://down.example/")
    with pytest.raises(HTTPException) as caught:
        await server.fetch(request)
    assert caught.value.status_code == 502
    assert "could not connect to down.example" in caught.value.detail
    internet.online = False
    with pytest.raises(HTTPException) as caught:
        await server.fetch(request)
    assert caught.value.status_code == 500
    assert "this network can't reach the internet" in caught.value.detail


async def test_proxy_dying_before_a_download_is_not_blamed_on_the_site(
    internet, monkeypatch
):
    download = render._download

    async def without_proxy(page, document):
        monkeypatch.setattr(render, "EGRESS_URL", "http://127.0.0.1:1")
        return await download(page, document)

    monkeypatch.setattr(render, "_download", without_proxy)
    with pytest.raises(HTTPException) as caught:
        await server.fetch(server.FetchRequest(url=f"{SITE}/kit.pdf"))
    assert caught.value.status_code == 500
    assert "through http://127.0.0.1:1" in caught.value.detail


async def test_failed_handshake_in_a_download_is_the_sites(internet):
    async def no_cookies(url):
        return []

    page = SimpleNamespace(context=SimpleNamespace(cookies=no_cookies))
    document = SimpleNamespace(
        url="https://site.example/kit.pdf",
        headers={"content-type": "application/pdf"},
        request=SimpleNamespace(headers={"user-agent": "test"}),
    )
    with pytest.raises(render.FetchError, match="could not download .*ConnectError"):
        await render._download(page, document)


async def test_waiting_for_a_browser_is_not_blamed_on_the_site(monkeypatch):
    monkeypatch.setattr(server, "_slots", asyncio.Semaphore(0))
    monkeypatch.setattr(server, "QUEUE_LIMIT", 0.1)
    with pytest.raises(HTTPException) as caught:
        await server.fetch(server.FetchRequest(url=f"{SITE}/late"))
    assert caught.value.status_code == 500
    assert "all browsers are busy" in caught.value.detail


@pytest.mark.parametrize("url", ["example.com", "file:///etc/passwd", "ftp://a.com/"])
async def test_only_web_urls_are_opened(url):
    with pytest.raises(render.FetchError, match="not an absolute http"):
        await server.read(url)
