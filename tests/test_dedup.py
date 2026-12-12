"""Deduplication: fingerprint computation and duplicate-request handling."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import settings
from app.services.dedup import compute_fingerprint, find_recent_duplicate
from tests.conftest import TICKET_PAYLOAD, build_ticket

# ── Pure unit tests ────────────────────────────────────────────────────────────


def test_fingerprint_is_deterministic():
    fp1 = compute_fingerprint("maria@example.com", "Hello world", 1)
    fp2 = compute_fingerprint("maria@example.com", "Hello world", 1)
    assert fp1 == fp2


def test_fingerprint_normalises_whitespace_and_case():
    fp1 = compute_fingerprint("MARIA@EXAMPLE.COM", "Hello   world\n", 1)
    fp2 = compute_fingerprint("maria@example.com", "Hello world", 1)
    assert fp1 == fp2


def test_fingerprint_differs_by_email():
    fp1 = compute_fingerprint("maria@example.com", "Same body", 1)
    fp2 = compute_fingerprint("bob@example.com", "Same body", 1)
    assert fp1 != fp2


def test_fingerprint_differs_by_body():
    fp1 = compute_fingerprint("maria@example.com", "First message", 1)
    fp2 = compute_fingerprint("maria@example.com", "Second message", 1)
    assert fp1 != fp2


def test_fingerprint_length_is_64():
    fp = compute_fingerprint("a@b.com", "body", 1)
    assert len(fp) == 64


# ── API-level dedup test ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_duplicate_within_window_returns_existing_ticket_with_200(client, mock_enrich):
    existing = build_ticket()
    existing_id = str(existing.id)

    # Simulate: find_recent_duplicate returns the existing ticket on the second call
    with patch(
        "app.api.tickets.find_recent_duplicate",
        new_callable=AsyncMock,
        return_value=existing,
    ):
        r = await client.post("/tickets", json=TICKET_PAYLOAD)

    assert r.status_code == 200
    assert r.json()["id"] == existing_id
    # enrich_ticket must NOT have been called for a duplicate
    mock_enrich.assert_not_called()


def test_fingerprint_differs_by_bucket():
    fp1 = compute_fingerprint("maria@example.com", "Same body", 1)
    fp2 = compute_fingerprint("maria@example.com", "Same body", 2)
    assert fp1 != fp2


class FakeTicketTable:
    def __init__(self, *rows):
        self.rows = list(rows)

    async def execute(self, statement):
        params = statement.compile().params
        fingerprints = next(v for k, v in params.items() if k.startswith("fingerprint"))
        cutoff = next(v for k, v in params.items() if k.startswith("created_at"))
        hits = [
            row for row in self.rows if row.fingerprint in fingerprints and row.created_at >= cutoff
        ]
        result = MagicMock()
        result.scalar_one_or_none.return_value = hits[0] if hits else None
        return result


def ticket_created_at(moment, email="maria@example.com", body="Same body"):
    window = settings.dedup_window_minutes * 60
    bucket = int(moment.timestamp()) // window
    return build_ticket(
        fingerprint=compute_fingerprint(email, body, bucket),
        created_at=moment,
    )


def start_of_bucket():
    window = settings.dedup_window_minutes * 60
    start = int(datetime(2026, 3, 1, 12, 0, tzinfo=UTC).timestamp()) // window * window
    return datetime.fromtimestamp(start, UTC)


@pytest.mark.asyncio
async def test_same_ticket_after_window_creates_new_row(client, mock_enrich, mock_session):
    first = start_of_bucket()
    table = FakeTicketTable(ticket_created_at(first))
    mock_session.execute = table.execute
    later = first + timedelta(minutes=settings.dedup_window_minutes * 2 + 1)

    with patch("app.services.dedup._now", return_value=later):
        r = await client.post("/tickets", json={**TICKET_PAYLOAD, "body": "Same body"})

    assert r.status_code == 201
    mock_enrich.assert_called_once()


@pytest.mark.asyncio
async def test_same_ticket_across_bucket_edge_is_duplicate(client, mock_enrich, mock_session):
    window = timedelta(minutes=settings.dedup_window_minutes)
    edge = start_of_bucket() + window
    existing = ticket_created_at(edge - timedelta(seconds=30))
    table = FakeTicketTable(existing)
    mock_session.execute = table.execute

    with patch("app.services.dedup._now", return_value=edge + timedelta(seconds=30)):
        r = await client.post("/tickets", json={**TICKET_PAYLOAD, "body": "Same body"})

    assert r.status_code == 200
    assert r.json()["id"] == str(existing.id)
    mock_enrich.assert_not_called()


@pytest.mark.asyncio
async def test_find_recent_duplicate_ignores_rows_older_than_window():
    window = timedelta(minutes=settings.dedup_window_minutes)
    now = start_of_bucket() + window + timedelta(minutes=1)
    old = ticket_created_at(now - window - timedelta(seconds=1))
    session = FakeTicketTable(old)

    with patch("app.services.dedup._now", return_value=now):
        found = await find_recent_duplicate(session, "maria@example.com", "Same body")

    assert found is None
