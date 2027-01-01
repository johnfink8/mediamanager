"""The pages the fake internet serves."""

import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

app = FastAPI()


def _pdf(text: str) -> bytes:
    """A page with ``text``, then a page with none."""
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET"
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R"
        "/Resources<</Font<</F1 5 0 R>>>>>>",
        f"<</Length {len(stream)}>>stream\n{stream}\nendstream",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]>>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj{content}endobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF"
    return out.encode()


PAGES = {
    "late": """<title>Late</title><meta property="article:published_time"
        content="2026-05-04"><main id=m>Loading</main><script>
        setTimeout(async () => { const r = await fetch('/slow-data');
          m.textContent = (await r.json()).text; }, 300)</script>""",
    "shadow": """<x-card><b slot=name>Slotted name</b></x-card><script>
        customElements.define('x-card', class extends HTMLElement {
          connectedCallback() { this.attachShadow({mode: 'open'}).innerHTML =
            '<p>Shadow score 84%</p><slot name=name></slot>'; } })</script>""",
    "lazy": """<div style="height:6000px">Top</div><div id=end>Waiting</div><script>
        new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
          end.textContent = 'Lazy text arrived'; }).observe(end)</script>""",
    "overlay": """<body style="margin:0;overflow:hidden;background:#fff">
        <nav>Menu link</nav><main><h1>The review</h1><p>A tense heist, and a long
        enough paragraph that the dialog is the lesser part of this page.</p></main>
        <div style="position:fixed;inset:0;background:#f00">Accept cookies</div>""",
    "wide": '<body style="margin:0"><div style="width:1300px">Wide layout</div>',
    "app": """<body style="margin:0;height:100vh;overflow:hidden">
        <div style="height:100vh;overflow-y:auto"><div style="height:3000px">Top</div>
        <div style="height:400px;background:#00f">Bottom</div></div>""",
    "tall": '<body style="margin:0"><div style="height:50000px">Endless</div>',
    "restless": """<p>Ticker</p><script>setInterval(() =>
        document.body.append(document.createElement('p')), 50)</script>""",
    "refused": "<p>Reviews</p><script>fetch('/api/reviews')</script>",
    "frames": """<p>Article</p><iframe src="/inner" width=400 height=200></iframe>
        <iframe src="http://other.example/ad" title="Chart" width=400 height=200>
        </iframe>""",
    "inner": "<p>Same-site frame text</p>",
    "ad": "<p>Third-party frame text</p>",
    "probe": """<p>Visible</p><script>
        fetch('http://radarr.example/api/key', {mode: 'no-cors'})</script>""",
    "go-dead": """<p>First page</p><script>setTimeout(() => location = 'http://nowhere.example/', 900)</script>""",
    "go-missing": """<p>First page</p><script>setTimeout(() => location = '/missing', 900)</script>""",
    "go-challenge": """<p>First page</p><script>setTimeout(() => location = '/challenge', 900)</script>""",
    "go-pdf": """<script>document.cookie = 'member=1'</script><p>First page</p><script>setTimeout(() => location = '/gated.pdf', 900)</script>""",
    "slow": """<p id=s>Loading</p><script>fetch('/very-slow')
        .then(() => s.textContent = 'Loaded')</script>""",
    "broken": "<div id=root></div><script src='/bundle.js'></script>",
    "sibling": """<p>Scores</p><script>
        fetch('http://api.site.example/api/reviews')</script>""",
    "canvas": """<body style="margin:0"><canvas id=c width=1036 height=1176
        style="position:fixed;inset:0"></canvas><script>const x = c.getContext('2d');
        x.fillStyle = '#00f'; x.fillRect(0, 0, 1036, 1176)</script>""",
    "shadow-app": """<body style="margin:0"><x-app style="position:fixed;inset:0">
        </x-app><script>customElements.define('x-app', class extends HTMLElement {
          connectedCallback() { this.attachShadow({mode: 'open'}).innerHTML =
            '<div style="background:#00f;height:100%">All of the app</div>'; } })
        </script>""",
    "very-wide": '<body style="margin:0"><div style="width:3000px">Table</div>',
    "panel": """<div style="height:3000px">Article</div>
        <div style="height:200px;overflow-y:auto"><div style="height:3000px">Log</div>
        </div>""",
    "webrtc": """<p>Call</p><script>
        const port = new URLSearchParams(location.search).get('port');
        const pc = new RTCPeerConnection(
          {iceServers: [{urls: 'stun:127.0.0.1:' + port}]});
        pc.createDataChannel('x');
        pc.createOffer().then(o => pc.setLocalDescription(o));</script>""",
    "pinned": """<body style="position:fixed;width:100%;margin:0">
        <div style="height:6000px">Top</div><div id=end>Waiting</div><script>
        new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
          end.textContent = 'Lazy text arrived'; }).observe(end)</script>""",
    "clipped": """<style>html, body { height: 100%; overflow: hidden; margin: 0 }
        </style><div style="height:6000px">Top</div><div id=end>Waiting</div><script>
        new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
          end.textContent = 'Lazy text arrived'; }).observe(end)</script>""",
    "virtual": """<body style="margin:0"><div id=list style="position:relative">
        </div><script>
        const rows = +new URLSearchParams(location.search).get('rows'), tall = 100;
        list.style.height = rows * tall + 'px';
        if (location.search.includes('placeholders'))
          list.style.background = 'linear-gradient(#eee, #ddd)';
        const delay = new URLSearchParams(location.search).get('delay');
        const draw = () => { const first = Math.floor(scrollY / tall);
          const batch = location.search.includes('batch');
          const last = Math.min(rows, first + (batch ? 30 : innerHeight / tall + 1));
          list.replaceChildren();
          for (let i = first; i < last; i++) { const p = document.createElement('p');
            p.style.cssText = `position:absolute;margin:0;top:${i * tall}px`;
            p.textContent = `Row number ${i} of the long list`; list.append(p); } };
        let timer; const later = () => { clearTimeout(timer);
          timer = setTimeout(draw, delay); };
        const on = delay ? later : draw;
        addEventListener('scroll', on); draw();
        if (!location.search.includes('deaf')) addEventListener('resize', on);
        </script>""",
    "pins": """<body style="margin:0"><div style="height:6000px">Top</div>
        <div id=end>Waiting</div><script>addEventListener('scroll', () => {
          document.body.style.cssText += ';position:fixed;width:100%'; }, {once: true});
        new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
          end.textContent = 'Lazy text arrived'; }).observe(end)</script>""",
    "scrolls-back": """<div style="height:6000px">Top</div><div id=end>Waiting</div>
        <script>onscroll = () => scrollTo(0, 0);
        new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
          end.textContent = 'Lazy text arrived'; }).observe(end)</script>""",
    "grows": """<div style="height:3000px">Top</div><div id=more>More</div><script>
        new IntersectionObserver((es, seen) => { if (!es.some(e => e.isIntersecting)) return;
          seen.disconnect();
          setTimeout(() => { more.innerHTML =
            '<div style="height:3000px">Comments</div><div id=end>Waiting</div>';
            new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting))
              end.textContent = 'Lazy text arrived'; }).observe(end); }, 400);
        }).observe(more)</script>""",
    "feed": """<div style="height:3000px">Post</div><script>onscroll = () => {
        if (scrollY + innerHeight > document.body.scrollHeight - 100) {
          const post = document.createElement('div'); post.textContent = 'Post';
          post.style.height = '3000px'; document.body.append(post); } }</script>""",
    "slow-cdn": """<p>Shell</p>
        <script async src="http://other.example/hang"></script>""",
    "hung-frame": """<p>Article</p>
        <iframe src="/hang" width=600 height=400></iframe>""",
    "media": """<p>Article</p><img src="/missing" width=300 height=200>
        <img src="/drawing.svg" width=300 height=200><img src="/missing" width=1>
        <img src="/missing" style="width:100%"><img src="http://other.example/pixel">
        <img src="http://other.example/still" alt="A still from the film">
        <img src="/missing">
        <img src="http://other.example/flag" alt="Flag" style="width:17px">
        <div style="width:300px;overflow:hidden"><img src="/missing" width=300
        height=200 style="margin-left:3000px"></div>
        <video src="/clip.mp4" width=300 height=200></video>""",
    "cdn": """<p>Shell</p><script src="http://other.example/bundle.js"></script>""",
    "hidden": """<p>Shown</p><p style="display:none">Display none</p>
        <p style="visibility:hidden">Invisible</p>""",
    "tables": """<table><tr><td>1.</td><td><table><tr><td><a href="/x">A story</a>
        </td></tr></table></td></tr></table>
        <table><tr><th>Film</th><th>Year</th></tr><tr><td>Heat</td><td>1995</td></tr>
        </table>""",
    "code": """<pre><code><div>def f():</div><div>    return 1</div></code></pre>""",
}


@app.get("/slow-data")
async def slow_data() -> JSONResponse:
    await asyncio.sleep(0.5)
    return JSONResponse({"text": "Arrived by script"})


@app.get("/api/reviews")
async def refused_data() -> JSONResponse:
    return JSONResponse({}, status_code=401)


@app.get("/api/key")
async def secret() -> JSONResponse:
    return JSONResponse({"key": "secret"})


@app.get("/to-internal")
async def to_internal() -> RedirectResponse:
    return RedirectResponse("http://radarr.example/api/key")


@app.get("/quirks")
async def quirks() -> HTMLResponse:
    """No doctype, and content that only the body's height accounts for."""
    return HTMLResponse(
        "<body style='margin:0'><div style='position:absolute;top:4000px'>End</div>"
    )


@app.get("/drawing.svg")
async def drawing() -> Response:
    svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 9 9'></svg>"
    return Response(svg, media_type="image/svg+xml")


@app.get("/empty")
async def empty() -> Response:
    return Response(status_code=429)


@app.get("/missing")
async def missing() -> HTMLResponse:
    return HTMLResponse("<title>Lost</title><p>No such film</p>", status_code=404)


@app.get("/challenge")
async def challenge() -> HTMLResponse:
    headers = {"cf-mitigated": "challenge"}
    return HTMLResponse("<p>Just a moment</p>", status_code=403, headers=headers)


@app.get("/hang")
async def hang() -> HTMLResponse:
    await asyncio.sleep(30)
    return HTMLResponse("late")


@app.get("/kit.pdf")
async def pdf() -> Response:
    return Response(_pdf("Press kit text"), media_type="application/pdf")


@app.get("/gated.pdf")
async def gated_pdf(request: Request) -> Response:
    if "member" not in request.cookies:
        return HTMLResponse("<p>Please sign in</p>")
    return Response(_pdf("Members only"), media_type="application/pdf")


@app.get("/very-slow")
async def very_slow() -> JSONResponse:
    await asyncio.sleep(8)
    return JSONResponse({})


@app.get("/bundle.js")
async def bundle() -> Response:
    return Response(status_code=503)


@app.get("/data.json")
async def data() -> JSONResponse:
    return JSONResponse({"title": "Heat"})


@app.get("/logo.png")
async def logo() -> Response:
    return Response(b"\x89PNG", media_type="image/png")


@app.get("/echo")
async def echo(request: Request) -> JSONResponse:
    return JSONResponse(dict(request.headers))


@app.post("/echo-body")
async def echo_body(request: Request) -> Response:
    return Response(await request.body())


@app.get("/{name}")
async def page(name: str) -> HTMLResponse:
    return HTMLResponse("<!DOCTYPE html>" + PAGES[name])
