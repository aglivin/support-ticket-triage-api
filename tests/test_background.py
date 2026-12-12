import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app import main
from app.api import tickets
from app.config import settings
from app.main import app
from app.models import EnrichmentStatus
from tests.conftest import ENRICHMENT_RESULT, build_ticket


def fake_session_maker(ticket):
    def maker():
        session = AsyncMock()
        found = MagicMock()
        found.scalar_one_or_none.return_value = ticket
        session.execute = AsyncMock(return_value=found)
        session.commit = AsyncMock()

        @asynccontextmanager
        async def context():
            yield session

        return context()

    return maker


@pytest.fixture()
def no_backoff():
    with patch("app.api.tickets._backoff", new_callable=AsyncMock) as m:
        yield m


async def test_background_uses_long_timeout(monkeypatch, no_backoff):
    monkeypatch.setattr(settings, "llm_timeout_seconds", 0.05)
    monkeypatch.setattr(settings, "llm_background_timeout_seconds", 2.0)
    ticket = build_ticket()

    async def slow_llm(_title, _body):
        await asyncio.sleep(0.3)
        return ENRICHMENT_RESULT, None

    with (
        patch("app.api.tickets.async_session_maker", fake_session_maker(ticket)),
        patch("app.services.enrichment._call_llm", side_effect=slow_llm),
    ):
        await tickets._background_enrich(ticket.id)

    assert ticket.enrichment_status == EnrichmentStatus.completed
    assert ticket.summary == ENRICHMENT_RESULT.summary


async def test_background_retries_then_fails(no_backoff):
    ticket = build_ticket()
    llm = AsyncMock(return_value=(None, "timeout"))

    with (
        patch("app.api.tickets.async_session_maker", fake_session_maker(ticket)),
        patch("app.api.tickets.enrich_ticket", llm),
    ):
        await tickets._background_enrich(ticket.id)

    assert llm.call_count == settings.llm_background_attempts == 3
    assert ticket.enrichment_status == EnrichmentStatus.failed
    assert ticket.enrichment_error == "timeout"


async def test_background_retry_can_succeed(no_backoff):
    ticket = build_ticket()
    llm = AsyncMock(side_effect=[(None, "api_error:503"), (ENRICHMENT_RESULT, None)])

    with (
        patch("app.api.tickets.async_session_maker", fake_session_maker(ticket)),
        patch("app.api.tickets.enrich_ticket", llm),
    ):
        await tickets._background_enrich(ticket.id)

    assert llm.call_count == 2
    assert ticket.enrichment_status == EnrichmentStatus.completed


@pytest.mark.parametrize("error", ["api_error:400", "invalid_tool_input", "no_tool_use"])
async def test_background_does_not_retry_permanent_errors(error, no_backoff):
    ticket = build_ticket()
    llm = AsyncMock(return_value=(None, error))

    with (
        patch("app.api.tickets.async_session_maker", fake_session_maker(ticket)),
        patch("app.api.tickets.enrich_ticket", llm),
    ):
        await tickets._background_enrich(ticket.id)

    assert llm.call_count == 1
    assert ticket.enrichment_status == EnrichmentStatus.failed
    assert ticket.enrichment_error == error


async def test_background_holds_no_session_while_waiting_for_llm(no_backoff):
    ticket = build_ticket()
    open_sessions = 0
    seen_during_llm = []
    inner = fake_session_maker(ticket)

    @asynccontextmanager
    async def tracking_context():
        nonlocal open_sessions
        open_sessions += 1
        try:
            async with inner() as session:
                yield session
        finally:
            open_sessions -= 1

    async def llm(_title, _body, _timeout):
        seen_during_llm.append(open_sessions)
        return ENRICHMENT_RESULT, None

    with (
        patch("app.api.tickets.async_session_maker", tracking_context),
        patch("app.api.tickets.enrich_ticket", side_effect=llm),
    ):
        await tickets._background_enrich(ticket.id)

    assert seen_during_llm == [0]


async def test_sweep_does_not_block_startup():
    started = asyncio.Event()
    release = asyncio.Event()
    pending_ids = [build_ticket().id for _ in range(3)]

    async def blocked(_ticket_id):
        started.set()
        await release.wait()

    session = AsyncMock()
    found = MagicMock()
    found.scalars.return_value.all.return_value = pending_ids
    session.execute = AsyncMock(return_value=found)

    @asynccontextmanager
    async def maker_context():
        yield session

    with (
        patch("app.main.async_session_maker", maker_context),
        patch("app.main._background_enrich", side_effect=blocked),
    ):
        async with asyncio.timeout(5), main.lifespan(app):
            await asyncio.wait_for(started.wait(), timeout=2)
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/healthz")
            assert response.status_code == 200
            assert not release.is_set()


async def test_sweep_respects_concurrency_limit(monkeypatch):
    monkeypatch.setattr(settings, "sweep_concurrency", 2)
    running = 0
    peak = 0

    async def work(_ticket_id):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1

    session = AsyncMock()
    found = MagicMock()
    found.scalars.return_value.all.return_value = [build_ticket().id for _ in range(6)]
    session.execute = AsyncMock(return_value=found)

    @asynccontextmanager
    async def maker_context():
        yield session

    with (
        patch("app.main.async_session_maker", maker_context),
        patch("app.main._background_enrich", side_effect=work),
    ):
        await main._sweep_pending_tickets()

    assert peak == 2


async def test_shutdown_survives_a_crashed_sweep():
    with patch("app.main.async_session_maker", side_effect=ConnectionRefusedError):
        async with main.lifespan(app):
            await asyncio.sleep(0)
            await asyncio.sleep(0)
