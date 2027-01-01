# mediamanager — Claude Code Guide

## ⚠️ Session Start Checklist

Before doing any work, always run this to orient yourself:

```bash
pwd && which ruff >/dev/null 2>&1 && echo "venv OK" || echo "venv MISSING — see Worktree Setup below"
```

The Claude Code shell sources `venv/bin/activate` on startup, so `python`, `ruff`, `mypy`, `pytest`, `uvicorn`, `alembic`, etc. are on PATH directly — no `./venv/bin/` prefix needed.

**If running inside a git worktree** (i.e. `pwd` shows a path like `.git/worktrees/...` or a sibling directory, and `venv/` is missing), symlink the shared artifacts from the main project rather than reinstalling:

```bash
# Find the main project root (adjust path if needed)
MAIN=$(git worktree list | head -1 | awk '{print $1}')

ln -s "$MAIN/venv" ./venv
ln -s "$MAIN/node_modules" ./node_modules
```

After symlinking, verify: `ruff --version && npx relay-compiler --version` (you may need to start a new shell so the activate hook re-runs).

## Project Overview

Full-stack media manager app: **FastAPI + Strawberry GraphQL** backend (Python), **React + Relay + TypeScript** frontend. The backend manages Plex/Radarr/Sonarr integrations and an LLM-judge recommendation pipeline backed by **Postgres + pgvector** for similarity search.

## Architecture

- `indexer_utils/` — Python backend (FastAPI app, GraphQL schema, async SQLAlchemy models, integrations)
  - `ai_recs.py` — per-candidate annotation: runs the judge and writes the `ai` block
  - `judge/` — the recommendation judge: TMDB facts, evidence queries, web buzz, prompt, verdict call, facts backfill
  - `prompts/judge.md` — the judge's rubric (system prompt)
  - `vector_search.py` — embeddings (768-dim, `embeddinggemma`) and the `synopsis_vector` column
- `src/` — React/TypeScript frontend (Relay, MUI)
- `alembic/` — DB migrations
- `tests/` — Python unit tests (run against a real pgvector Postgres, see below)
- `e2e/` — Playwright end-to-end tests
- `webfetch/` — the browser service behind the MCP `web_fetch` tool (own images and tests)
- `scripts/postgres-init/` — `create-test-db.sql`, mounted as Postgres `initdb.d` by the compose files to create the test DB

## MCP Server (claude.ai connector)

`indexer_utils/mcp_server.py` exposes a native **MCP** endpoint mounted at `/mcp` in `main.py` (via `mcp.http_app(path="/")` + `combine_lifespans` so FastMCP's session-manager lifespan runs alongside the scheduler's). It's a curated tool surface (read: open/decided candidates, scheduled jobs, `recommend`, `web_search`, `web_fetch`; write: `add_item`, `ignore_item`, `retry_ai`, `set_recommendation_preference`, `recheck_visible`) wrapping the same helpers the GraphQL resolvers use.

- **Auth**: Authelia acts as the OIDC provider. The connector gets a JWT access token from Authelia and presents it as a bearer token; `JWTVerifier` validates it against Authelia's JWKS (issuer + audience). Config via `MCP_OIDC_ISSUER`, `MCP_OIDC_JWKS_URI`, `MCP_RESOURCE_URL`, `MCP_BASE_URL`; `MCP_AUTH_DISABLED=true` bypasses auth for local/dev.
- **Discovery**: we serve RFC 9728 protected-resource metadata ourselves from `main.py` (`/.well-known/oauth-protected-resource[/mcp]`) because FastMCP mis-derives `resource`/path under an ASGI sub-mount (upstream issue #1348). `PROTECTED_RESOURCE_METADATA.resource` MUST equal the `JWTVerifier` audience **and** the Authelia client's audience, or tokens validate to the wrong `aud` and silently fail.
- **nginx**: `/mcp` and `/.well-known/oauth-protected-resource` must be proxied to the app **without** Authelia forward-auth (`auth_request`) — the JWT is the gate, not the session cookie. These are server-side, gitignored configs.

### Web pages (`webfetch/`)

`web_fetch` opens a page in real Chromium and returns **screenshots** (default) or its text as markdown (`view="text"`: link URLs, quotes, PDFs). `indexer_utils/web_fetch.py` calls the `webfetch` service and caches the rendered page in Redis for 15 minutes, so paging doesn't reload it.

- `render.py` runs one fresh browser per fetch, waits for the page to settle, scrolls it for lazy content and cuts screens to the size Claude reads without downscaling. `snapshot.js` serializes the displayed DOM (shadow roots included), `uncover.js` removes overlays before the screenshots, `extract.py` turns the snapshot into markdown.
- **Network**: pages are untrusted and the app's neighbours are unauthenticated, so the browser sits on an `internal` Docker network whose only exit is `webfetch-egress` (`egress.py`), which resolves each name itself and connects only to public addresses on ports 80/443. Never attach `webfetch` to another network.
- **Sandbox**: Chromium's own sandbox stays on, which needs `seccomp_profile.json` and `SYS_CHROOT`. It refuses to start if the sandbox doesn't work, the proxy lets a private address through, or the container has a direct route out.
- Anything that leaves a page incomplete (the site's own requests failing, unloaded frames, hidden overlays, cut-offs) goes into `notes`. A 502 from the service is the site's doing (`FetchError`); a 500 is ours and is logged with its traceback. It doesn't disguise itself or solve bot checks: those pages fail with the reason.
- The judge's buzz still uses the static `judge/web.py` fetch, because its rubric was tuned on those excerpts.

## Database

Postgres 16 with the **pgvector** extension (`pgvector/pgvector:pg16` image). The app talks to it through **async SQLAlchemy 2.0** over **psycopg 3** (`postgresql+psycopg://…`).

- `indexer_utils/session.py` — `db_session()` returns an `AsyncSession`; always `async with db_session() as session:`. The engine/sessionmaker are cached module-level singletons. Model classmethods (`IgnoreItem.create`, `.filter`, `MovieRecommendationRecord.recent_history`, …) are all `async`.
- `indexer_utils/models.py` — `IgnoreItem` (the catalog row; `attributes` is a Postgres `JSONB` blob, `synopsis_vector` is a **deferred** `Vector(768)` column), `MovieRecommendationRecord` (recommendation history + LIKE/NOT_NOW/NEVER feedback), `FilterRule`.
- **Test DB isolation**: `session.py` checks `sys.argv` for `pytest` and swaps `DB_NAME`→`TEST_DB_NAME`, so the same `.env` serves both the app and the suite without ever pointing tests at the real DB. Don't pass DB env vars on the command line.
- **Don't read/grep `.env`** to discover DB config — reads of it are permission-denied, and you don't need it: `decouple`/`session.py` already load it. Any script using `db_session()` connects to the real DB automatically (and the running container is `mediamanager-db-1`).
- The MySQL + Weaviate → Postgres + pgvector swap is **done** (commit `253e198`), and the one-shot migration tooling has been removed. Don't reintroduce either dependency.

## Recommendation Pipeline

Entry point: `annotate_with_ai_async(item_type, uid, release, attrs)` in `indexer_utils/ai_recs.py`, called during candidate ingest (`vid_utils.py`), by the `annotation_repairs` job (`repairs.py`) and on GraphQL/MCP re-annotation. `release` is the name the candidate arrived under. Per candidate it makes **one** LLM call — a judge, not an agent:

1. **Facts** (`judge/facts.py`): resolve the title on TMDB (stored `tmdb_id`, else `/find` by IMDb/TVDB uid) and store a compact record as `attributes["facts"]` (title, year, genres, overview, origin, companies, cast top 8, directors/creators, franchise collection, `people`).
2. **Vector**: embed `embed_text(facts)` (`"Title (year). Genres: …. overview"`) into `synopsis_vector`. For a brand-new candidate the row doesn't exist yet, so the vector is stashed in `attrs["_synopsis_vector_tmp"]` and attached after insert.
3. **Buzz** (`judge/buzz.py`): Brave search for reviews from the last two years, the arr/TMDB ratings, the Wikipedia lead and reception section, and the text of the top three coverage pages (guarded fetch in `judge/web.py`: every hop must resolve to a public address). The search is required — no key, quota or outage fails the judgement (stage `buzz`) so it's retried rather than read as "no coverage"; a failed Wikipedia lookup or page fetch is logged and stays in the prompt as "failed: …". A year-less Wikipedia title ("X (film)") is used only when its lead names the release year ±1, so a remake never gets the original's article.
4. **Evidence** (`judge/evidence.py`), all SQL over *decided* rows that carry facts (`vector_search.decided_by_user`: added, or ignored after being shown): the 10 nearest added and 10 nearest skipped titles by cosine distance, the base rate (adds / offers of this type since `SINCE` = 2026-02-22, when the `shown` flag became reliable), each credited person's offered/added/skipped record (older adds count as owned titles), and the franchise's other entries.
5. **Verdict** (`judge/verdict.py`, rubric in `prompts/judge.md`): one of `add`, `lean_add`, `lean_skip`, `skip` plus a reason that names the deciding evidence. Up to 3 attempts on an unparseable reply.

The `ai` block records `verdict`, `reason`, `value` (add or lean_add), `score` (verdict's sort position: 0.9/0.7/0.3/0.1), the evidence summary (base rate, neighbour titles, people, franchise), the buzz, the full prompt, timing and token usage. Any failed step writes `failed: true` with `failure: {code, message, stage}` (`facts`, `embedding`, `buzz`, `judge`, `client`); the hourly repair job re-judges failed items and any pending item without a `verdict`.

**Facts backfill** (`judge/backfill.py`): library titles arrive from the Plex scan without facts or vectors, so the weekly `plex_library_scan` job hydrates every decided row lacking `facts` afterwards. Run it by hand after a restore or an embedding-model change:

```bash
docker compose exec app python -m indexer_utils.judge.backfill [--retry-errors]
```

A row TMDB has no match for gets `facts = {"error": …}` and is skipped until `--retry-errors`; a TMDB failure (outage, bad key, rate limit) leaves the row untouched and makes the run raise after finishing, so the scheduled job fails visibly and the next run retries. Rows with facts but no vector are re-hydrated. Changing `embed_text` or the embedding model means every stored vector is stale: clear `facts` (or the vectors) and re-run it.

The rubric was tuned offline by replaying Feb–May 2026 queue decisions (gitignored `local/replay/`); change `prompts/judge.md` there first and compare verdict buckets against what the user actually added.

Relevant env (via `python-decouple`/`.env`): `OPENAI_BASE_URL` (local OpenAI-compatible chat server), `OPENAI_API_KEY` (fake — the servers are unauthenticated), `OPENAI_MODEL` (the judge's model), `OPENAI_EMBEDDING_MODEL`, `OPENAI_EMBEDDING_BASE_URL` (where embeddings are served; defaults to `OPENAI_BASE_URL`), `BRAVE_API_KEY` (buzz search), `AI_ANNOTATE_CONCURRENCY` (judged candidates in flight during ingest), `AI_REPAIR_BATCH_LIMIT`.

## Radarr / Sonarr Adds

`add_series` (`sonarr_utils.py`) and `addMovie` (`vid_utils.py`) look up their root folder and quality profile in the live app by path and name (`arr.py`), and refuse to add when either is missing. Set them with `SONARR_ROOT_FOLDER`, `SONARR_QUALITY_PROFILE`, `RADARR_ROOT_FOLDER` and `RADARR_QUALITY_PROFILE`; the defaults match production.

## Code Style & Tooling

### Python

- **Formatter/linter**: `ruff` (config in `pyproject.toml`) — replaces black + isort + flake8. Line length 88, Python 3.9 target.
- **Type checker**: `mypy` in strict mode (`mypy.ini`). Annotate all new functions; use `Optional[X]` / `X | None` for nullables.
- Auto-fix: `ruff check --fix .`

### TypeScript / React

- **Formatter**: `prettier` (v2). **Linter**: `eslint`. **Type checker**: `tsc --noEmit`.
- `relay-compiler` must run **before** `tsc`/`eslint` because it generates types in `src/__generated__/`. The `npm run lint` script handles this ordering.

## Before Committing

```bash
ruff format . && ruff check .
npm run lint        # relay-compiler + tsc + prettier + eslint
```

## Commits & PRs

**Commit messages**: short and concise — 12 words max. State the central point of the change in one line. No bullet lists, no feature breakdowns, no "and also" addenda.

**PR descriptions**: a little more room, but still restrained. Describe the _problem_ being solved and _why_ — let the code itself answer the "how". Skip the file-by-file walkthrough and the bulleted list of every change. Two or three sentences. A reviewer reading the diff shouldn't also need a prose narration of it.

**🚫 NO Claude attribution. Ever.** Do not append `Co-Authored-By: Claude …`, `🤖 Generated with [Claude Code]`, or any variant of those trailers/footers to commit messages or PR descriptions. This applies even if the default Claude Code commit/PR templates suggest them — strip them out before running `git commit` or `gh pr create`. The commit body ends at the last real line of the message; the PR body ends at the end of the human-written description. No exceptions.

## Common Pitfalls

- **Relay-generated files** in `src/__generated__/` are auto-generated — never edit. Re-run `npx relay-compiler` after changing GraphQL queries/mutations or the Strawberry schema in `indexer_utils/schema.py`.
- **alembic**: `alembic upgrade head` to apply, `alembic revision --autogenerate -m "…"` to create. pgvector bits are hand-written, not autogenerated — `add_pgvector_synopsis.py` `op.execute`s `CREATE EXTENSION vector` and the HNSW cosine index, and `resize_pgvector_synopsis.py` carries the 1536→768 column migration (old data kept in `synopsis_vector_1536` until `drop_pgvector_synopsis_1536.py`). Mirror that pattern for vector changes.
- **Async DB**: the whole DB layer is async — `db_session()` yields an `AsyncSession` and must be used with `async with`/`await`. Don't reintroduce sync `Session` calls.
- **Missing tool**: if a Python tool isn't found, the activate hook didn't fire — check `./venv/bin/` directly (most likely a worktree missing the symlink).
- **Deploy reloads nginx**: recreating the app container (`docker compose up -d --build servermonitor`) gives it a new IP, but nginx resolved its `proxy_pass` at nginx's own start — the site 502s until `docker exec servermonitor-nginx-1 nginx -s reload`. Always reload right after a recreate.

## Dev Server

```bash
bash dev_server.sh   # backend (uvicorn, DEBUG=true, port 8000)
npm run dev          # frontend (relay-compiler + webpack --watch)
```

## Testing

Unit tests run **against a real pgvector Postgres** (the cosine-distance / JSONB SQL paths need it), in Docker:

```bash
docker compose -f docker-compose.test.yml run --build --rm pytest
```

Run this locally before committing test changes rather than push-and-watch-CI. `pytest-asyncio` is in `asyncio_mode=auto` (see `pyproject.toml`). `webfetch/` has its own suite, run in its own image against real Chromium:

```bash
docker compose -f docker-compose.test.yml run --build --rm webfetch-pytest
```

The same compose file also wires the Playwright e2e stack (`db_init` → `app` → `seeder` → `playwright`).
