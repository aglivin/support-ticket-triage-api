# support-ticket-triage-api

[![ci](https://github.com/aglivin/support-ticket-triage-api/actions/workflows/ci.yml/badge.svg)](https://github.com/aglivin/support-ticket-triage-api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A FastAPI service that triages support tickets with an LLM and stores them in Postgres. A customer posts a ticket. The service masks personal data, asks the model for a category, a priority, a sentiment and a one-line summary, and saves the result. The support team then lists and filters the tickets.

## How a request flows

```mermaid
flowchart TD
    A[POST /tickets] --> B{Same ticket in the dedup window?}
    B -- yes --> C[200 with the existing ticket]
    B -- no --> D[Save ticket as pending]
    D --> E[Mask PII and call the LLM, 5 s limit]
    E -- answer in time --> F[Save result, 201 completed]
    E -- permanent error --> G[Save error, 201 failed]
    E -- timeout, 429, 5xx --> H[202 pending]
    H --> I[Background task: up to 3 calls, 60 s each]
    I -- answer --> J[completed]
    I -- still failing --> K[failed]
    L[Startup sweep] --> I
```

## What it shows

- A synchronous LLM call with a short limit, and a background retry for slow answers.
- PII masking before any text reaches the LLM.
- Idempotent ticket creation with a time-bucketed fingerprint.
- A fully async stack: FastAPI, SQLAlchemy 2.0, asyncpg and Alembic.
- Tests that never call the real LLM.

## Quick start

You need Docker and an OpenAI API key.

```bash
cp .env.example .env
```

Open `.env` and set `OPENAI_API_KEY`. Then start the stack:

```bash
docker compose up --build
curl localhost:8000/healthz
```

The migrations run before the app starts. The interactive docs are at http://localhost:8000/docs.

Send a ticket:

```bash
curl -X POST http://localhost:8000/tickets \
  -H 'Content-Type: application/json' \
  -d '{"title":"Invoice shows the wrong VAT rate","body":"The invoice from 12 March lists 19 percent VAT. My company is in Austria and should pay 20 percent. Please send a corrected invoice.","customer_email":"maria@example.com"}'
```

More sample tickets:

```bash
curl -X POST http://localhost:8000/tickets \
  -H 'Content-Type: application/json' \
  -d '{"title":"CSV import stops at row 500","body":"Every import of a file with more than 500 rows ends with an error and no rows are saved. I use version 4.2 in Firefox.","customer_email":"jan@example.net"}'

curl -X POST http://localhost:8000/tickets \
  -H 'Content-Type: application/json' \
  -d '{"title":"Weekly summary email","body":"It would help our team to get one email every Monday with the open items. Thank you for the great product.","customer_email":"team@example.org"}'

curl -X POST http://localhost:8000/tickets \
  -H 'Content-Type: application/json' \
  -d '{"title":"Cannot change the workspace owner","body":"The former owner left the company. I am an admin and the owner field is read only. I need to move the workspace today.","customer_email":"admin@example.com"}'
```

List and filter tickets:

```bash
curl "http://localhost:8000/tickets?category=billing&priority=high&limit=10"
curl "http://localhost:8000/tickets?since=2026-04-01T00:00:00Z"
```

## API

| Method | Path | What it does |
|---|---|---|
| `POST` | `/tickets` | Creates a ticket. Returns `201` with the enriched record, `202` if the LLM was slow or briefly unavailable, `200` for a duplicate. |
| `GET` | `/tickets` | Lists tickets. Filters: `category`, `priority`, `since`. Paging: `limit` (max 100), `offset`. |
| `GET` | `/tickets/{id}` | Returns one ticket. |
| `GET` | `/healthz` | Health check. |

## Configuration

Set these in `.env`. Defaults are in `app/config.py`.

| Variable | What it does | Default |
|---|---|---|
| `OPENAI_API_KEY` | OpenAI API key | none, required |
| `DATABASE_URL` | Async Postgres connection string | `postgresql+asyncpg://postgres:postgres@localhost:5433/tickets` |
| `LLM_MODEL` | Model used for triage | `gpt-4o-mini` |
| `LLM_TIMEOUT_SECONDS` | Limit for the LLM call inside `POST /tickets` | `5.0` |
| `LLM_BACKGROUND_TIMEOUT_SECONDS` | Limit for each LLM call in the background task | `60.0` |
| `LLM_BACKGROUND_ATTEMPTS` | Calls in the background task before `failed` | `3` |
| `SWEEP_CONCURRENCY` | Pending tickets the startup sweep handles at once | `5` |
| `DEDUP_WINDOW_MINUTES` | Window in which an identical ticket is a duplicate | `5` |

Docker Compose maps Postgres to host port 5433. The `api` service overrides `DATABASE_URL` to use `db:5432`.

## Project structure

```text
app/
  api/tickets.py       endpoints and the background task
  services/            enrichment, PII masking, dedup
  llm/                 OpenAI client, prompt and tool schema
  main.py              app, lifespan and startup sweep
  models.py            SQLAlchemy model
alembic/               migrations
tests/                 pytest suite
scripts/smoke_test.sh  smoke test against a running stack
docs/decisions.md      architecture decisions
```

## Tests

```bash
uv sync
uv run pytest --cov=app
uv run ruff check . && uv run ruff format --check .
uv run mypy app
```

The tests need no database and no API key. `bash scripts/smoke_test.sh` starts the stack and calls the real API, so it needs a real key.

CI runs the same checks. It also runs `alembic upgrade head` on Postgres 16 and builds the Docker image.

## Limitations

- `BackgroundTasks` has no supervisor. A restart loses running retries. The startup sweep picks up tickets that stay pending.
- The dedup check matches exact text only. A reworded ticket is a new ticket.
- Masking uses regular expressions. It does not find names or addresses.
- Tickets are stored as plain text in Postgres.
- There is no authentication and no rate limit.

The reasons behind these choices are in [docs/decisions.md](docs/decisions.md).

## Author and license

Created by Andrei Glivinschi ([@aglivin](https://github.com/aglivin)). The code and the documentation are open under the [MIT License](LICENSE): you can use and change them, but the copyright notice with the author name must stay in every copy.
