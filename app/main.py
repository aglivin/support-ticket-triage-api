import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.tickets import _background_enrich
from app.api.tickets import router as tickets_router
from app.config import settings
from app.db import async_session_maker
from app.models import EnrichmentStatus, Ticket

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


def _log_sweep_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.error("Startup sweep crashed", exc_info=task.exception())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    sweep_task = asyncio.create_task(_sweep_pending_tickets())
    sweep_task.add_done_callback(_log_sweep_failure)
    try:
        yield
    finally:
        sweep_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweep_task


async def _sweep_pending_tickets() -> None:
    cutoff = datetime.now(UTC) - timedelta(minutes=1)
    try:
        async with async_session_maker() as session:
            result = await session.execute(
                select(Ticket.id).where(
                    Ticket.enrichment_status == EnrichmentStatus.pending,
                    Ticket.created_at < cutoff,
                )
            )
            ids = result.scalars().all()
    except SQLAlchemyError:
        logger.exception("Startup sweep failed — continuing without it")
        return

    if not ids:
        return
    logger.info("Startup sweep: re-enriching %d pending ticket(s)", len(ids))
    semaphore = asyncio.Semaphore(settings.sweep_concurrency)

    async def enrich_one(ticket_id: UUID) -> None:
        async with semaphore:
            await _background_enrich(ticket_id)

    outcomes = await asyncio.gather(*(enrich_one(tid) for tid in ids), return_exceptions=True)
    for ticket_id, outcome in zip(ids, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            logger.error("Sweep enrichment failed ticket_id=%s", ticket_id, exc_info=outcome)


app = FastAPI(
    title="BuildIt Support Ticket Triage API",
    version="0.1.0",
    description="Ingest support tickets, enrich with LLM, store, and query.",
    lifespan=lifespan,
)

app.include_router(tickets_router)


@app.get("/healthz", tags=["meta"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
