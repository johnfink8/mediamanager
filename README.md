# mediamanager

A self-hosted media manager I built and use daily. Pulls new releases through Radarr and Sonarr, filters them against my taste rules, and uses an LLM to pick what to watch next from what's already in the library.

## What's interesting

- **An LLM judge, grounded in my own decisions.** For each new release [`judge/`](indexer_utils/judge/) gathers evidence — the most similar titles I added and the ones I skipped (pgvector cosine search over TMDB synopses), my record with its cast and director, the franchise, how often I add what I'm offered, and the web's reviews — and one model call returns add / lean add / lean skip / skip with a reason that names the deciding evidence. The rubric was tuned by replaying months of real queue decisions.
- **GraphQL + Relay with live subscriptions.** Strawberry on the server, Relay on the client, `graphql-ws` so background ingest jobs push UI updates.
- **Scheduler-driven ingest.** APScheduler runs the indexer checks on a schedule and writes through a Redis cache; the GraphQL layer reads through the cache, not the upstream APIs.

## Stack

| Layer        | Stack                                                                      |
| ------------ | -------------------------------------------------------------------------- |
| Backend      | Python 3.11, FastAPI, Strawberry GraphQL, SQLAlchemy, Alembic, APScheduler |
| Frontend     | TypeScript, React, Relay, MUI                                              |
| Data         | Postgres + pgvector (primary + vectors), Redis (cache)                     |
| Integrations | Plex, Radarr, Sonarr, TMDB, OpenAI                                         |
| Tests        | pytest, Playwright                                                         |
| Infra        | Docker, Docker Compose, GitHub Actions                                     |

## Running it

Needs a Plex server, Radarr, Sonarr, and API keys for them plus TMDB and OpenAI.

```sh
cp .env.sample .env
docker compose up -d
```

Dev loop without containers:

```sh
bash dev_server.sh   # FastAPI, port 8000
npm run dev          # webpack + relay-compiler, watching
```

GraphQL at `/graphql`. Frontend served by FastAPI at root.

## Scope

Tailored to my setup. Auth is handled at the reverse proxy in front. Some pieces (the feedback loop, the agent tool set) are shaped by what I want from the tool.

## License

MIT — see [LICENSE](LICENSE).
