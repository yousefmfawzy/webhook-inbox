"""Delivery rules, against real PostgreSQL with a fake receiver and a clock the test moves."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.delivery import backoff_seconds, claim_event, deliver, find_due_events, record_result
from app.models import DeliveryState, Event

START = datetime(2026, 1, 1, tzinfo=UTC)
LEASE = timedelta(seconds=settings.lease_seconds)
WINDOW = timedelta(seconds=settings.retry_window_seconds)
Sessions = sessionmaker[Session]


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Receiver:
    """Answers with the given steps, one per request. A step is a status or an exception."""

    def __init__(self, *steps: int | Exception) -> None:
        self.steps = list(steps)
        self.keys: list[str] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.keys.append(request.headers["Idempotency-Key"])
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return httpx.Response(step)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def add_event(sessions: Sessions) -> Callable[[str], None]:
    def add(event_id: str) -> None:
        with sessions.begin() as session:
            session.add(
                Event(
                    event_id=event_id,
                    order_id="order-1",
                    status="created",
                    payload={"event_id": event_id},
                    payload_hash="0" * 64,
                    received_at=START,
                    delivery_state=DeliveryState.PENDING,
                    attempts=0,
                    next_attempt_at=START,
                )
            )

    add("evt-1")
    return add


pytestmark = pytest.mark.usefixtures("add_event")


def load(sessions: Sessions, event_id: str = "evt-1") -> Event:
    with sessions() as session:
        return session.get_one(Event, event_id)


def due(sessions: Sessions, now: datetime) -> list[str]:
    with sessions.begin() as session:
        return find_due_events(session, now)


def test_success(sessions: Sessions, clock: Clock) -> None:
    receiver = Receiver(200)
    deliver("evt-1", sessions, receiver.client, clock)
    deliver("evt-1", sessions, receiver.client, clock)  # a second message changes nothing

    event = load(sessions)
    assert event.delivery_state == DeliveryState.DELIVERED
    assert (event.attempts, event.delivered_at, event.lease_until) == (1, START, None)
    assert receiver.keys == ["evt-1"]


@pytest.mark.parametrize(
    ("step", "error"),
    [
        (503, "HTTP 503"),
        (302, "HTTP 302"),
        (httpx.ConnectError("refused"), "ConnectError: refused"),
    ],
)
def test_failure_is_tried_again_later(
    sessions: Sessions, clock: Clock, step: int | Exception, error: str
) -> None:
    receiver = Receiver(step, 200)
    deliver("evt-1", sessions, receiver.client, clock)

    event = load(sessions)
    assert (event.delivery_state, event.last_error) == (DeliveryState.PENDING, error)
    assert START < event.next_attempt_at <= START + timedelta(seconds=settings.retry_base_seconds)

    assert due(sessions, clock.now) == []
    deliver("evt-1", sessions, receiver.client, clock)  # too early, so nothing is sent
    assert len(receiver.keys) == 1

    clock.now = event.next_attempt_at
    assert due(sessions, clock.now) == ["evt-1"]
    deliver("evt-1", sessions, receiver.client, clock)
    event = load(sessions)
    assert (event.delivery_state, event.last_error) == (DeliveryState.DELIVERED, None)


def test_backoff_doubles_up_to_the_maximum() -> None:
    assert [backoff_seconds(n, jitter=lambda: 1.0) for n in (1, 2, 3)] == [5, 10, 20]
    assert backoff_seconds(1000, jitter=lambda: 1.0) == settings.retry_max_seconds
    assert backoff_seconds(3, jitter=lambda: 0.0) == 10


def test_retries_stop_after_the_window(sessions: Sessions, clock: Clock) -> None:
    clock.now = START + WINDOW - timedelta(seconds=1)
    deliver("evt-1", sessions, Receiver(503).client, clock)

    assert load(sessions).delivery_state == DeliveryState.FAILED
    assert due(sessions, START + 2 * WINDOW) == []


def test_late_task_does_not_retry_after_the_window(sessions: Sessions, clock: Clock) -> None:
    deliver("evt-1", sessions, Receiver(503).client, clock)
    clock.now = START + WINDOW
    receiver = Receiver(200)
    deliver("evt-1", sessions, receiver.client, clock)  # this task waited in Redis for a day

    assert receiver.keys == []


def test_last_answer_is_kept_when_the_window_ends(sessions: Sessions, clock: Clock) -> None:
    deliver("evt-1", sessions, Receiver(503).client, clock)

    assert due(sessions, START + WINDOW) == []
    event = load(sessions)
    assert (event.delivery_state, event.last_error) == (DeliveryState.FAILED, "HTTP 503")


def test_dead_worker_loses_its_lease(sessions: Sessions, clock: Clock) -> None:
    with sessions.begin() as session:
        claim_event(session, "evt-1", START)  # this worker dies here and records nothing

    assert due(sessions, START + LEASE - timedelta(seconds=1)) == []
    clock.now = START + LEASE
    assert due(sessions, clock.now) == ["evt-1"]

    deliver("evt-1", sessions, Receiver(200).client, clock)
    event = load(sessions)
    assert (event.delivery_state, event.attempts) == (DeliveryState.DELIVERED, 2)


def test_late_worker_cannot_overwrite_the_new_owner(sessions: Sessions) -> None:
    with sessions.begin() as session:
        late_claim = claim_event(session, "evt-1", START)
        new_claim = claim_event(session, "evt-1", START + LEASE)
        assert late_claim and new_claim

        record_result(session, late_claim, "HTTP 500", START + LEASE)
        assert session.scalar(select(Event.delivery_state)) == DeliveryState.DELIVERING

        record_result(session, new_claim, None, START + LEASE)
        assert session.scalar(select(Event.delivery_state)) == DeliveryState.DELIVERED


def test_worker_that_always_dies_does_not_retry_for_ever(sessions: Sessions) -> None:
    with sessions.begin() as session:
        claim_event(session, "evt-1", START + WINDOW - LEASE)

    assert due(sessions, START + WINDOW) == []
    assert load(sessions).delivery_state == DeliveryState.FAILED


def test_event_that_was_never_tried_survives_a_long_outage(
    sessions: Sessions, clock: Clock
) -> None:
    clock.now = START + 2 * WINDOW
    assert due(sessions, clock.now) == ["evt-1"]

    deliver("evt-1", sessions, Receiver(200).client, clock)
    assert load(sessions).delivery_state == DeliveryState.DELIVERED


def test_lost_acknowledgement_sends_the_same_key_again(sessions: Sessions, clock: Clock) -> None:
    # The receiver got the event both times. Only its first answer was lost.
    receiver = Receiver(httpx.ReadTimeout("no answer"), 200)
    deliver("evt-1", sessions, receiver.client, clock)
    clock.now = load(sessions).next_attempt_at
    deliver("evt-1", sessions, receiver.client, clock)

    assert receiver.keys == ["evt-1", "evt-1"]
    assert load(sessions).delivery_state == DeliveryState.DELIVERED


def test_no_lock_is_held_during_the_http_call(sessions: Sessions, clock: Clock) -> None:
    states: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        with sessions.begin() as session:
            # NOWAIT raises an error if another transaction holds the row.
            event = session.get_one(Event, "evt-1", with_for_update={"nowait": True})
            states.append(event.delivery_state)
        return httpx.Response(200)

    deliver("evt-1", sessions, httpx.Client(transport=httpx.MockTransport(handle)), clock)
    assert states == [DeliveryState.DELIVERING]


def test_sweep_returns_the_oldest_events_first(
    sessions: Sessions, add_event: Callable[[str], None]
) -> None:
    add_event("evt-2")
    with sessions.begin() as session:
        session.get_one(Event, "evt-1").next_attempt_at = START + timedelta(seconds=1)
    assert due(sessions, START + timedelta(seconds=1)) == ["evt-2", "evt-1"]
