# Architecture decisions

## 1. Sync LLM call with a short limit, background retries after a timeout

**What:** `POST /tickets` calls the LLM and waits at most `LLM_TIMEOUT_SECONDS` (5 s). If the answer comes in time, the handler returns `201` with the full record. On a timeout or a temporary error (429, 5xx, no connection) the ticket stays `pending`, the handler returns `202`, and a background task finishes the work.

The background task has its own limit, `LLM_BACKGROUND_TIMEOUT_SECONDS` (60 s). It makes up to `LLM_BACKGROUND_ATTEMPTS` (3) calls. It retries only on a timeout, on 429, on 5xx and on connection errors. A short backoff separates the calls. Other errors, such as an invalid answer, end in `failed` at once.

**Why:** A client should not wait for a slow model. A slow answer is not a failed answer, so the background task is more patient than the request. A purely asynchronous design needs a queue and a worker. The hybrid avoids both.

**Trade-off:** `BackgroundTasks` has no supervisor. If the process stops, the ticket stays `pending`. The startup sweep finds pending tickets older than one minute and enriches them again. It runs as a background task, so it does not delay startup. `SWEEP_CONCURRENCY` limits how many calls run at once. The task is cancelled on shutdown.

The background task holds no database session while it waits for the LLM. It reads the ticket, closes the session, calls the LLM and opens a new session to save the result.

A durable queue such as ARQ with Redis would be the next step.

## 2. Regex PII masking before the LLM, plain text at rest

**What:** `mask_for_llm` masks these items in the title and the body before the OpenAI call:

- API keys: Anthropic, OpenAI, Stripe, AWS, GitHub tokens and long base64 strings.
- IBANs, with or without spaces.
- Card-like digit sequences.
- The local part of email addresses. The domain stays as a signal for the model.
- Phone numbers, including local numbers that start with zero.

The field `customer_email` never goes to the LLM. Tickets are stored as plain text. The logs contain error types and ticket ids, not ticket text.

**Why:** Regular expressions cover the common accidental leaks without an extra service. Application-level encryption with a key in the same environment adds little. Disk encryption or `pgcrypto` with a secrets manager is the better tool.

**Trade-off:** Regular expressions miss names, addresses and national ids. A spelled-out secret passes. Microsoft Presidio would cover more.

## 3. Time-bucketed fingerprint for deduplication

**What:** `compute_fingerprint` hashes the lowercase email, the whitespace-normalised body and a time bucket. The bucket is the epoch seconds divided by the window length (`DEDUP_WINDOW_MINUTES`).

`find_recent_duplicate` looks up the fingerprints of the current and the previous bucket. It also keeps only tickets created inside the window. This way two requests on both sides of a bucket edge still match.

A `UNIQUE` constraint on `fingerprint` handles concurrent requests. On `IntegrityError` the handler rolls back and returns the existing ticket.

**Why:** The window now has an effect. The same ticket sent after the window gets a new fingerprint and creates a new row. A duplicate returns `200` with the existing ticket, as idempotent APIs do, and makes no second LLM call.

**Trade-off:** The match is exact. A reworded ticket is not found. The column stays a single `UNIQUE` string, so no migration was needed.

## 4. FastAPI, SQLAlchemy 2.0 async, asyncpg and Alembic

**What:** The whole stack is async, including the LLM timeout.

**Why:** The LLM call dominates the latency. A blocking server would hold one thread per request during that time.

**Trade-off:** The async session API is more verbose. Alembic needs manual wiring for async connections.

## 5. One table, native enums, composite indexes

**What:** One `tickets` table. `category`, `priority`, `sentiment` and `enrichment_status` are Postgres enums. Composite indexes on `(category, created_at)` and `(priority, created_at)` serve the two main filters of `GET /tickets`.

**Why:** The access patterns are filter by category and sort by date, and filter by priority and sort by date. Enums keep invalid values out of the database.

**Trade-off:** A new category needs an `ALTER TYPE` migration.

## What would come next

- A durable queue (ARQ and Redis) for retries and dead letters.
- Semantic dedup with pgvector.
- Structured logging with ticket ids.
- Per-email rate limiting.
- PII detection with Presidio.
