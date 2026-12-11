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
- http://127.0.0.1:8080/preview for a schedule preview of any joiner profile
- http://127.0.0.1:8080/docs for the API, including `/api/joiners`

`DATABASE_URL` selects the database. The default is the local docker-compose one.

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
