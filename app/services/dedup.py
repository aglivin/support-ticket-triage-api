import hashlib
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Ticket


def _now() -> datetime:
    return datetime.now(UTC)


def current_bucket(now: datetime | None = None) -> int:
    moment = now or _now()
    return int(moment.timestamp()) // (settings.dedup_window_minutes * 60)


def compute_fingerprint(email: str, body: str, bucket: int) -> str:
    normalized_body = re.sub(r"\s+", " ", body.strip()).lower()
    combined = f"{email.lower()}\n{normalized_body}\n{bucket}"
    return hashlib.sha256(combined.encode()).hexdigest()


async def find_recent_duplicate(session: AsyncSession, email: str, body: str) -> Ticket | None:
    now = _now()
    bucket = current_bucket(now)
    fingerprints = [compute_fingerprint(email, body, b) for b in (bucket, bucket - 1)]
    cutoff = now - timedelta(minutes=settings.dedup_window_minutes)
    result = await session.execute(
        select(Ticket)
        .where(
            Ticket.fingerprint.in_(fingerprints),
            Ticket.created_at >= cutoff,
        )
        .order_by(Ticket.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()
