"""Sends stored events to the receiver: claim, HTTP call, record the result.

Every function gets the time from its caller, so tests can move the clock instead of sleeping.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import ColumnElement, and_, func, not_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db import utc_now
from app.models import DeliveryState, Event

SWEEP_BATCH_SIZE = 100


@dataclass(frozen=True)
class Claim:
    """The right to deliver one event until the lease ends.

    `attempt` is the proof of ownership. Every claim raises the counter, so a worker that lost
    its lease holds an old number and can no longer change the event.
    """

    event_id: str
    attempt: int
    payload: dict[str, Any]
    received_at: datetime


def deliver(
    event_id: str,
    sessions: sessionmaker[Session],
    client: httpx.Client,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    with sessions.begin() as session:
        claim = claim_event(session, event_id, clock())
    if claim is None:
        return  # finished, not due yet, or in the hands of another worker

    # No transaction is open here, so a slow receiver holds no lock and no database connection.
    error = send(client, claim)

    with sessions.begin() as session:
        record_result(session, claim, error, clock())


def claim_event(session: Session, event_id: str, now: datetime) -> Claim | None:
    # One conditional UPDATE: of two workers that try at the same time, only one gets the row.
    row = session.execute(
        update(Event)
        .where(Event.event_id == event_id, _is_due(now), not_(_window_ended(now)))
        .values(
            delivery_state=DeliveryState.DELIVERING,
            lease_until=now + timedelta(seconds=settings.lease_seconds),
            attempts=Event.attempts + 1,
        )
        .returning(Event.event_id, Event.attempts, Event.payload, Event.received_at)
    ).one_or_none()
    return Claim(*row) if row else None


def send(client: httpx.Client, claim: Claim) -> str | None:
    """Send the event. Return None for a 2xx answer, otherwise a short error text."""
    try:
        # Only the status matters, so the body of the answer is never read.
        with client.stream(
            "POST",
            str(settings.receiver_url),
            json=claim.payload,
            headers={"Idempotency-Key": claim.event_id},
        ) as response:
            return None if response.is_success else f"HTTP {response.status_code}"
    except httpx.HTTPError as exc:
        return f"{type(exc).__name__}: {exc}"[:500]


def record_result(session: Session, claim: Claim, error: str | None, now: datetime) -> None:
    values: dict[str, Any] = {"lease_until": None, "last_error": error}
    if error is None:
        values |= {"delivery_state": DeliveryState.DELIVERED, "delivered_at": now}
    else:
        next_attempt_at = now + timedelta(seconds=backoff_seconds(claim.attempt))
        window_end = claim.received_at + timedelta(seconds=settings.retry_window_seconds)
        if next_attempt_at < window_end:
            values |= {"delivery_state": DeliveryState.PENDING, "next_attempt_at": next_attempt_at}
        else:
            values |= {"delivery_state": DeliveryState.FAILED}

    session.execute(
        update(Event)
        .where(
            Event.event_id == claim.event_id,
            Event.delivery_state == DeliveryState.DELIVERING,
            Event.attempts == claim.attempt,
        )
        .values(**values)
    )


def backoff_seconds(attempt: int, jitter: Callable[[], float] = random.random) -> float:
    """Double the wait each time up to a maximum, then take between half and all of it.

    The random part stops events that failed together from all coming back together.
    """
    wait = min(settings.retry_base_seconds * 2 ** (attempt - 1), settings.retry_max_seconds)
    return wait * (0.5 + 0.5 * jitter())


def find_due_events(session: Session, now: datetime) -> list[str]:
    """Close events whose retry window ended and return the IDs of those to deliver now."""
    # record_result closes most of them. This catches events whose worker died every time, and
    # events that were still waiting for a retry when the workers stopped.
    session.execute(
        update(Event)
        .where(_is_due(now), _window_ended(now))
        .values(
            delivery_state=DeliveryState.FAILED,
            lease_until=None,
            # Keep the last answer of the receiver, if there was one.
            last_error=func.coalesce(
                Event.last_error, "Retry window ended without a recorded answer"
            ),
        )
    )
    return list(
        session.scalars(
            select(Event.event_id)
            .where(_is_due(now))
            .order_by(Event.next_attempt_at)
            .limit(SWEEP_BATCH_SIZE)
        )
    )


def _is_due(now: datetime) -> ColumnElement[bool]:
    waiting = and_(Event.delivery_state == DeliveryState.PENDING, Event.next_attempt_at <= now)
    abandoned = and_(Event.delivery_state == DeliveryState.DELIVERING, Event.lease_until <= now)
    return or_(waiting, abandoned)


def _window_ended(now: datetime) -> ColumnElement[bool]:
    # An event that was never tried is not closed, so a long worker outage does not discard it.
    window_start = now - timedelta(seconds=settings.retry_window_seconds)
    return and_(Event.attempts > 0, Event.received_at <= window_start)
