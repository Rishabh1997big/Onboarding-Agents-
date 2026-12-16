# onboarding-orchestrator

FastAPI service: task catalog, due-date engine, joiners and their tasks in PostgreSQL.
See `../docs/ARCHITECTURE.md` for the full design.

## Run locally

```bash
docker compose up -d db          # from the repo root: Postgres 17 on 127.0.0.1:5434
cd orchestrator
uv sync
uv run alembic upgrade head      # create or update the tables
uv run uvicorn onboarding_orchestrator.main:app --reload --port 8080
```

Then open:

- http://127.0.0.1:8080/ for the task catalog
- http://127.0.0.1:8080/joiners for the joiners (add one, open one: its tasks, Mark done,
  answers, session times, the background-check report)
- http://127.0.0.1:8080/approvals for drafts waiting for a yes (Approve / Hold / Reject)
- http://127.0.0.1:8080/preview for a schedule preview of any joiner profile
- http://127.0.0.1:8080/docs for the API, including `/api/joiners`

`DATABASE_URL` selects the database. The default is the local docker-compose one.

## Run both services in Docker

`orchestrator/Dockerfile` and `agent/Dockerfile` build from the repo root (the orchestrator reads `config/`).
From the repo root:

```bash
docker compose --profile app up -d --build
curl http://127.0.0.1:8090/healthz   # orchestrator
curl http://127.0.0.1:8091/healthz   # agent
docker compose --profile app exec orchestrator alembic upgrade head
docker compose --profile app down    # stops the database too
```

Both run against stubs: no Google calls, no Gemini, nothing sent.

## Tests

```bash
uv run pytest            # database tests are skipped if Postgres is not running
REQUIRE_DB=1 uv run pytest   # fail instead of skipping (use in CI)
uv run ruff check src tests migrations
```

The database tests use their own `onboarding_test` database. It is rebuilt from the migrations, and each test is rolled back.

## Schema changes

Edit `src/onboarding_orchestrator/db/models.py`, then:

```bash
uv run alembic revision --autogenerate -m "what changed"   # review the generated file
uv run alembic upgrade head
```

The `test_migrations_match_models` test fails if a model changes without a migration.
